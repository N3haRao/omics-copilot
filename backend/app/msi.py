"""Spatial lipidomics (MALDI-MSI): the site's side of the msi code bank (github.com/N3haRao/msi-codebank).

The code bank lives in its own folder ($MSI_CODEBANK, default $COPILOT_HOME/msi-codebank) with its own Python
($MSI_PYTHON, default $COPILOT_HOME/envs/msi/bin/python, made by its install/install_msi.sh) and reference data
($COPILOT_HOME/cache/msi). The site never imports it: it writes a sample sheet and a parameter file, runs
scripts/run_msi.py, and reads the run folder (run_status.json for progress, the MSxx step folders for results).

Setup is chat-first: the user points at a folder of imzML files on the server (or tries the example) and describes the
experiment; the setup assistant proposes the sample sheet (which section of which file is which sample and group),
the groups to compare, species and tissue (mouse + brain turns on the Allen atlas regions) and the matrix. The user can
correct any cell in the table. The code bank's own checks (MS01) run before anything heavy.
"""
from __future__ import annotations

import base64
import csv
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .config import settings

FINAL = {"success", "failed", "cancelled", "interrupted"}
MATRICES = {"DAN": "C10H10N2", "DHB": "C7H6O4", "CHCA": "C10H7NO3", "9-AA": "C13H10N2", "norharmane": "C11H8N2"}
# Internal-standard mixtures sprayed over the sections (the code bank's reference/internal_standards.yaml).
PLANES = ("auto", "coronal", "sagittal")
INTERNAL_STANDARDS = {"splash_msi": "Avanti MSI SPLASH (deuterated lipids, 13 classes)"}


def matrix_by_mode(spec: dict, modes: list[str]) -> dict:
    """Each ion mode's matrix: its own (matrix_by_mode) or the shared one."""
    own = spec.get("matrix_by_mode") or {}
    return {m: (own.get(m) if own.get(m) in (*MATRICES, "none", "unknown") else spec.get("matrix")) for m in modes}


def _version_at_least(v: str | None, want: tuple[int, ...]) -> bool:
    try:
        return tuple(int(x) for x in str(v).split(".")[:3]) >= want
    except ValueError:
        return False
MODE_TOKENS = re.compile(r"(^|[_\-. ])(lip(id)?s?|met(abolites?)?|neg(ative)?|pos(itive)?|mode|ion)(?=$|[_\-. ])", re.I)
STEP_TEXT = {
    "MS01_validate_inputs": "Checking the files and the design",
    "MS02_tissue_qc": "Finding the tissue and the sections, checking mass accuracy",
    "MS03_peaks": "Finding the peaks and measuring them in every pixel",
    "MS04_annotate": "Naming the lipids",
    "MS05_normalize": "Normalising the pixels",
    "MS06_spatial": "Finding spatial patterns and tissue territories",
    "MS07_regions": "Defining the regions to compare (Allen atlas for mouse brain)",
    "MS08_differential": "Comparing the groups",
    "MS09_figures": "Making the figures and tables",
    "MS10_report": "Writing the methods",
}


class MsiError(ValueError):
    """A problem in plain language."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or settings.data_dir.parent)


def root() -> Path:
    return settings.data_dir / "msi"


def codebank_dir() -> Path:
    """$MSI_CODEBANK; else the approved release ($COPILOT_HOME/msi-codebank-live, ops/release approve --bank msi);
    else the code bank's clone ($COPILOT_HOME/msi-codebank), before any release is approved."""
    if os.environ.get("MSI_CODEBANK"):
        return Path(os.environ["MSI_CODEBANK"])
    live = home() / "msi-codebank-live"
    return live.resolve() if (live / "scripts" / "run_msi.py").exists() else home() / "msi-codebank"


def python() -> str | None:
    for c in (os.environ.get("MSI_PYTHON"), str(home() / "envs" / "msi" / "bin" / "python")):
        if c and Path(c).is_file():
            return c
    return None


def cache_dir() -> Path:
    return Path(os.environ.get("MSI_CACHE") or home() / "cache" / "msi")


def codebank_version() -> str | None:
    p = codebank_dir() / "msicb" / "__init__.py"
    m = re.search(r'__version__\s*=\s*"([^"]+)"', p.read_text()) if p.exists() else None
    return m.group(1) if m else None


def references() -> dict:
    c = cache_dir()
    return {"lipidmaps": (c / "lipidmaps" / "lipidmaps.parquet").exists(),
            "swisslipids": (c / "swisslipids" / "swisslipids.parquet").exists(),
            "hmdb": (c / "hmdb" / "hmdb.parquet").exists(),
            "allen_atlas": (c / "atlas").is_dir() and any((c / "atlas").rglob("*.json"))}


def status() -> dict:
    why = None
    if not (codebank_dir() / "scripts" / "run_msi.py").exists():
        why = (f"The spatial lipidomics code bank is not on this server (looked in {codebank_dir()}): clone "
               "github.com/N3haRao/msi-codebank there, or set MSI_CODEBANK.")
    elif not python():
        why = "The spatial lipidomics Python is not installed: run install/install_msi.sh in the msi code bank."
    return {"available": why is None, "why": why, "version": codebank_version(), "references": references(),
            "example": example_status(), "matrices": list(MATRICES),
            "internal_standards": [{"id": k, "label": v} for k, v in INTERNAL_STANDARDS.items()], "steps": [{"name": k, "text": v} for k, v in STEP_TEXT.items()]}


# ---- Inputs: a folder of imzML files on the server ---------------------------------------------------------
def _header(p: Path) -> dict:
    """Polarity, spectrum count and pixel size from the start of the imzML file (no imzML library needed here)."""
    out = {"polarity": None, "n_spectra": None, "pixel_size_um": None}
    try:
        with open(p, "rb") as fh:
            head = fh.read(200_000).decode("utf-8", "ignore")
    except OSError:
        return out
    if "MS:1000129" in head or "negative scan" in head:
        out["polarity"] = "negative"
    elif "MS:1000130" in head or "positive scan" in head:
        out["polarity"] = "positive"
    m = re.search(r'<spectrumList[^>]*count="(\d+)"', head)
    out["n_spectra"] = int(m.group(1)) if m else None
    m = re.search(r'(?:IMS:1000046|pixel size x|pixel size \(x\))"[^>]*value="([0-9.]+)"', head) or \
        re.search(r'value="([0-9.]+)"[^>]*(?:IMS:1000046|pixel size x)', head)
    out["pixel_size_um"] = float(m.group(1)) if m else None
    return out


MODES = ("negative", "positive", "metabolite_negative", "metabolite_positive")


def _mode_of(name: str, polarity: str | None) -> str:
    """From the header's polarity, else the file name; 'unknown' when neither says (the user then tells us)."""
    n = name.lower()
    pol = polarity or ("positive" if re.search(r"(^|[_\-. ])pos(itive)?($|[_\-. ])", n) else
                       "negative" if re.search(r"(^|[_\-. ])neg(ative)?($|[_\-. ])", n) else None)
    if pol is None:
        return "unknown"
    analyte = "metabolite" if re.search(r"(^|[_\-. ])met(abolites?)?($|[_\-. ])", n) else "lipid"
    return f"{'metabolite_' if analyte == 'metabolite' else ''}{pol}"


def slide_key(name: str) -> str:
    """'slide_e_lip_neg.imzML' and 'slide_e_lip_pos.imzML' -> 'slide_e': files of one slide in different modes."""
    stem = Path(name).name.rsplit(".", 1)[0]
    key = MODE_TOKENS.sub(r"\1", stem)
    key = re.sub(r"[_\-. ]{2,}", "_", key).strip("_-. ")
    return key or stem


def inspect_folder(path: Path) -> dict:
    """imzML files (up to three folders deep) with their mode and slide, and a sample sheet if there is one."""
    if not path.is_dir():
        raise MsiError("Choose a folder that holds the .imzML and .ibd files.")
    files = []
    for p in sorted(path.rglob("*")):
        if p.suffix.lower() != ".imzml" or len(p.relative_to(path).parts) > 4 or any(x.startswith(".") for x in p.relative_to(path).parts):
            continue
        ibd = next((q for q in (p.with_suffix(".ibd"), p.with_suffix(".IBD")) if q.exists()), None)
        h = _header(p)
        files.append({"rel": str(p.relative_to(path)), "name": p.name, "ibd": ibd is not None,
                      "size_gb": round(((p.stat().st_size + (ibd.stat().st_size if ibd else 0)) / 1e9), 3),
                      **h, "mode": _mode_of(str(p.relative_to(path)), h["polarity"]), "slide": slide_key(p.name)})
    if not files:
        raise MsiError("No .imzML files in this folder (or the three folders below it).")
    sheet = None
    for c in sorted(path.glob("*.csv")) + sorted(path.glob("*.tsv")):
        try:
            df = pd.read_csv(c, sep="\t" if c.suffix == ".tsv" else ",", dtype=str, keep_default_na=False)
        except Exception:  # noqa: BLE001
            continue
        if "sample_id" in df.columns and any(col.startswith("imzml_") for col in df.columns):
            sheet = {"file": c.name, "rows": df.to_dict("records")}
            break
    slides = sorted({f["slide"] for f in files})
    return {"files": files, "slides": slides, "modes": sorted({f["mode"] for f in files}), "sheet": sheet,
            "missing_ibd": [f["name"] for f in files if not f["ibd"]]}


# ---- The example: the lab's own data on this server ------------------------------------------------------
# Real MALDI-MSI data are large and often unpublished, so the example is not downloaded or made up: it is a folder on
# the server ($MSI_EXAMPLE_DIR, default $COPILOT_HOME/examples/msi, usually a link to a study's folder) with the imzML
# files, a sample_sheet.csv (sample_id, group, section, imzml_<mode> ...) and an optional example.yaml (title,
# description, species, tissue, matrix, pixel_size_um, plane, control, case, internal_standards). It never leaves the
# server and is never part of a code bank.
def example_dir() -> Path:
    return Path(os.environ.get("MSI_EXAMPLE_DIR") or home() / "examples" / "msi")


def _example_meta(d: Path) -> dict:
    p = d / "example.yaml"
    if not p.exists():
        return {}
    import yaml
    try:
        return yaml.safe_load(p.read_text()) or {}
    except Exception:  # noqa: BLE001
        return {}


def example_status() -> dict:
    d = example_dir()
    ready = (d / "sample_sheet.csv").exists()
    meta = _example_meta(d) if ready else {}
    return {"ready": ready, "title": meta.get("title") if ready else None,
            "brain": ready and str(meta.get("tissue", "")).lower() == "brain",
            "why": None if ready else (f"No example data on this server: link a study's folder (imzML files and a sample_sheet.csv) "
                                       f"to {d}.")}


def prepare_example() -> Path:
    st = example_status()
    if not st["ready"]:
        raise MsiError(st["why"])
    return example_dir()


def example_spec() -> dict:
    """The example folder and its setup, from its sample_sheet.csv and example.yaml (the chat still explains it)."""
    d = prepare_example()
    info = inspect_folder(d)
    meta = _example_meta(d)
    df = pd.read_csv(d / "sample_sheet.csv", dtype=str, keep_default_na=False)
    img = [c for c in df.columns if c.startswith("imzml_")]
    rows = []
    for r in df.to_dict("records"):
        f = next((r[c] for c in img if r.get(c)), "")
        if f:
            rows.append({"sample_id": r["sample_id"], "group": r["group"], "slide": slide_key(Path(f).name), "section": int(r.get("section") or 1),
                         **{k: str(r[k]).strip() for k in ("pair", "sex", "animal") if str(r.get(k) or "").strip()}})
    groups = list(dict.fromkeys(r["group"] for r in rows))
    ref = next((g for g in groups if g.lower() in ("control", "wt", "wild type", "wildtype", "ctrl")), groups[0] if groups else "")
    first = lambda col: (df[col].iloc[0] if col in df.columns and len(df) else "")   # noqa: E731
    return {"folder": str(d), "folder_label": meta.get("label") or f"Example: {meta.get('title') or d.name}",
            "files": info["files"], "rows": rows,
            "control": meta.get("control") or ref, "case": meta.get("case") or next((g for g in groups if g != ref), ""),
            "species": meta.get("species") or first("species"), "tissue": meta.get("tissue") or first("tissue"),
            "matrix": meta.get("matrix") or "", "matrix_by_mode": meta.get("matrix_by_mode") or {},
            "internal_standards": meta.get("internal_standards") or "none",
            "pixel_size_um": float(meta["pixel_size_um"]) if meta.get("pixel_size_um") else None,
            "plane": meta.get("plane") or "auto", "bregma": clean_bregma(meta.get("bregma")),
            "guide": str(meta.get("guide") or "auto"),
            "title": meta.get("title") or "Example",
            "description": meta.get("description") or f"{len(rows)} sections from {len(info['files'])} imzML files ({', '.join(groups)})."}


# ---- Setup assistant -----------------------------------------------------------------------------------------
SETUP_PROMPT = """You set up a spatial lipidomics (MALDI mass spectrometry imaging) analysis on PoleStarAI for a biologist
with no computational background. The analysis is the lab's tested code bank; you only fill in the sample sheet and a
few settings. Speak plainly and briefly (2-4 sentences), say what you filled in and ask about anything you could not
tell. Never invent samples or groups the user did not describe.

You get the imzML files found in the chosen folder (each with its ion mode and its slide: files of the same slide in
different modes share the slide name), the current setup, and the conversation. Fill in:
- rows: one per tissue SECTION: sample_id (short, letters/digits/_), group, slide (one of the slide names), section
  (1, 2, ... counted top to bottom, or left to right, along the slide as it was imaged). A slide holding two sections
  has two rows with sections 1 and 2. If the user says e.g. "slides E-K each have a control on top and a knockout
  below", make those rows. If the user describes animals with several sections, use the animal in sample_id.
- control and case: the two groups to compare (control = the reference, e.g. WT, untreated, vehicle).
- species and tissue (e.g. mouse, brain: this turns on the Allen mouse brain atlas regions). Empty if not said.
- matrix: DAN, DHB, CHCA, 9-AA, norharmane, none or unknown (the matrix of all ion modes, or of most of them).
- matrix_by_mode: only when the ion modes used different matrices (e.g. "norharmane for negative, DHB for positive"):
  one entry per ion mode found in the files, {mode, matrix}. Empty when one matrix was used throughout.
- internal_standards: "splash_msi" if the user says an internal-standard mix (e.g. Avanti MSI SPLASH, "SPLASH",
  deuterated standards) was sprayed over the sections; "none" if not or not said.
- file_modes: only for files whose mode is "unknown" (the file does not record its polarity) and the user says
  which ion mode they are (e.g. "the MALDI-2 files are positive", "S4 is negative"): {file, mode} with mode
  negative, positive, metabolite_negative or metabolite_positive. Never guess a polarity the user did not give;
  if files are unknown and the user has not said, ask which ion mode each kind of file is.
- plane: how brain sections were cut, "coronal" or "sagittal", if the user says it; else "auto" (the atlas step
  then works it out from the data).
- pixel_size_um only if the user says it.
- bregma: for coronal mouse brain sections, the range of levels the sections come from, in mm from bregma (+ anterior,
  - posterior), only if the user gives one (e.g. "around bregma -1.8" -> [-1.2, -2.4]; "between -1.3 and -2.5" ->
  [-1.3, -2.5]); else null.
Keep what the current setup already has unless the user changes it. If something essential is missing (which section
is which group), ask in 'answer' and leave those rows out rather than guessing."""

SETUP_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "rows": {"type": "array", "maxItems": 200, "items": {"type": "object", "properties": {
            "sample_id": {"type": "string"}, "group": {"type": "string"}, "slide": {"type": "string"},
            "section": {"type": "integer"}}, "required": ["sample_id", "group", "slide", "section"]}},
        "control": {"type": "string"}, "case": {"type": "string"},
        "species": {"type": "string"}, "tissue": {"type": "string"},
        "matrix": {"type": "string", "enum": [*MATRICES, "none", "unknown"]},
        "matrix_by_mode": {"type": "array", "maxItems": 4, "items": {"type": "object", "properties": {
            "mode": {"type": "string"}, "matrix": {"type": "string", "enum": [*MATRICES, "none"]}},
            "required": ["mode", "matrix"]}},
        "internal_standards": {"type": "string", "enum": ["none", *INTERNAL_STANDARDS]},
        "plane": {"type": "string", "enum": list(PLANES)},
        "file_modes": {"type": "array", "maxItems": 400, "items": {"type": "object", "properties": {
            "file": {"type": "string"}, "mode": {"type": "string", "enum": list(MODES)}}, "required": ["file", "mode"]}},
        "pixel_size_um": {"type": ["number", "null"]},
        "bregma": {"type": ["array", "null"], "items": {"type": "number"}, "maxItems": 2},
        "title": {"type": "string"},
    },
    "required": ["answer", "rows", "control", "case", "species", "tissue", "matrix"],
}
ID_OK = re.compile(r"[^A-Za-z0-9_.\-]+")


def _clean_id(x) -> str:
    return ID_OK.sub("_", str(x or "").strip()).strip("_")[:40]


def assist(spec: dict, messages: list[dict], llm) -> dict:
    """The setup assistant's turn: an answer and an updated setup (never anything the files do not support)."""
    files = spec.get("files") or []
    slides = sorted({f["slide"] for f in files})
    current = {k: spec.get(k) for k in ("rows", "control", "case", "species", "tissue", "matrix", "matrix_by_mode",
                                         "internal_standards", "plane", "pixel_size_um", "bregma", "title")}
    user = json.dumps({"files": [{k: f.get(k) for k in ("name", "mode", "slide", "polarity", "n_spectra")} for f in files],
                       "slides": slides, "current_setup": current,
                       "conversation": [{"from": m.get("role"), "text": str(m.get("text", ""))[:1500]} for m in messages[-10:]]})
    try:
        a = llm.chat_json(SETUP_PROMPT, user, SETUP_SCHEMA, max_tokens=2500)
    except Exception as e:  # noqa: BLE001
        return {"answer": f"The setup assistant is not available right now ({e}). You can fill in the table yourself.",
                "setup": current, "changes": []}
    rows, seen = [], set()
    keep = {r.get("sample_id"): r for r in current.get("rows") or []}    # pair / sex the sheet or the design review gave
    for r in a.get("rows") or []:
        sid, slide = _clean_id(r.get("sample_id")), str(r.get("slide") or "")
        if not sid or sid in seen or slide not in slides:
            continue
        seen.add(sid)
        rows.append({"sample_id": sid, "group": _clean_id(r.get("group")), "slide": slide, "section": max(1, int(r.get("section") or 1)),
                     **{k: keep[sid][k] for k in ("pair", "sex", "animal") if sid in keep and keep[sid].get(k)}})
    new = dict(current)
    if rows:
        new["rows"] = rows
    for k in ("control", "case", "species", "tissue"):
        v = _clean_id(a.get(k)) if k in ("control", "case") else str(a.get(k) or "").strip().lower()[:40]
        if v:
            new[k] = v
    if a.get("matrix") in MATRICES or a.get("matrix") == "none":
        new["matrix"] = a["matrix"]
    modes = {f.get("mode") for f in files}
    by_mode = {e["mode"]: e["matrix"] for e in a.get("matrix_by_mode") or []
               if isinstance(e, dict) and e.get("mode") in modes and (e.get("matrix") in MATRICES or e.get("matrix") == "none")}
    if "matrix_by_mode" in a:
        new["matrix_by_mode"] = by_mode if len(set(by_mode.values())) > 1 or len(by_mode) < len(modes) else {}
        if by_mode and not new["matrix_by_mode"]:      # the same matrix everywhere: just the shared one
            new["matrix"] = next(iter(by_mode.values()))
    if a.get("plane") in ("coronal", "sagittal") or (a.get("plane") == "auto" and not current.get("plane")):
        new["plane"] = a["plane"]
    if a.get("internal_standards") in ("none", *INTERNAL_STANDARDS):
        new["internal_standards"] = a["internal_standards"]
    b = clean_bregma(a.get("bregma"))
    if b:
        new["bregma"] = b
        if new.get("plane") in (None, "", "auto"):
            new["plane"] = "coronal"           # a bregma range means coronal sections
    if isinstance(a.get("pixel_size_um"), (int, float)) and 1 <= a["pixel_size_um"] <= 1000:
        new["pixel_size_um"] = float(a["pixel_size_um"])
    if str(a.get("title") or "").strip():
        new["title"] = str(a["title"]).strip()[:80]
    changes = [k for k in new if new.get(k) != current.get(k)]
    said = {e["file"]: e["mode"] for e in a.get("file_modes") or [] if isinstance(e, dict) and e.get("mode") in MODES}
    new_files = [dict(f, mode=said.get(f["name"], said.get(f.get("rel"), f.get("mode")))) if f.get("mode") not in MODES else f
                 for f in files]
    out = {"answer": str(a.get("answer") or "").strip() or "I filled in what I could; please check the table.",
           "setup": new, "changes": changes}
    if new_files != files:
        out["files"] = new_files
        out["changes"].append("file_modes")
    return out


def clean_bregma(v) -> list[float] | None:
    """[from, to] in mm from bregma (a single number -> +-0.6 mm around it); None if not a plausible mouse level."""
    if v is None or v == "" or v == []:
        return None
    vals = v if isinstance(v, (list, tuple)) else [v]
    try:
        vals = [float(x) for x in vals if x is not None and str(x).strip() != ""]
    except (TypeError, ValueError):
        return None
    if not vals or not all(-8.5 <= x <= 6.0 for x in vals):
        return None
    if len(vals) == 1:
        vals = [vals[0] + 0.6, vals[0] - 0.6]
    lo, hi = max(vals[:2]), min(vals[:2])
    if lo - hi < 0.2:
        lo, hi = lo + 0.3, hi - 0.3
    return [round(lo, 2), round(hi, 2)]


GUIDES = ("auto", "neutral")


def check(spec: dict) -> dict:
    """Plain-language checks of a setup before it can start (the code bank checks again in MS01)."""
    lines: list[dict] = []

    def add(status: str, text: str):
        lines.append({"status": status, "text": text})
    files = spec.get("files") or []
    rows = spec.get("rows") or []
    slides = {f["slide"] for f in files}
    if not files:
        add("fail", "Choose the folder with your imzML files first.")
    used = {r.get("slide") for r in rows}
    missing = [f["name"] for f in files if not f.get("ibd") and (f["slide"] in used or not rows)]
    if missing:
        add("fail", f"These imzML files have no .ibd file next to them: {', '.join(missing[:5])}.")
    unused = sorted({f["name"] for f in files if rows and f["slide"] not in used})
    if unused:
        add("warn", f"{len(unused)} file{'s' if len(unused) > 1 else ''} not in the sample table, so not analysed: "
            f"{', '.join(unused[:4])}{' …' if len(unused) > 4 else ''}.")
    unknown = [f["name"] for f in files if f.get("mode") not in MODES and (f["slide"] in used or not rows)]
    if unknown:
        add("fail", f"{len(unknown)} file{'s do' if len(unknown) > 1 else ' does'} not record the ion mode "
            f"({', '.join(unknown[:3])}{' …' if len(unknown) > 3 else ''}): choose it in the file list, or tell PoleStarAI "
            "(e.g. 'the MALDI-2 files are positive mode').")
    dup = sorted({(f["slide"], f["mode"]) for f in files if f["slide"] in used and
                  sum(g["slide"] == f["slide"] and g["mode"] == f["mode"] for g in files) > 1})
    for sl, mo in dup:
        add("fail", f"Slide '{sl}' has more than one {mo.replace('_', ' ')} file: give each file its own slide name, "
            "or keep only the one to analyse.")
    if not rows:
        add("fail", "The sample table is empty: tell the assistant which section is which sample and group.")
    ids = [r["sample_id"] for r in rows]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        add("fail", f"Each section needs its own name; repeated: {', '.join(dup)}.")
    for s in sorted({r["slide"] for r in rows} - slides):
        add("fail", f"Slide '{s}' has no imzML file in the folder.")
    for s in sorted(slides):
        secs = sorted(int(r["section"]) for r in rows if r["slide"] == s)
        if secs and secs != list(range(1, len(secs) + 1)):
            add("fail", f"Sections on slide '{s}' must be numbered 1, 2, ... (now {', '.join(map(str, secs))}).")
    groups = sorted({r["group"] for r in rows if r.get("group")})
    if any(not r.get("group") for r in rows):
        add("fail", "Every section needs a group.")
    ctl, case = spec.get("control"), spec.get("case")
    if len(groups) < 2:
        add("warn", "Only one group: the run will describe the tissue but not compare groups.")
    elif ctl not in groups or case not in groups:
        add("fail", f"Choose the two groups to compare (the groups are {', '.join(groups)}).")
    n = {g: sum(r["group"] == g for r in rows) for g in groups}
    if ctl in n and case in n:
        k = min(n[ctl], n[case])
        add("pass" if k >= 3 else "warn", f"{n[ctl]} {ctl} and {n[case]} {case} sections"
            + ("" if k >= 3 else ": below 3 per group the groups are described but not tested"))
        paired = all(sorted(r["group"] for r in rows if r["slide"] == s) == sorted([ctl, case]) for s in {r["slide"] for r in rows})
        pairs = {}
        for r in rows:
            if str(r.get("pair") or "").strip():
                pairs.setdefault(str(r["pair"]).strip(), []).append(r["group"])
        complete = bool(pairs) and all(sorted(g) == sorted([ctl, case]) for g in pairs.values()) and \
            sum(len(g) for g in pairs.values()) == len([r for r in rows if r["group"] in (ctl, case)])
        if pairs and not complete:
            add("fail", "The pair column must give every section exactly one partner of the other group "
                        f"({len(pairs)} pairs now; check the table, or clear the pairs).")
        elif complete:
            cross = sum(len({r["slide"] for r in rows if str(r.get("pair") or "").strip() == p}) > 1 for p in pairs)
            add("pass", f"Compared in {len(pairs)} pairs" + (f" ({cross} across slides)" if cross else "")
                + f": each {case} section against its own {ctl}.")
        else:
            add("pass", "Every slide holds one section of each group: the groups are compared within slides (paired), which "
                        "cancels slide-to-slide differences." if paired else
                "The comparison is unpaired (slides do not each hold one section of each group). The design review can "
                "suggest pairs.")
        sexes = {str(r.get("sex") or "").strip() for r in rows} - {""}
        if len(sexes) >= 2:
            def _n(sx):     # pairs within that sex (when paired), else the smaller group
                if complete:
                    return sum(all(str(r.get("sex") or "").strip() == sx for r in rows if str(r.get("pair") or "").strip() == p)
                               for p in pairs)
                return min(sum(r["group"] == g and str(r.get("sex") or "").strip() == sx for r in rows) for g in (ctl, case))
            enough = [sx for sx in sorted(sexes) if _n(sx) >= 3]
            if enough:
                add("pass", f"Sex is in the table ({', '.join(sorted(sexes))}): the tests are also run within "
                    + ("each sex" if len(enough) == len(sexes) else ", ".join(enough)) + " (exploratory).")
            else:
                add("pass", f"Sex is in the table ({', '.join(sorted(sexes))}), but no sex has 3 "
                    + ("pairs" if complete else "sections per group") + ", so the tests are not repeated within each sex.")
    sp, ti = (spec.get("species") or "").lower(), (spec.get("tissue") or "").lower()
    if sp in ("mouse", "mus musculus") and ("brain" in ti or ti in ("cortex", "hippocampus", "cerebellum", "striatum")):
        atlas = references()["allen_atlas"]
        bregma = clean_bregma(spec.get("bregma"))
        pl = "coronal" if bregma else (spec.get("plane") if spec.get("plane") in ("coronal", "sagittal") else None)
        add("pass" if atlas else "warn", "Mouse brain: each section will be registered to the Allen mouse brain atlas, and the "
            "groups also compared in white matter, cortex, hippocampus and other regions ("
            + (f"{pl} sections" if pl else "coronal or sagittal: the plane is found from the data; say it if you know it")
            + (f", searched between bregma {bregma[0]:+.1f} and {bregma[1]:+.1f} mm" if bregma else "")
            + ")."
            + ("" if atlas else " The atlas is not cached yet; it will be downloaded on first use."))
        if not bregma and pl != "sagittal":
            add("warn", "Bregma level not given: the whole brain is searched. Coronal sections in front of and behind the "
                        "middle can look alike; if you know the level (e.g. 'around bregma -1.8'), give it.")
        if str(spec.get("guide") or "auto") == "neutral":
            add("pass", "Registration guide: a white-matter lipid that varies little between sections (for conditions "
                        "that change sulfatides).")
    else:
        add("pass", "Regions: the whole section plus tissue territories found in the data"
                    + (" (the Allen atlas regions are for mouse brain)" if sp or ti else
                       ". Tell the assistant the species and tissue: for mouse brain the Allen atlas regions are used too."))
    modes = sorted({f["mode"] for f in files if f.get("mode") in MODES and (f["slide"] in used or not rows)})
    mats = matrix_by_mode(spec, modes)
    unknown = [m for m in modes if not mats[m] or mats[m] == "unknown"]
    if unknown and len(unknown) == len(modes):
        add("warn", "Matrix not given: matrix ions are not removed from the tissue signal (say e.g. 'DAN' or 'DHB').")
    elif unknown:
        add("warn", f"No matrix for {', '.join(m.replace('_', ' ') for m in unknown)}: its matrix ions are not removed.")
    if len({mats[m] for m in modes}) > 1:
        add("pass", "Matrix per ion mode: " + "; ".join(f"{m.replace('_', ' ')} {mats[m] or 'not given'}" for m in modes) + ".")
    ist = spec.get("internal_standards")
    if ist in INTERNAL_STANDARDS:
        old = not _version_at_least(codebank_version(), (0, 3, 0))
        add("warn" if old else "pass", f"Internal standards: {INTERNAL_STANDARDS[ist]}. Their peaks are set aside: they are "
            "sprayed on glass and tissue alike, so they are not reported as lipid changes."
            + (" The installed code bank is older than 0.3.0 and does not know them yet: update it first." if old else ""))
    if modes:
        add("pass", f"Ion modes: {', '.join(m.replace('_', ' ') for m in modes)}; each is analysed on its own.")
    return {"ok": not any(l["status"] == "fail" for l in lines), "lines": lines}


# ---- Jobs -------------------------------------------------------------------------------------------------
def _job_dir(job_id: str) -> Path:
    if not job_id or any(ch not in "0123456789abcdef-" for ch in job_id):
        raise KeyError(job_id)
    d = root() / "jobs" / job_id
    if not (d / "job.json").exists():
        raise KeyError(job_id)
    return d


def run_dir(d: Path) -> Path | None:
    runs = sorted(p for p in (d / "runs").iterdir() if p.is_dir()) if (d / "runs").exists() else []
    return runs[-1] if runs else None


class MsiManager:
    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="msi")
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def load(self, job_id: str) -> dict:
        return json.loads((_job_dir(job_id) / "job.json").read_text())

    def _save(self, job: dict) -> None:
        d = root() / "jobs" / job["id"]
        (d / "job.json.tmp").write_text(json.dumps(job, indent=2))
        (d / "job.json.tmp").replace(d / "job.json")

    def _update(self, job_id: str, **fields) -> dict:
        with self._lock:
            job = self.load(job_id)
            job.update(fields)
            self._save(job)
            return job

    def all(self) -> list[dict]:
        r = root() / "jobs"
        if not r.exists():
            return []
        return [json.loads((d / "job.json").read_text()) for d in sorted(r.iterdir(), reverse=True) if (d / "job.json").exists()]

    def recover(self) -> None:
        for j in self.all():
            if j["status"] not in FINAL:
                self._update(j["id"], status="interrupted", finished=_now(), error="The site was stopped while this analysis was running. Start it again.")

    def start(self, spec: dict) -> dict:
        chk = check(spec)
        if not chk["ok"]:
            raise MsiError(" ".join(l["text"] for l in chk["lines"] if l["status"] == "fail"))
        folder = Path(spec["folder"])
        used = {r["slide"] for r in spec["rows"]}
        files = [f for f in spec["files"] if f["slide"] in used and f.get("mode") in MODES]
        modes = sorted({f["mode"] for f in files})
        job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        d = root() / "jobs" / job_id
        d.mkdir(parents=True)
        by_slide_mode = {(f["slide"], f["mode"]): str((folder / f["rel"]).resolve()) for f in files}
        sp, ti = (spec.get("species") or "").strip().lower(), (spec.get("tissue") or "").strip().lower()
        extra = [c for c in ("pair", "sex", "animal") if any(str(r.get(c) or "").strip() for r in spec["rows"])]
        with open(d / "sample_sheet.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["sample_id", "group", "slide", "section"] + extra + (["species"] if sp else []) + (["tissue"] if ti else [])
                       + [f"imzml_{m}" for m in modes])
            for r in spec["rows"]:
                w.writerow([r["sample_id"], r["group"], r["slide"], int(r["section"])] + [_clean_id(r.get(c)) for c in extra]
                           + ([sp] if sp else []) + ([ti] if ti else []) + [by_slide_mode.get((r["slide"], m), "") for m in modes])
        mat = spec.get("matrix")
        mats = matrix_by_mode(spec, modes)
        ist = spec.get("internal_standards") if spec.get("internal_standards") in INTERNAL_STANDARDS else None
        params = {"run_name": _clean_id(spec.get("title") or f"{spec.get('case')}_vs_{spec.get('control')}") or "msi",
                  "sample_sheet": str(d / "sample_sheet.csv"), "data_dir": str(folder), "cache_dir": str(cache_dir()),
                  "modes": {m: {"polarity": "positive" if m.endswith("positive") else "negative",
                                "analyte": "metabolite" if m.startswith("metabolite") else "lipid",
                                **({"matrix": MATRICES.get(mats[m]) or "none"} if mats[m] != mat else {})} for m in modes},
                  "design": {"control": spec.get("control"), "case": spec.get("case"),
                             **({"replicate_column": "animal"} if "animal" in extra else {})},
                  "acquisition": {"matrix_formula": MATRICES.get(mat), "pixel_size_um": spec.get("pixel_size_um") or None}}
        if ist:
            params["internal_standards"] = ist
        regions_p = {}
        if spec.get("plane") in ("coronal", "sagittal"):
            regions_p["atlas_plane"] = spec["plane"]
        bregma = clean_bregma(spec.get("bregma"))
        if bregma:
            regions_p.update(ap_search_bregma_mm=bregma, atlas_plane="coronal")
        guide = str(spec.get("guide") or "auto").strip()
        if guide and guide != "auto":
            regions_p["guide"] = guide[:60]
        if regions_p:
            params["regions"] = regions_p
        import yaml
        (d / "params.yaml").write_text(yaml.safe_dump(params, sort_keys=False))
        job = {"id": job_id, "kind": "msi", "status": "queued", "created": _now(), "started": None, "finished": None, "error": None,
               "title": (spec.get("title") or f"{spec.get('case')} vs {spec.get('control')}").strip()[:80],
               "description": spec.get("description") or "", "folder": str(folder), "folder_label": spec.get("folder_label"),
               "modes": modes, "rows": spec["rows"], "control": spec.get("control"), "case": spec.get("case"),
               "species": sp, "tissue": ti, "matrix": mat,
               "matrix_by_mode": {m: mats[m] for m in modes} if len(set(mats.values())) > 1 else {},
               "internal_standards": ist or "none", "plane": "coronal" if bregma else (spec.get("plane") or "auto"),
               "bregma": bregma, "guide": guide or "auto", "pair_column": "pair" in extra, "sex_column": "sex" in extra,
               "design_review": spec.get("design_review") or None,
               "extra_analyses": [x for x in (spec.get("extra_analyses") or []) if isinstance(x, dict) and x.get("approved")][:5],
               "ai_model": spec.get("ai_model") if spec.get("ai_model") in ("local", "claude") else "local",
               "transcript": spec.get("transcript") or [],
               "codebank_version": codebank_version()}
        self._save(job)
        self._pool.submit(self._run, job_id)
        return job

    def _run(self, job_id: str) -> None:
        d = root() / "jobs" / job_id
        if self.load(job_id)["status"] == "cancelled":
            return
        py = python()
        if not py:
            self._update(job_id, status="failed", finished=_now(), error=status()["why"])
            return
        self._update(job_id, status="running", started=_now())
        cmd = [py, str(codebank_dir() / "scripts" / "run_msi.py"), "--config", str(d / "params.yaml"), "--outdir", str(d / "runs")]
        try:
            with open(d / "console.log", "w") as log:
                env = dict(os.environ, PYTHONPATH=str(codebank_dir()), MPLBACKEND="Agg")
                proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=codebank_dir(), start_new_session=True, env=env)
                self._procs[job_id] = proc
                code = proc.wait()
        finally:
            self._procs.pop(job_id, None)
        if self.load(job_id)["status"] == "cancelled":
            self._update(job_id, finished=_now())
            return
        rd = run_dir(d)
        st = _json(rd / "run_status.json").get("state") if rd else None
        ok = code == 0 and st == "done"
        job = self._update(job_id, status="success" if ok else "failed", finished=_now(), exit_code=code,
                           error=None if ok else failure_text(d))
        if ok and job.get("extra_analyses"):
            start_ai(job_id)

    def ai_context(self, job: dict) -> str:
        rows = job.get("rows") or []
        dr = job.get("design_review") or {}
        return (f"Title: {job.get('title')}. {job.get('description') or ''}\n"
                f"Groups: {job.get('control')} (reference) vs {job.get('case')}; {len(rows)} sections; species {job.get('species') or '?'}, "
                f"tissue {job.get('tissue') or '?'}; ion modes {', '.join(job.get('modes') or [])}.\n"
                f"Design review: {dr.get('summary', '')}")

    def cancel(self, job_id: str) -> dict:
        job = self.load(job_id)
        if job["status"] in FINAL:
            return job
        proc = self._procs.get(job_id)
        self._update(job_id, status="cancelled", finished=_now(), error="Cancelled.")
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        return self.load(job_id)


msi_jobs = MsiManager()


def _json(p: Path | None, default=None):
    try:
        return json.loads(Path(p).read_text()) if p else (default if default is not None else {})
    except (OSError, ValueError):
        return default if default is not None else {}


def failure_text(d: Path) -> str:
    rd = run_dir(d)
    if rd:
        v = _json(rd / "MS01_validate_inputs" / "validation.json")
        if v.get("errors"):
            return " ".join(v["errors"])
        stt = _json(rd / "run_status.json")
        step = stt.get("failed_step")
        if step and (rd / "logs" / f"{step}.log").exists():
            lines = [l for l in (rd / "logs" / f"{step}.log").read_text(errors="ignore").splitlines() if "ERROR" in l]
            if lines:
                return f"{STEP_TEXT.get(step, step)} failed: " + lines[-1].split("ERROR", 1)[-1].strip(" :")
    tail = (d / "console.log").read_text(errors="ignore").strip().splitlines()[-3:] if (d / "console.log").exists() else []
    return " ".join(tail)[-400:] or "The analysis stopped."


def progress(d: Path, job: dict) -> list[dict]:
    rd = run_dir(d)
    st = _json(rd / "run_status.json") if rd else {}
    done = set(st.get("done") or [])
    out = []
    for name, text in STEP_TEXT.items():
        s = "done" if name in done else "running" if st.get("current_step") == name and job["status"] == "running" else \
            "failed" if st.get("failed_step") == name else "waiting"
        out.append({"name": name, "text": text, "status": s, "seconds": st.get(f"seconds_{name}")})
    return out


# ---- Results ------------------------------------------------------------------------------------------------
def _rd(job_id: str) -> Path:
    rd = run_dir(_job_dir(job_id))
    if not rd:
        raise KeyError(job_id)
    return rd


def _csv(p: Path) -> pd.DataFrame | None:
    try:
        return pd.read_csv(p, keep_default_na=False, na_values=[""]) if p.exists() else None
    except Exception:  # noqa: BLE001
        return None


def _truthy(s: pd.Series) -> pd.Series:
    return s.astype(str).isin(["True", "true", "1"])


def _r(v, d=4):
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, str) and v in ("True", "False"):
        return v == "True"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None if v is None or (isinstance(v, float) and np.isnan(v)) else v
    if not np.isfinite(f):
        return None
    return float(f"{f:.{d}g}")


def headline(rd: Path, job: dict) -> list[str]:
    s = _json(rd / "run_summary.json")
    design = s.get("design") or _json(rd / "MS01_validate_inputs" / "design.json")
    out = []
    n = design.get("n_per_group") or {}
    if n:
        out.append(f"{sum(n.values())} sections ({', '.join(f'{v} {k}' for k, v in n.items())}), "
                   + (f"compared within slides (paired)" if design.get("paired") else "compared unpaired") + ".")
    reg = _json(rd / "MS07_regions" / "summary.json")
    if reg.get("method") == "atlas":
        out.append(f"Registered to the Allen mouse brain atlas: {reg.get('registered_ok', 0)} of {reg.get('sections', 0)} sections.")
    for m, v in (s.get("modes") or {}).items():
        d = v.get("differential") or {}
        a = v.get("annotation") or {}
        out.append(f"{m.replace('_', ' ').capitalize()} mode: {v.get('peaks', {}).get('peaks', '?')} peaks, {a.get('named', '?')} named; "
                   f"{d.get('significant_peaks_whole', 0)} change significantly in the whole section"
                   + (f", {d.get('significant_peaks_any_region', 0)} in at least one region" if d.get("regions", 0) > 1 else "")
                   + (f"; {d['normalisation_dependent']} flagged to check (normalisation)" if d.get("normalisation_dependent") else "") + ".")
    return out


def overview(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = msi_jobs.load(job_id)
    rd = run_dir(d)
    out = {"job": job, "progress": progress(d, job), "status": status(), "done": job["status"] == "success"}
    if not rd:
        return out
    design = _json(rd / "MS01_validate_inputs" / "design.json")
    val = _json(rd / "MS01_validate_inputs" / "validation.json")
    out.update(design=design, warnings=val.get("warnings") or [], run=rd.name)
    modes = []
    for m in job.get("modes") or []:
        rec = {"mode": m}
        sec = _csv(rd / "MS02_tissue_qc" / m / "sections.csv")
        if sec is not None:
            rec["sections"] = [{k: _r(v) for k, v in r.items()} for r in sec.to_dict("records")]
            rec["section_figures"] = sorted(str(p.relative_to(rd)) for p in (rd / "MS02_tissue_qc" / m / "figures").glob("sections_*.png"))
        rec["mass_accuracy"] = _json(rd / "MS02_tissue_qc" / m / "mass_accuracy.json")
        regs = _json(rd / "MS07_regions" / m / "regions.json")
        rec["regions"] = [{"name": r["name"], "kind": r["kind"], "label": r.get("label", r["name"]),
                           "sections": len(r.get("pixels_per_section") or {})} for r in regs.get("regions") or []]
        reg = _csv(rd / "MS07_regions" / m / "registration.csv")
        if reg is not None:
            rec["registration"] = [{k: _r(v) for k, v in r.items()} for r in reg.to_dict("records")]
            rec["registration_figures"] = sorted(str(p.relative_to(rd)) for p in (rd / "MS07_regions" / m / "figures").glob("registration_*.png"))
        terr = _csv(rd / "MS06_spatial" / m / "territories.csv")
        if terr is not None:
            rec["territories"] = [{k: _r(v) for k, v in r.items() if not str(k).startswith("NMF")} for r in terr.to_dict("records")]
        figd = rd / "MS09_figures" / m / "figures"
        legends = _json(figd / "legends.json")
        rec["figures"] = [{"file": f"MS09_figures/{m}/figures/{x['file']}", "pdf": f"MS09_figures/{m}/figures/{Path(x['file']).with_suffix('.pdf')}",
                           "kind": x.get("kind"), "legend": legends.get(x["file"], "")} for x in _json(figd / "index.json", [])]
        for step, sub in (("MS02_tissue_qc", ""), ("MS06_spatial", ""), ("MS07_regions", "")):
            leg = _json(rd / step / m / "figures" / "legends.json")
            for f, t in leg.items():
                if step == "MS02_tissue_qc" and f.startswith(("sections_", "mean_spectra_")):
                    continue
                if step == "MS07_regions" and f.startswith("registration_"):
                    continue
                rec["figures"].append({"file": f"{step}/{m}/figures/{f}", "pdf": f"{step}/{m}/figures/{Path(f).with_suffix('.pdf')}",
                                       "kind": "qc", "legend": t})
        rec["tables"] = {k: f"MS09_figures/{m}/tables/{k}.csv" for k in ("peaks_whole", "peaks_all_regions", "classes", "sections")
                         if (rd / "MS09_figures" / m / "tables" / f"{k}.csv").exists()}
        if (rd / "MS09_figures" / m / "tables" / "supplementary_tables.xlsx").exists():
            rec["excel"] = f"MS09_figures/{m}/tables/supplementary_tables.xlsx"
        rec["summary"] = (_json(rd / "run_summary.json").get("modes") or {}).get(m, {})
        modes.append(rec)
    out["modes"] = modes
    out["headline"] = headline(rd, job)
    if (rd / "MS10_report" / "methods.md").exists():
        out["methods_md"] = (rd / "MS10_report" / "methods.md").read_text()
    return out


def peaks_table(job_id: str, mode: str, region: str = "whole", q: str = "", only_significant: bool = False,
                limit: int = 500) -> dict:
    rd = _rd(job_id)
    P = _csv(rd / "MS08_differential" / mode / "results_peaks.csv")
    if P is None:
        return {"rows": [], "total": 0}
    P = P[P["region"] == region]
    P = P[~_truthy(P["is_isotope"])] if "is_isotope" in P else P
    if q:
        P = P[P["label"].astype(str).str.contains(q, case=False, regex=False) | P["mz"].astype(str).str.startswith(q)]
    if only_significant:
        P = P[_truthy(P["significant"])]
    P = P.assign(_s=P["q"].fillna(2)).sort_values(["_s", "p"])
    cols = [c for c in ["peak_id", "mz", "label", "lipid_class", "log2fc", "ci_low", "ci_high", "p", "q", "significant",
                        "normalisation_check", "log2fc_median", "mean_control", "mean_case", "in_family", "ppm_error"] if c in P]
    rows = [{c: _r(v) if c not in ("label", "lipid_class", "peak_id", "normalisation_check") else (None if pd.isna(v) else v)
             for c, v in r.items()} for r in P[cols].head(limit).to_dict("records")]
    for r in rows:
        r["significant"] = str(r.get("significant")) in ("True", "1", "1.0")
    return {"rows": rows, "total": int(len(P))}


def chart(job_id: str, name: str, mode: str, region: str = "whole") -> dict:
    """Chart specs for the interactive charts (frontend Chart.tsx)."""
    rd = _rd(job_id)
    job = msi_jobs.load(job_id)
    ctl, case = job.get("control"), job.get("case")
    if name == "volcano":
        P = _csv(rd / "MS08_differential" / mode / "results_peaks.csv")
        if P is None:
            return {"type": "message", "text": "No results yet."}
        P = P[(P["region"] == region) & _truthy(P["in_family"])].dropna(subset=["log2fc", "p"])
        sig = _truthy(P["significant"])
        differs = P.get("normalisation_check", pd.Series("", index=P.index)).astype(str).eq("differs")
        grp = np.where(~sig, 3, np.where(differs, 2, np.where(P["log2fc"] > 0, 0, 1)))
        y = -np.log10(P["p"].clip(lower=1e-300))
        order = np.argsort(P["p"].to_numpy())
        lab = [i for i in order if sig.to_numpy()[i]][:12]
        line = -np.log10(P.loc[sig, "p"].max()) if sig.any() else None
        return {"type": "scatter", "x": [_r(v) for v in P["log2fc"]], "y": [_r(v) for v in y], "group": grp.tolist(),
                "groups": [{"name": f"higher in {case}", "color": "#D55E00"}, {"name": f"lower in {case}", "color": "#0072B2"},
                           {"name": "significant, check normalisation", "color": "#CC79A7"}, {"name": "not significant", "color": "#9a9a9a"}],
                "label": P["label"].astype(str).tolist(), "labelled": [int(i) for i in lab],
                "fields": [{"name": "m/z", "values": [_r(v, 7) for v in P["mz"]]},
                           {"name": "log2 fold change", "values": [_r(v) for v in P["log2fc"]]},
                           {"name": "q (FDR)", "values": [_r(v) for v in P["q"]]},
                           {"name": "under median normalisation", "values": [_r(v) for v in P.get("log2fc_median", P["log2fc"])]},
                           {"name": "class", "values": P["lipid_class"].fillna("").astype(str).tolist()}],
                "xLabel": f"log2 fold change ({case} / {ctl})", "yLabel": "−log10 P", "vLines": [0],
                "hLines": [_r(line)] if line is not None else []}
    if name == "classes":
        C = _csv(rd / "MS08_differential" / mode / "results_classes.csv")
        if C is None or not len(C):
            return {"type": "message", "text": "No lipid class results (too few named lipids in a class)."}
        C = C[C["feature"].astype(str).str.startswith(("class:", "ratio:"))]
        allr = list(dict.fromkeys(C["region"]))
        regs = (["whole"] if "whole" in allr else []) + [r for r in allr if r != "whole" and not re.fullmatch(r"T\d+", r)][:3]
        regs = regs if len(regs) > 1 else allr[:4]
        feats = list(dict.fromkeys(C.loc[C["region"] == "whole", "feature"])) or list(dict.fromkeys(C["feature"]))
        series, tips = [], []
        for i, rg in enumerate(regs):
            g = C[C["region"] == rg].set_index("feature").reindex(feats)
            series.append({"name": rg.replace("_", " "), "values": [_r(v) for v in g["log2fc"]]})
        for f in feats:
            row = []
            for rg in regs:
                g = C[(C["region"] == rg) & (C["feature"] == f)]
                row.append("" if not len(g) else f"{rg}: log2FC {_r(g['log2fc'].iloc[0], 3)} "
                           f"(95% CI {_r(g['ci_low'].iloc[0], 3)} to {_r(g['ci_high'].iloc[0], 3)}), q {_r(g['q'].iloc[0], 2)}")
            tips.append(row)
        return {"type": "bar", "orientation": "h", "categories": [f.split(":", 1)[1] for f in feats], "series": series,
                "tooltips": tips, "refLines": [0], "xLabel": f"log2 fold change ({case} / {ctl})"}
    if name == "region_heatmap":
        P = _csv(rd / "MS08_differential" / mode / "results_peaks.csv")
        if P is None:
            return {"type": "message", "text": "No results yet."}
        P = P[_truthy(P["in_family"])]
        top = P[P["region"] == "whole"].assign(_s=lambda x: x["q"].fillna(2)).sort_values(["_s", "p"]).head(25)
        regs = list(dict.fromkeys(P["region"]))
        sub = P[P["peak_id"].isin(top["peak_id"])]
        H = sub.pivot_table(index="label", columns="region", values="log2fc").reindex(index=top["label"].unique(), columns=regs)
        Q = sub.pivot_table(index="label", columns="region", values="q").reindex(index=H.index, columns=regs)
        txt = [["*" if np.isfinite(q) and q < 0.05 else "" for q in row] for row in Q.to_numpy()]
        lim = float(np.nanmax(np.abs(H.to_numpy()))) if H.size and np.isfinite(H.to_numpy()).any() else 1
        return {"type": "heatmap", "rows": H.index.tolist(), "cols": [r.replace("_", " ") for r in regs],
                "values": [[_r(v) for v in row] for row in H.to_numpy()], "scale": "diverging", "zMin": -lim, "zMax": lim,
                "zLabel": f"log2 fold change ({case} / {ctl})", "valueText": txt,
}
    if name == "sections_pca":
        S = _csv(rd / "MS09_figures" / mode / "figures" / "source_data" / "sections_pca.csv")
        if S is None:
            return {"type": "message", "text": "No PCA (too few sections or peaks)."}
        gs = [g for g in [ctl, case] if g in set(S["group"])] + sorted(set(S["group"]) - {ctl, case})
        cols = ["#0072B2", "#D55E00", "#009E73", "#CC79A7"]
        return {"type": "scatter", "x": [_r(v) for v in S["PC1"]], "y": [_r(v) for v in S["PC2"]],
                "group": [gs.index(g) for g in S["group"]], "groups": [{"name": g, "color": cols[i % 4]} for i, g in enumerate(gs)],
                "label": S["unit"].astype(str).tolist(), "labelled": list(range(len(S))), "radius": 6,
                "xLabel": "PC1", "yLabel": "PC2"}
    raise KeyError(name)


# ---- Images: ion images and region maps, as small indexed images per section ---------------------------------
def _encode(img: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(img, dtype=np.uint8).tobytes()).decode()


def _section_images(x, y, sec, values, names) -> list[dict]:
    out = []
    for k, name in enumerate(names):
        sel = sec == k
        if not sel.any():
            continue
        xs, ys = x[sel], y[sel]
        w, h = int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)
        img = np.full((h, w), 255, np.uint8)
        img[ys - ys.min(), xs - xs.min()] = values[sel]
        out.append({"name": str(name), "width": w, "height": h, "data": _encode(img)})
    return out


def ion_image_index(job_id: str, mode: str) -> dict:
    rd = _rd(job_id)
    p = rd / "MS09_figures" / mode / "ion_images.npz"
    if not p.exists():
        return {"peaks": []}
    z = np.load(p, allow_pickle=False)
    peaks = [{"i": i, "peak_id": str(z["peaks"][i]), "label": str(z["labels"][i]), "mz": _r(z["mz"][i], 7),
              "log2fc": _r(z["log2fc"][i]) if "log2fc" in z else None, "q": _r(z["q"][i]) if "q" in z else None,
              "max": _r(z["scale_max"][i])} for i in range(len(z["peaks"]))]
    return {"peaks": peaks, "sections": [str(s) for s in z["sections"]], "groups": [str(g) for g in z["groups"]],
            "pixel_size_um": _r(z["pixel_size_um"]) if "pixel_size_um" in z else None}


def ion_image(job_id: str, mode: str, i: int) -> dict:
    rd = _rd(job_id)
    z = np.load(rd / "MS09_figures" / mode / "ion_images.npz", allow_pickle=False)
    if not 0 <= i < len(z["peaks"]):
        raise KeyError(i)
    v = np.minimum(z["values"][i], 254).astype(np.uint8)          # 255 = no pixel
    secs = _section_images(z["x"], z["y"], z["section"], v, z["sections"])
    grp = dict(zip([str(s) for s in z["sections"]], [str(g) for g in z["groups"]]))
    for s in secs:
        s["group"] = grp.get(s["name"])
    return {"peak": str(z["peaks"][i]), "label": str(z["labels"][i]), "max": _r(z["scale_max"][i]), "sections": secs,
            "pixel_size_um": _r(z["pixel_size_um"]) if "pixel_size_um" in z else None}


def region_map(job_id: str, mode: str, kind: str) -> dict:
    """kind: territory | atlas. Categories per pixel (255 = none)."""
    rd = _rd(job_id)
    px = pd.read_csv(rd / "MS06_spatial" / mode / "pixels.csv.gz", index_col=0, usecols=lambda c: c in ("pixel", "sample_id", "group", "x", "y", "territory"))
    reg = pd.read_csv(rd / "MS07_regions" / mode / "regions.csv.gz", index_col=0, keep_default_na=False)
    col = "territory" if kind == "territory" else "atlas"
    if col not in reg:
        return {"categories": [], "sections": []}
    lab = reg[col].reindex(px.index).fillna("").astype(str)
    if kind == "territory":                         # show territories on every pixel, not only the eroded core
        lab = px["territory"].astype(str) if "territory" in px else lab
    order = [r["name"] for r in _json(rd / "MS07_regions" / mode / "regions.json").get("regions", [])]
    cats = sorted({c for c in lab if c}, key=lambda c: (order.index(c) if c in order else 999, len(c), c))
    code = {c: i for i, c in enumerate(cats)}
    v = np.array([code.get(c, 254) for c in lab], np.uint8)
    design = _json(rd / "MS01_validate_inputs" / "design.json")
    rank = {design.get("control"): 0, design.get("case"): 1}
    first = px.drop_duplicates("sample_id").set_index("sample_id")["group"]
    order = sorted(first.index, key=lambda s: (rank.get(first[s], 9), s))
    sec = pd.Categorical(px["sample_id"], categories=order).codes
    secs = _section_images(px["x"].to_numpy(), px["y"].to_numpy(), sec, v, order)
    for s in secs:
        s["group"] = first.get(s["name"])
    return {"categories": [c.replace("_", " ") for c in cats], "sections": secs}


def safe_file(job_id: str, rel: str) -> Path:
    rd = _rd(job_id)
    p = (rd / rel).resolve()
    if rd.resolve() not in p.parents or not p.is_file() or p.suffix.lower() not in {".png", ".pdf", ".csv", ".xlsx", ".md", ".json", ".gz"}:
        raise KeyError(rel)
    return p


def bundle(job_id: str) -> Path:
    """Figures, tables, methods and settings (not the big pixel matrices)."""
    d = _job_dir(job_id)
    rd = _rd(job_id)
    out = d / "results.zip"
    import zipfile
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in rd.rglob("*"):
            if p.is_file() and p.suffix.lower() in {".png", ".pdf", ".csv", ".xlsx", ".md", ".json", ".yaml"} and p.stat().st_size < 50e6:
                z.write(p, Path("spatial_lipidomics") / p.relative_to(rd))
    return out


# ---- Results chat ------------------------------------------------------------------------------------------
# Typical share of the run time per step (measured on Orbitrap-size raw files of mouse brain, atlas on); used to
# estimate the time left from the steps already done.
STEP_SHARE = {"MS01_validate_inputs": 0.01, "MS02_tissue_qc": 0.31, "MS03_peaks": 0.17, "MS04_annotate": 0.01,
              "MS05_normalize": 0.04, "MS06_spatial": 0.09, "MS07_regions": 0.27, "MS08_differential": 0.08,
              "MS09_figures": 0.02, "MS10_report": 0.002}


def _input_gb(d: Path) -> float:
    try:
        df = pd.read_csv(d / "sample_sheet.csv", dtype=str, keep_default_na=False)
    except Exception:  # noqa: BLE001
        return 0.0
    paths = {v for c in df.columns if c.startswith("imzml_") for v in df[c] if v}
    gb = 0.0
    for v in paths:
        p = Path(v)
        for q in (p, p.with_suffix(".ibd"), p.with_suffix(".IBD")):
            if q.exists():
                gb += q.stat().st_size / 1e9
    return gb


def _minutes(sec: float) -> str:
    m = sec / 60
    return "under a minute" if m < 1 else f"about {round(m)} minute{'s' if round(m) != 1 else ''}" if m < 90 else \
        f"about {m / 60:.1f} hours"


def run_info(job_id: str) -> dict:
    """Where the analysis is: status, steps done (with their times), the current step and an estimate of the time left."""
    d = _job_dir(job_id)
    job = msi_jobs.load(job_id)
    steps = progress(d, job)
    info = {"status": job["status"], "started": job.get("started"), "finished": job.get("finished"),
            "steps": [{"step": s["text"], "status": s["status"], **({"took": _minutes(s["seconds"])} if s.get("seconds") else {})}
                      for s in steps]}
    if job.get("error"):
        info["error"] = job["error"]
    try:
        t0 = datetime.fromisoformat(job["started"]) if job.get("started") else None
    except ValueError:
        t0 = None
    now = datetime.now(t0.tzinfo) if t0 and t0.tzinfo else datetime.now()
    elapsed = (now - t0).total_seconds() if t0 else 0.0
    if job["status"] in ("queued", "running"):
        cur = next((s for s in steps if s["status"] == "running"), None)
        info["now"] = cur["text"] if cur else ("waiting for another analysis to finish" if job["status"] == "queued" else "starting")
        info["elapsed"] = _minutes(elapsed)
        done_sec = sum(float(s["seconds"] or 0) for s in steps if s["status"] == "done")
        done_share = sum(STEP_SHARE.get(s["name"], 0) for s in steps if s["status"] == "done")
        gb = _input_gb(d)
        brain = (job.get("species") == "mouse" and "brain" in (job.get("tissue") or ""))
        guess = 30 * gb + (75 * len(job.get("rows") or []) if brain else 0) + 60    # seconds: ~30 s per GB read, ~1 min per atlas fit
        total = done_sec / done_share if done_share >= 0.3 and done_sec > 0 else max(guess, elapsed * 1.1)
        left = max(total - elapsed, 30)
        info["estimated_time_left"] = f"{_minutes(left)} (rough estimate from the input size, {gb:.0f} GB, and the steps done so far)"
        info["what_you_get"] = ("When it finishes: the lipids that differ between the groups in the whole section and in each "
                                "region (atlas regions for mouse brain), lipid classes, ion images of every section, "
                                "publication-ready figures with legends, Excel tables and a methods paragraph.")
    elif t0 and job.get("finished"):
        try:
            info["took"] = _minutes((datetime.fromisoformat(job["finished"]) - t0).total_seconds())
        except ValueError:
            pass
    return info


CHAT_PROMPT = """You answer questions about one spatial lipidomics (MALDI-MSI) analysis made with the lab's code
bank, for a biologist without a computational background. 'run' says where the analysis is (status, the step it is
on, the steps done and how long they took, the estimated time left, what it will produce): use it for questions about
progress, time and what is coming. If the analysis is still running, the results are not there yet: say so, and
answer from 'run'. Otherwise answer only from the results given; give numbers exactly as
written there with the lipid and region they belong to. Sections (or animals), never pixels, are the replicates. A
lipid counts as changed only if q < 0.05 in that region. If a result has normalisation_check = "differs", say that it
may be a side effect of normalisation (another abundant lipid changed) and should be checked. Names marked * are
ambiguous (several lipids fit the mass). If the results do not answer the question, say so and say which tab shows
it (Overview, Results, Ion images, Regions, Lipid classes, Figures & downloads). Keep answers short (1-5 sentences)
and plain. Do not present background knowledge as a result; if you add some, say it is background."""

CHAT_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"},
                                                "files": {"type": "array", "items": {"type": "string"}, "maxItems": 6}},
               "required": ["answer", "files"]}


def chat_context(job_id: str, question: str = "") -> dict:
    job = msi_jobs.load(job_id)
    if job["status"] != "success":
        return {"title": job.get("title"), "description": job.get("description"), "control": job.get("control"),
                "case": job.get("case"), "species": job.get("species"), "tissue": job.get("tissue"),
                "sections": len(job.get("rows") or []), "run": run_info(job_id)}
    rd = _rd(job_id)
    design = _json(rd / "MS01_validate_inputs" / "design.json")
    ctx = {"title": job.get("title"), "description": job.get("description"), "control": job.get("control"), "case": job.get("case"),
           "species": design.get("species"), "tissue": design.get("tissue_type"), "paired": design.get("paired"),
           "sections_per_group": design.get("n_per_group"), "headline": headline(rd, job),
           "warnings": (_json(rd / "MS01_validate_inputs" / "validation.json").get("warnings") or [])[:6],
           "run": run_info(job_id)}
    reg = _json(rd / "MS07_regions" / "summary.json")
    ctx["regions_method"] = reg.get("method")
    modes = {}
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9/:;\-]{1,15}", question)]
    for m in job.get("modes") or []:
        P = _csv(rd / "MS08_differential" / m / "results_peaks.csv")
        if P is None:
            continue
        P = P[_truthy(P["in_family"])]
        rec = {}
        for rg, g in P.groupby("region", sort=False):
            g = g.assign(_s=g["q"].fillna(2)).sort_values(["_s", "p"])
            sig = g[_truthy(g["significant"])]
            rec[rg] = {"significant": int(len(sig)), "tested": int(len(g)),
                       "top": [{"lipid": r["label"], "log2fc": _r(r["log2fc"], 3), "q": _r(r["q"], 2),
                                "normalisation_check": r.get("normalisation_check") or ""} for _, r in g.head(8 if rg == "whole" else 4).iterrows()]}
        asked = P[P["label"].astype(str).str.lower().apply(lambda s: any(w in s for w in words if len(w) > 2))] if words else P.iloc[0:0]
        if len(asked):
            rec["asked_about"] = [{"lipid": r["label"], "region": r["region"], "log2fc": _r(r["log2fc"], 3), "q": _r(r["q"], 2),
                                   "normalisation_check": r.get("normalisation_check") or ""} for _, r in asked.head(30).iterrows()]
        C = _csv(rd / "MS08_differential" / m / "results_classes.csv")
        if C is not None and len(C):
            rec["classes_whole"] = [{"class": r["feature"].split(":", 1)[-1], "log2fc": _r(r["log2fc"], 3), "q": _r(r["q"], 2)}
                                    for _, r in C[C["region"] == "whole"].iterrows()]
        T = _csv(rd / "MS06_spatial" / m / "territories.csv")
        if T is not None:
            rec["territories"] = [{"territory": r["territory"], "pixels": int(r["n_pixels"]), "top_lipids": r.get("top_peaks"),
                                   "balanced_between_groups": r.get("balanced")} for _, r in T.iterrows()]
        R = _csv(rd / "MS07_regions" / m / "registration.csv")
        if R is not None:
            rec["atlas_registration"] = [{"section": r["sample_id"], "ok": r["ok"], "dice": _r(r["dice"], 2),
                                          "where": r.get("position") if "position" in R else f"coronal, bregma {_r(r['ap_bregma_mm'], 3)} mm"}
                                         for _, r in R.iterrows()]
        modes[m] = rec
    ctx["modes"] = modes
    s = json.dumps(ctx, default=str)
    while len(s) > 16000 and any(len((v.get("whole") or {}).get("top", [])) > 3 for v in modes.values()):
        for v in modes.values():
            for rg in list(v):
                if isinstance(v[rg], dict) and v[rg].get("top"):
                    v[rg]["top"] = v[rg]["top"][:max(3, len(v[rg]["top"]) - 2)]
        s = json.dumps(ctx, default=str)
    return ctx


def _chat_path(job_id: str) -> Path:
    return _job_dir(job_id) / "chat.json"


def transcript(job_id: str) -> list:
    p = _chat_path(job_id)
    return json.loads(p.read_text()) if p.exists() else []


def chat(job_id: str, question: str, llm) -> dict:
    t = transcript(job_id)
    t.append({"role": "user", "text": question, "at": _now()})
    try:
        ctx = chat_context(job_id, question)
        hist = [{"from": m["role"], "text": m["text"][:400]} for m in t[-5:-1] if m["role"] in ("user", "assistant")]
        a = llm.chat_json(CHAT_PROMPT, json.dumps({"results": ctx, "earlier": hist, "question": question}, default=str),
                          CHAT_SCHEMA, max_tokens=700)
        from .singlecell import dedupe_answer
        t.append({"role": "assistant", "text": dedupe_answer(str(a.get("answer") or "").strip()) or "Sorry, I have no answer.",
                  "files": [str(f) for f in a.get("files") or []][:6], "model": getattr(llm, "name", None), "at": _now()})
    except KeyError:
        t.append({"role": "assistant", "text": "The analysis has not started yet; ask again in a minute.", "at": _now()})
    except Exception as e:  # noqa: BLE001
        t.append({"role": "assistant", "text": f"The assistant is not available right now ({e}). The results are in the tabs.", "at": _now()})
    _chat_path(job_id).write_text(json.dumps(t, indent=1))
    return {"transcript": t}


def reset_chat(job_id: str) -> dict:
    _chat_path(job_id).unlink(missing_ok=True)
    return {"transcript": []}


def start_ai(job_id: str, only: str | None = None) -> None:
    """Run the job's approved extra analyses (or one of them again) in the background."""
    from . import ai_analyses
    d = root() / "jobs" / job_id
    job = msi_jobs.load(job_id)
    rd = run_dir(d)
    if not rd:
        raise MsiError("The run has no results yet.")
    todo = [x for x in job.get("extra_analyses") or [] if not only or x.get("id") == only]
    if not todo:
        raise KeyError(only or "extra analyses")
    ai_analyses.runner.start("msi", d, rd, todo, job.get("ai_model") or "local", msi_jobs.ai_context(job))


def ai_results(job_id: str) -> dict:
    from . import ai_analyses
    job = msi_jobs.load(job_id)
    res = {r["id"]: r for r in ai_analyses.runner.results(root() / "jobs" / job_id)}
    out = [res.get(x["id"], {**{k: x.get(k) for k in ("id", "title", "why", "plan")}, "status": "not started"})
           for x in job.get("extra_analyses") or []]
    return {"analyses": out, "model_choice": job.get("ai_model") or "local"}

