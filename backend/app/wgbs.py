"""Whole-genome bisulfite sequencing (WGBS) on PoleStarAI: the site's side of the WGBS code bank
(github.com/N3haRao/wgbs-codebank).

From reads (FASTQ) or existing methylation calls (Bismark cytosine reports / .cov, allc files) to methylation levels in
every context (mCG, mCA, mCT, mCC), line plots across genes, sample PCA and differentially methylated regions between
two groups. The code bank lives in its own folder ($WGBS_CODEBANK, default $COPILOT_HOME/wgbs-codebank) with its own
tools ($WGBS_RSCRIPT, default $COPILOT_HOME/envs/wgbs/bin/Rscript; Bismark, bowtie2, samtools and Trim Galore next to
it, from its install/install_wgbs.sh). Genomes: a FASTA (and GTF) in the data folder, or one of the shared genomes in
$COPILOT_HOME/references/wgbs/<name>/ (a .fa and a .gtf each; the Bismark index of each is built once and cached).
"""
from __future__ import annotations

import csv
import gzip
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .config import settings

FINAL = {"success", "success_with_errors", "failed", "cancelled", "interrupted"}
STEP_START = re.compile(r"Step (\d+)/(\d+): (\S+) \.\.\.")
STEP_DONE = re.compile(r"\bdone in ([0-9.]+) s")
STEP_TEXT = {
    "W01_validate_inputs": "Checking the samples, files and tools",
    "W02_trim_qc": "Trimming adapters and low-quality ends",
    "W03_align": "Aligning the reads to the genome (Bismark)",
    "W04_call_methylation": "Reading methylation at every cytosine",
    "W05_levels_qc": "Methylation levels (mCG, mCA, …) and quality",
    "W06_regions_profiles": "Line plots across genes",
    "W07_samples": "How the samples relate (PCA)",
    "W08_differential": "Differentially methylated regions (DSS)",
    "W09_report": "Writing the report and methods",
}
READ_STEPS = ("W02_trim_qc", "W03_align", "W04_call_methylation")
FQ = re.compile(r"\.(fq|fastq)(\.gz)?$", re.I)
FASTA = re.compile(r"\.(fa|fasta|fna)(\.gz)?$", re.I)
CALL_SUFFIX = re.compile(r"(\.CX_report|\.CpG_report|\.cytosine_report|\.bismark\.cov|\.cov|\.allc|\.txt|\.tsv)+(\.gz)?$", re.I)
CONTEXTS = ("mCG", "mCA", "mCT", "mCC", "mCHG", "mCHH")


class WgbsError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def root() -> Path:
    return settings.data_dir / "wgbs"


def home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or settings.data_dir.parent)


def codebank_dir() -> Path:
    """$WGBS_CODEBANK; else the approved release ($COPILOT_HOME/wgbs-codebank-live, ops/release approve --bank wgbs);
    else the code bank's clone ($COPILOT_HOME/wgbs-codebank), before any release is approved."""
    if os.environ.get("WGBS_CODEBANK"):
        return Path(os.environ["WGBS_CODEBANK"])
    live = home() / "wgbs-codebank-live"
    return live.resolve() if (live / "scripts" / "run_wgbs.R").exists() else home() / "wgbs-codebank"


# ---- The code bank and its tools ---------------------------------------------------------------------------
_r_ok: dict[str, bool] = {}


def rscript() -> str | None:
    """$WGBS_RSCRIPT, or $COPILOT_HOME/envs/wgbs/bin/Rscript, with DSS and bsseq."""
    for c in (os.environ.get("WGBS_RSCRIPT"), str(home() / "envs" / "wgbs" / "bin" / "Rscript")):
        if c and Path(c).is_file():
            if c not in _r_ok:
                try:
                    p = subprocess.run([c, "-e", "cat(all(sapply(c('DSS','bsseq','data.table'), requireNamespace, quietly = TRUE)))"],
                                       capture_output=True, text=True, timeout=180)
                    _r_ok[c] = p.stdout.strip().endswith("TRUE")
                except (OSError, subprocess.SubprocessError):
                    _r_ok[c] = False
            if _r_ok[c]:
                return c
    return None


def tools_path() -> str:
    """PATH for the code bank: its environment's bin first (Bismark, bowtie2, samtools, Trim Galore)."""
    r = rscript()
    return os.pathsep.join(([str(Path(r).parent)] if r else []) + [os.environ.get("PATH", "")])


def has_aligner() -> bool:
    return shutil.which("bismark", path=tools_path()) is not None


def version() -> str | None:
    p = codebank_dir() / "R" / "utils.R"
    m = re.search(r'CODE_BANK_VERSION\s*<-\s*"([^"]+)"', p.read_text()) if p.exists() else None
    return m.group(1) if m else None


def status() -> dict:
    why = None
    if not (codebank_dir() / "scripts" / "run_wgbs.R").exists():
        why = (f"The WGBS code bank is not on this server: clone github.com/N3haRao/wgbs-codebank to {codebank_dir()} "
               "(or set WGBS_CODEBANK).")
    elif not rscript():
        why = "The WGBS tools are not installed on this server: run wgbs-codebank/install/install_wgbs.sh."
    return {"available": why is None, "why": why, "version": version(), "aligner": has_aligner() if not why else False,
            "genomes": genomes(), "example": {"ready": (example_dir() / "expected.json").exists()},
            "steps": [{"name": k, "text": v} for k, v in STEP_TEXT.items()]}


# ---- Shared genomes -------------------------------------------------------------------------------------------
def genomes_dir() -> Path:
    return Path(os.environ.get("WGBS_GENOMES") or home() / "references" / "wgbs")


def genomes() -> list[dict]:
    out = []
    d = genomes_dir()
    for g in sorted(d.iterdir()) if d.is_dir() else []:
        if not g.is_dir():
            continue
        fa = sorted(p for p in g.iterdir() if FASTA.search(p.name))
        gtf = sorted(p for p in g.iterdir() if re.search(r"\.gtf(\.gz)?$", p.name, re.I))
        if fa:
            out.append({"name": g.name, "fasta": str(fa[0]), "gtf": str(gtf[0]) if gtf else None})
    return out


def _genome(name: str | None) -> dict | None:
    return next((g for g in genomes() if g["name"] == name), None) if name else None


# ---- Inputs: a folder on the server ----------------------------------------------------------------------------
def _head(p: Path, n: int = 3) -> list[str]:
    try:
        op = gzip.open if p.suffix == ".gz" else open
        with op(p, "rt", errors="ignore") as fh:
            return [fh.readline().rstrip("\n\r") for _ in range(n)]
    except (OSError, EOFError):
        return []


def _split(line: str) -> list[str]:
    sep = "\t" if "\t" in line else ","
    return [c.strip().strip('"') for c in line.split(sep)]


def _call_format(lines: list[str]) -> str | None:
    """Bismark cytosine report (chr pos strand mc um context trinuc), Bismark .cov (chr start end pct mc um) or allc
    (chr pos strand context mc cov [methylated])."""
    rows = [l.split("\t") for l in lines if l and not l.startswith("#")]
    rows = [r for r in rows if len(r) >= 6 and r[1].isdigit()]
    if not rows:
        return None
    r = rows[0]
    if len(r) >= 7 and r[2] in "+-" and r[3].isdigit() and r[4].isdigit() and r[5] in ("CG", "CHG", "CHH"):
        return "bismark_cx"
    if r[2] in "+-" and r[4].isdigit() and r[5].isdigit() and re.fullmatch(r"C[A-Z]{1,2}|CG|CHG|CHH", r[3] or ""):
        return "allc"
    if len(r) == 6 and r[2].isdigit() and re.fullmatch(r"[0-9.]+", r[3]) and r[4].isdigit() and r[5].isdigit():
        return "bismark_cov"
    return None


def _classify(p: Path) -> dict | None:
    name = p.name
    if FQ.search(name):
        return {"kind": "fastq"}
    if FASTA.search(name):
        return {"kind": "genome_fasta"}
    if re.search(r"\.gtf(\.gz)?$", name, re.I):
        return {"kind": "gtf_file"}
    if not re.search(r"\.(txt|tsv|csv|cov|allc)(\.gz)?$", name, re.I):
        return None
    lines = _head(p)
    if not lines or not lines[0]:
        return None
    fmt = _call_format(lines)
    if fmt:
        return {"kind": "calls", "format": fmt}
    low = [c.lower() for c in _split(lines[0])]
    if any(c in low for c in ("sample_id", "sample")) and any(c in low for c in ("group", "condition", "genotype", "cell_type")):
        return {"kind": "sample_sheet", "columns": _split(lines[0])}
    return None


def _fastq_key(name: str) -> tuple[str, int]:
    """Sample name and read (1 or 2) of a FASTQ file name: x_R1_001.fastq.gz -> (x, 1)."""
    stem = FQ.sub("", name)
    stem = re.sub(r"_00\d$", "", stem)
    m = re.search(r"[._-](R?)([12])$", stem, re.I)
    if m:
        return stem[: m.start()], int(m.group(2))
    return stem, 1


def _short_ids(names: list[str]) -> list[str]:
    """Shorter sample IDs from call-file names: drop the parts every file shares (and GEO sample numbers if the rest
    still tells the files apart)."""
    toks = [[t for t in re.split(r"[._]+", CALL_SUFFIX.sub("", n)) if t] for n in names]
    if len(names) < 2:
        return ["_".join(t) or n for t, n in zip(toks, names)]
    common = set.intersection(*[set(t) for t in toks])
    out = [[x for x in t if x not in common] for t in toks]
    no_gsm = [[x for x in t if not re.fullmatch(r"GSM\d+", x)] for t in out]
    if all(no_gsm) and len({"_".join(t) for t in no_gsm}) == len(names):
        out = no_gsm
    ids = ["_".join(t) for t in out]
    if any(not i for i in ids) or len(set(ids)) < len(ids):
        ids = ["_".join(t) for t in toks]
    return [re.sub(r"[^A-Za-z0-9_.\-]+", "_", i)[:60] for i in ids]


def inspect_folder(path: Path) -> dict:
    """The files in a folder (up to three levels down): FASTQ pairs or methylation-call files (one per sample), genome
    FASTA, GTF and a sample sheet; one row per sample."""
    if not path.is_dir():
        raise WgbsError("Choose a folder that holds the FASTQ files or the methylation call files.")
    files = []
    for p in sorted(path.rglob("*")):
        rel = p.relative_to(path)
        if not p.is_file() or len(rel.parts) > 4 or any(x.startswith(".") for x in rel.parts):
            continue
        if "runs" in rel.parts[:-1]:
            continue
        c = _classify(p)
        if c:
            files.append({"rel": str(rel), "name": p.name, "size_mb": round(p.stat().st_size / 1e6, 2), **c})
    fq = [f for f in files if f["kind"] == "fastq"]
    calls = [f for f in files if f["kind"] == "calls"]
    if not fq and not calls:
        raise WgbsError("No FASTQ files or methylation call files (Bismark cytosine reports or .cov, allc) in this folder.")
    pick = {}
    for kind in ("genome_fasta", "gtf_file", "sample_sheet"):
        c = [f for f in files if f["kind"] == kind]
        if c:
            pick[kind] = max(c, key=lambda f: f["size_mb"])["rel"]
    rows: list[dict] = []
    if fq:
        by: dict[str, dict] = {}
        for f in fq:
            s, r = _fastq_key(f["name"])
            by.setdefault(s, {"sample_id": s, "group": "", "fastq_1": "", "fastq_2": "", "calls": ""})[f"fastq_{r}"] = f["rel"]
        rows = list(by.values())
    else:
        ids = _short_ids([f["name"] for f in calls])
        rows = [{"sample_id": i, "group": "", "fastq_1": "", "fastq_2": "", "calls": f["rel"], "format": f["format"]} for i, f in zip(ids, calls)]
    if "sample_sheet" in pick:
        df = pd.read_csv(path / pick["sample_sheet"], sep=None, engine="python", dtype=str, keep_default_na=False)
        df.columns = [c.lower() for c in df.columns]
        sid = next(c for c in ("sample_id", "sample") if c in df.columns)
        gcol = next(c for c in ("group", "condition", "genotype", "cell_type") if c in df.columns)
        sheet = {str(r[sid]).strip(): r for r in df.to_dict("records")}
        for row in rows:
            r = sheet.get(row["sample_id"])
            if r is None:   # the sheet names the files, not the folder's sample names
                r = next((x for x in sheet.values() if any(Path(str(x.get(k, ""))).name in (Path(row[k]).name,) for k in ("fastq_1", "calls") if row.get(k) and x.get(k))), None)
                if r is not None:
                    row["sample_id"] = str(r[sid]).strip()
            if r is not None:
                row["group"] = str(r.get(gcol, "")).strip()
    return {"files": files, "pick": pick, "rows": rows, "input_kind": "fastq" if fq else "calls"}


# ---- The example ---------------------------------------------------------------------------------------------------
def example_dir() -> Path:
    return root() / "example"


def prepare_example() -> Path:
    """The example: real mouse brain WGBS (Lister et al. 2013, GEO GSE47966), made once by the code bank's
    scripts/make_example_data.R (downloads ~520 MB from GEO and UCSC on first use; or make it by hand into this folder)."""
    d = example_dir()
    if (d / "wgbs.yaml").exists() and (d / "expected.json").exists():   # an older, simulated example is replaced
        return d
    r = rscript()
    if not r:
        raise WgbsError(status()["why"] or "The WGBS tools are not installed.")
    script = codebank_dir() / "scripts" / "make_example_data.R"
    if not script.exists():
        raise WgbsError("This version of the WGBS code bank has no example data script (it needs version 0.1.3 or later).")
    tmp = root() / "example.partial"          # kept between attempts: a second click resumes the downloads
    tmp.mkdir(parents=True, exist_ok=True)
    src = os.environ.get("WGBS_EXAMPLE_FROM")   # a folder that already has the files (no download; e.g. a server without internet)
    p = subprocess.run([r, str(script), "--out", str(tmp)] + (["--from", src] if src else []), capture_output=True, text=True,
                       timeout=7200, cwd=codebank_dir(),
                       env=dict(os.environ, PATH=tools_path()))
    if p.returncode != 0 or not (tmp / "wgbs.yaml").exists():
        raise WgbsError("Could not download the example data (GEO / UCSC): " + (p.stderr or p.stdout)[-400:]
                        + " Try again (finished downloads are kept), or make it by hand: Rscript scripts/make_example_data.R --out "
                        + str(d))
    shutil.rmtree(d, ignore_errors=True)
    tmp.rename(d)
    return d


def example_spec() -> dict:
    d = prepare_example()
    info = inspect_folder(d)
    import yaml
    cfg = yaml.safe_load((d / "wgbs.yaml").read_text()) or {}
    chrom = cfg.get("chromosomes") or []
    return {"folder": str(d), "folder_label": "Example: mouse frontal cortex, neurons vs glia (Lister et al. 2013)", **info,
            "control": cfg.get("control", "glia"), "case": cfg.get("case", "neuron"),
            "title": "Example: neurons vs glia, mouse frontal cortex",
            "options": {"chromosomes": chrom} if chrom else {},
            "description": ("Real whole-genome bisulfite sequencing of mouse frontal cortex (Lister et al. 2013, Science; GEO GSE47966): "
                            "NeuN+ neurons and NeuN- glia sorted at three ages (6 weeks, 7 weeks, 12 months), methylation calls of "
                            f"chromosome {', '.join(c.replace('chr', '') for c in chrom) or 'all'} with the mm9 genome and RefSeq genes. "
                            "Expected: neurons have about 3 times the mCA of glia (about 5% vs 1.6%), building up over gene bodies.")}


# ---- Setup assistant -------------------------------------------------------------------------------------------------
SETUP_PROMPT = """You set up a whole-genome bisulfite sequencing (WGBS) analysis on PoleStarAI for a biologist without a
computational background. The analysis is the lab's tested code bank: from reads (or existing methylation calls) to
methylation levels in every context (mCG, mCA, ...), line plots across genes, a PCA of the samples and the regions whose
methylation differs between two groups. You only fill in the groups and a few choices. Speak plainly and briefly
(2-4 sentences): say what you filled in and ask about anything you could not tell.

You get the samples found (IDs and file names), the current setup, the genomes on the server and the conversation. Fill in:
- groups: {sample_id, group} for samples the user's words place in a group (e.g. "pos = neurons, neg = glia", "the KO
  mice are 3, 5 and 7"). Group names short, no spaces (use _). Use only the sample IDs listed; match by the words in
  their IDs or file names when the user describes them that way.
- control and case: the reference group (wild type, control, untreated, glia...) and the compared group; only groups
  that exist.
- genome: the name of one of the genomes listed, if the user says which genome or organism (e.g. mouse -> an mm10 or
  mm39 entry). Never invent one; empty if none fits.
- options: chromosomes (only when the user asks to limit the analysis, e.g. ["chr19"]); non_directional (true only if
  the user says the library is non-directional, PBAT or single-cell); deduplicate (false only for RRBS or amplicon data).
- title: a short name, if the user gives one or it is obvious.
If the groups are not clear, ask how the samples divide into groups."""

SETUP_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "groups": {"type": "array", "maxItems": 200, "items": {"type": "object", "properties": {
            "sample_id": {"type": "string"}, "group": {"type": "string"}}, "required": ["sample_id", "group"]}},
        "control": {"type": "string"}, "case": {"type": "string"}, "genome": {"type": "string"},
        "options": {"type": "object", "properties": {
            "chromosomes": {"type": "array", "items": {"type": "string"}, "maxItems": 30},
            "non_directional": {"type": "boolean"}, "deduplicate": {"type": "boolean"}}},
        "title": {"type": "string"},
    },
    "required": ["answer", "groups"],
}
GROUP_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,39}$")
CHROM_OK = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")


def _clean_group(x) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(x or "").strip()).strip("_")[:40]


def assist(spec: dict, messages: list[dict], llm) -> dict:
    rows = spec.get("rows") or []
    ids = {r["sample_id"] for r in rows}
    cur_opts = dict(spec.get("options") or {})
    current = {"rows": rows, "control": spec.get("control") or "", "case": spec.get("case") or "", "genome": spec.get("genome") or "",
               "options": cur_opts, "title": spec.get("title") or ""}
    user = json.dumps({"samples": [{"sample_id": r["sample_id"], "group": r.get("group", ""),
                                    "file": Path(r.get("calls") or r.get("fastq_1") or "").name} for r in rows][:300],
                       "input": spec.get("input_kind"), "genomes_on_server": [g["name"] for g in genomes()],
                       "genome_in_folder": bool((spec.get("pick") or {}).get("genome_fasta")),
                       "current_setup": {k: current[k] for k in ("control", "case", "genome", "options", "title")},
                       "conversation": [{"from": m.get("role"), "text": str(m.get("text", ""))[:1500]} for m in messages[-10:]]})
    try:
        a = llm.chat_json(SETUP_PROMPT, user, SETUP_SCHEMA, max_tokens=1800)
    except Exception as e:  # noqa: BLE001
        return {"answer": f"The setup assistant is not available right now ({e}). You can set the groups in the table yourself.",
                "setup": current, "changes": []}
    new_rows = [dict(r) for r in rows]
    by_id = {r["sample_id"]: r for r in new_rows}
    changed = []
    for x in a.get("groups") or []:
        sid, g = str(x.get("sample_id") or "").strip(), _clean_group(x.get("group"))
        if sid in ids and GROUP_OK.match(g) and by_id[sid].get("group") != g:
            by_id[sid]["group"] = g
            if "groups" not in changed:
                changed.append("groups")
    present = {r.get("group") for r in new_rows if r.get("group")}
    new = dict(current, rows=new_rows)
    for k in ("control", "case"):
        v = _clean_group(a.get(k))
        if v and v in present and v != current[k]:
            new[k] = v
            changed.append(k)
    if len(present) == 2 and (not new["control"] or not new["case"] or new["control"] == new["case"]):
        if new["control"] in present:
            new["case"] = next(g for g in present if g != new["control"])
        elif new["case"] in present:
            new["control"] = next(g for g in present if g != new["case"])
    g = str(a.get("genome") or "").strip()
    if g and _genome(g) and g != current["genome"]:
        new["genome"] = g
        changed.append("genome")
    o = a.get("options") or {}
    opts = dict(cur_opts)
    if isinstance(o.get("chromosomes"), list):
        ch = [str(c).strip() for c in o["chromosomes"] if CHROM_OK.match(str(c).strip())]
        if ch != (cur_opts.get("chromosomes") or []):
            opts["chromosomes"] = ch
    for k in ("non_directional", "deduplicate"):
        if isinstance(o.get(k), bool) and o[k] != cur_opts.get(k, k == "deduplicate"):
            opts[k] = o[k]
    if opts != cur_opts:
        new["options"] = opts
        changed.append("options")
    t = str(a.get("title") or "").strip()[:80]
    if t and t != current["title"]:
        new["title"] = t
        changed.append("title")
    return {"answer": str(a.get("answer") or "").strip() or "I filled in what I could; please check the table.",
            "setup": new, "changes": changed}


# ---- Checks -------------------------------------------------------------------------------------------------------
def _within(folder: Path, rel: str) -> Path | None:
    """A file named relative to the chosen folder, which must stay inside it ('..' is refused). The file itself may be a
    link to data elsewhere on the server (e.g. a genome or GEO downloads linked into the folder): it is used as named."""
    if not rel:
        return None
    base = Path(os.path.abspath(folder))
    p = Path(os.path.abspath(base / rel))
    return p if base in p.parents and p.is_file() else None


def _genome_files(spec: dict, folder: Path) -> tuple[Path | None, Path | None, str]:
    """(FASTA, GTF, where from): a shared genome chosen by name wins over files in the folder."""
    g = _genome(spec.get("genome"))
    pick = spec.get("pick") or {}
    fa_f, gtf_f = _within(folder, pick.get("genome_fasta", "")), _within(folder, pick.get("gtf_file", ""))
    if g:
        return Path(g["fasta"]), (Path(g["gtf"]) if g.get("gtf") else gtf_f), f"shared genome {g['name']}"
    return fa_f, gtf_f, "the folder"


def check(spec: dict) -> dict:
    lines: list[dict] = []

    def add(st: str, text: str):
        lines.append({"status": st, "text": text})
    folder = Path(spec.get("folder") or "/nonexistent")
    rows = spec.get("rows") or []
    if not folder.is_dir():
        add("fail", "Choose the folder with your files first (or try the example).")
        return {"ok": False, "lines": lines}
    if not rows:
        add("fail", "No samples found.")
        return {"ok": False, "lines": lines}
    kinds = {"fastq" if r.get("fastq_1") else "calls" if r.get("calls") else "none" for r in rows}
    if "none" in kinds:
        add("fail", "Some samples have neither FASTQ files nor a call file: " + ", ".join(r["sample_id"] for r in rows if not (r.get("fastq_1") or r.get("calls")))[:200] + ".")
    if {"fastq", "calls"} <= kinds:
        add("fail", "Some samples are FASTQ files and some are methylation calls: use one kind for all samples.")
    fastq = "fastq" in kinds
    for r in rows:
        for k in ("fastq_1", "fastq_2", "calls"):
            if r.get(k) and not _within(folder, r[k]):
                add("fail", f"{k.replace('_', ' ')} of {r['sample_id']} not found in the folder: {r[k]}.")
    ids = [r["sample_id"] for r in rows]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        add("fail", f"Each sample needs its own ID; repeated: {', '.join(dup[:5])}.")
    bad = [i for i in ids if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,60}", i or "")]
    if bad:
        add("fail", f"Sample IDs may use only letters, digits, _ . and -: {', '.join(bad[:5])}.")
    if fastq:
        paired = sum(bool(r.get("fastq_2")) for r in rows)
        add("pass", f"{len(rows)} samples from reads ({'paired-end' if paired == len(rows) else 'single-end' if not paired else 'mixed'}): trimmed, aligned with Bismark and called.")
        if paired and paired != len(rows):
            add("fail", "Some samples have read 2 and some do not: all must be paired-end or all single-end.")
        if not has_aligner():
            add("fail", "Bismark is not installed on this server, so reads cannot be aligned. Run wgbs-codebank/install/install_wgbs.sh, or start from methylation calls.")
    else:
        fmts = sorted({r.get("format") or "auto" for r in rows})
        add("pass", f"{len(rows)} samples from methylation calls ({', '.join(fmts)}).")
    fa, gtf, src = _genome_files(spec, folder)
    if fa:
        add("pass", f"Genome: {fa.name} ({src}).")
    elif fastq:
        add("fail", "Reads need the genome to align to: choose a genome, or put its FASTA file in the folder.")
    elif any((r.get("format") == "bismark_cov") for r in rows):
        add("warn", "No genome: .cov files hold CpG sites only, so only mCG is measured. Choose the genome to be sure of the context.")
    else:
        add("pass", "No genome needed: the call files carry the sequence context.")
    if gtf:
        add("pass", f"Gene annotation: {gtf.name}: line plots across genes, gene-body mCA and genes near each region.")
    else:
        add("warn", "No gene annotation (GTF): no line plots across genes and no gene names for the regions.")
    groups: dict[str, list[str]] = {}
    for r in rows:
        groups.setdefault((r.get("group") or "").strip(), []).append(r["sample_id"])
    if "" in groups:
        add("fail", f"Say which group each sample belongs to (in the chat, or in the table): {len(groups['']) } without a group.")
    named = {g: v for g, v in groups.items() if g}
    if named:
        add("pass", "Groups: " + "; ".join(f"{g} ({len(v)})" for g, v in named.items()) + ".")
    ctl, cs = spec.get("control") or "", spec.get("case") or ""
    if len(named) >= 2:
        if ctl not in named or cs not in named or ctl == cs:
            add("fail", "Say which group is the reference (control) and which is compared with it.")
        elif min(len(named[ctl]), len(named[cs])) < 2:
            add("warn", f"{cs} vs {ctl}: at least 2 samples per group are needed to compare them; levels and plots are made, without the comparison.")
        else:
            n = min(len(named[ctl]), len(named[cs]))
            add("pass" if n >= 3 else "warn", f"Compared: {cs} vs {ctl} (reference)." + ("" if n >= 3 else " With 2 per group the comparison has little power; 3 or more are recommended."))
    elif len(named) == 1 and "" not in groups:
        add("warn", "One group only: levels, line plots and PCA are made, without a comparison.")
    o = spec.get("options") or {}
    if o.get("chromosomes"):
        add("pass", f"Only these chromosomes: {', '.join(o['chromosomes'])}.")
    if o.get("non_directional"):
        add("pass", "Non-directional library (PBAT / single-cell protocols).")
    if o.get("deduplicate") is False:
        add("pass", "Duplicates kept (RRBS or amplicon data).")
    return {"ok": not any(l["status"] == "fail" for l in lines), "lines": lines}


# ---- Jobs ------------------------------------------------------------------------------------------------------------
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


def _clean_id(x) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(x or "").strip()).strip("_")[:60]


class WgbsManager:
    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wgbs")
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
            raise WgbsError(" ".join(l["text"] for l in chk["lines"] if l["status"] == "fail"))
        folder = Path(spec["folder"]).resolve()
        job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        d = root() / "jobs" / job_id
        d.mkdir(parents=True)
        rows = spec["rows"]
        fastq = any(r.get("fastq_1") for r in rows)
        with open(d / "samples.tsv", "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            cols = ["fastq_1", "fastq_2"] if fastq else ["calls"]
            if fastq and not any(r.get("fastq_2") for r in rows):
                cols = ["fastq_1"]
            w.writerow(["sample_id", "group"] + cols)
            for r in rows:
                w.writerow([r["sample_id"], _clean_group(r.get("group"))] + [str(_within(folder, r.get(k) or "") or "") for k in cols])
        fa, gtf, _ = _genome_files(spec, folder)
        g = _genome(spec.get("genome"))
        groups = {_clean_group(r.get("group")) for r in rows}
        cfg: dict = {"run_name": _clean_id(spec.get("title")) or "wgbs", "sample_sheet": str(d / "samples.tsv")}
        if fa:
            cfg["genome_fasta"] = str(fa)
        if gtf:
            cfg["gtf_file"] = str(gtf)
        if spec.get("control") in groups and spec.get("case") in groups and spec["control"] != spec["case"]:
            cfg["control"], cfg["case"] = spec["control"], spec["case"]
        o = spec.get("options") or {}
        if o.get("chromosomes"):
            cfg["chromosomes"] = [c for c in o["chromosomes"] if CHROM_OK.match(str(c))]
        for k in ("non_directional", "deduplicate"):
            if isinstance(o.get(k), bool):
                cfg[k] = o[k]
        if isinstance(o.get("min_gene_length"), int):
            cfg["min_gene_length"] = o["min_gene_length"]
        import yaml
        (d / "wgbs.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
        named: dict[str, int] = {}
        for r in rows:
            named[_clean_group(r.get("group"))] = named.get(_clean_group(r.get("group")), 0) + 1
        title = spec.get("title") or (f"{cfg['case']} vs {cfg['control']}" if "case" in cfg else f"{len(rows)} samples")
        job = {"id": job_id, "kind": "wgbs", "status": "queued", "created": _now(), "started": None, "finished": None, "error": None,
               "title": title.strip()[:80], "description": spec.get("description") or "", "folder": str(folder),
               "folder_label": spec.get("folder_label"), "input_kind": "fastq" if fastq else "calls", "n_samples": len(rows),
               "groups": named, "control": cfg.get("control"), "case": cfg.get("case"), "genome": g["name"] if g else (fa.name if fa else None),
               "transcript": spec.get("transcript") or [], "codebank": {"name": "wgbs-codebank", "version": version()}}
        self._save(job)
        self._pool.submit(self._run, job_id)
        return job

    def _run(self, job_id: str) -> None:
        d = root() / "jobs" / job_id
        if self.load(job_id)["status"] == "cancelled":
            return
        r = rscript()
        if not r:
            self._update(job_id, status="failed", finished=_now(), error=status()["why"])
            return
        self._update(job_id, status="running", started=_now())
        cmd = [r, str(codebank_dir() / "scripts" / "run_wgbs.R"), "--config", str(d / "wgbs.yaml"), "--runs_dir", str(d / "runs")]
        env = dict(os.environ, PATH=tools_path(), COPILOT_HOME=str(home()))
        try:
            with open(d / "console.log", "w") as log:
                proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=codebank_dir(), start_new_session=True, env=env)
                self._procs[job_id] = proc
                code = proc.wait()
        finally:
            self._procs.pop(job_id, None)
        if self.load(job_id)["status"] == "cancelled":
            self._update(job_id, finished=_now())
            return
        rd = run_dir(d)
        summ = _json(rd / "run_summary.json") if rd else {}
        st = summ.get("status") or ("failed" if code else "success")
        self._update(job_id, status=st if st in FINAL else "failed", finished=_now(), exit_code=code,
                     error=None if st != "failed" else _tail_error(d / "console.log"))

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


wgbs_jobs = WgbsManager()


def _tail_error(p: Path) -> str:
    if not p.exists():
        return "The analysis stopped before writing a log."
    lines = p.read_text(errors="replace").splitlines()
    bad = [l for l in lines if "FAILED" in l or "ERROR" in l or "[fail]" in l]
    return " ".join((bad[-4:] or lines[-3:]))[:700]


def _json(p: Path):
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def progress(d: Path, job: dict) -> list[dict]:
    """Steps from the code bank's console lines ('Step i/n: name ...', '  done in s s', 'FAILED'); the read steps are
    'not needed' when the inputs are methylation calls."""
    st: dict[str, dict] = {}
    cur = None
    log = d / "console.log"
    for line in (log.read_text(errors="replace").splitlines() if log.exists() else []):
        m = STEP_START.search(line)
        if m:
            cur = m.group(3)
            st[cur] = {"status": "running"}
            continue
        m = STEP_DONE.search(line)
        if m and cur:
            st[cur] = {"status": "done", "seconds": float(m.group(1))}
        elif "FAILED" in line and cur:
            st[cur] = {"status": "failed"}
    out = []
    for name, text in STEP_TEXT.items():
        if name in READ_STEPS and job.get("input_kind") == "calls":
            out.append({"name": name, "text": text, "status": "skipped", "seconds": None})
            continue
        s = st.get(name, {}).get("status", "waiting")
        if s == "running" and job["status"] in FINAL:
            s = "failed" if job["status"] == "failed" else "waiting"
        out.append({"name": name, "text": text, "status": s, "seconds": st.get(name, {}).get("seconds")})
    return out


# ---- Results ------------------------------------------------------------------------------------------------------
def _rd(job_id: str) -> Path:
    rd = run_dir(_job_dir(job_id))
    if not rd:
        raise KeyError(job_id)
    return rd


def _csv(p: Path) -> pd.DataFrame | None:
    try:
        return pd.read_csv(p, keep_default_na=False, na_values=["", "NA"], dtype={"sample_id": str}) if p.exists() and p.stat().st_size > 1 else None
    except Exception:  # noqa: BLE001
        return None


def _r(v, d=4):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None if v is None else v
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return float(f"{f:.{d}g}")


def _rec(df: pd.DataFrame) -> list[dict]:
    return [{k: (_r(v) if isinstance(v, float) else (None if v is None else v)) for k, v in r.items()} for r in df.to_dict("records")]


def _pct(x, d=1) -> str:
    return "n/a" if x is None else f"{100 * float(x):.{d}f}%"


def headline(rd: Path, job: dict) -> list[str]:
    lv = _json(rd / "W05_levels_qc" / "levels_summary.json")
    df = _json(rd / "W08_differential" / "differential_summary.json")
    gm = lv.get("group_means") or {}
    out = []
    shown = [c for c in (lv.get("shown") or []) if c in ("mCG", "mCA")] or (lv.get("shown") or [])[:2]
    if gm:
        out.append("Average methylation: " + "; ".join(f"{g}: " + ", ".join(f"{c} {_pct(v.get(c), 1 if c == 'mCG' else 2)}" for c in shown) for g, v in gm.items()) + ".")
    ctl, cs = job.get("control"), job.get("case")
    if cs and ctl and gm.get(cs, {}).get("mCA") and gm.get(ctl, {}).get("mCA"):
        r = gm[cs]["mCA"] / max(gm[ctl]["mCA"], 1e-9)
        if r > 1.5 or r < 1 / 1.5:
            out.append(f"mCA is {r:.1f} times {'higher' if r > 1 else 'lower'} in {cs} than in {ctl}.")
    if df.get("ran"):
        out.append(f"{df.get('n_dmrs', 0):,} differentially methylated regions: {df.get('n_dmrs_hyper', 0):,} more and {df.get('n_dmrs_hypo', 0):,} less methylated in {df.get('case')}.")
        if df.get("n_genes_ch_tested"):
            out.append(f"Gene-body m{df.get('gene_ch_context', 'CA')}: {df.get('n_genes_ch', 0)} of {df.get('n_genes_ch_tested')} genes differ"
                       f" ({df.get('n_genes_ch_higher', 0)} higher in {df.get('case')}).")
    elif df.get("reason"):
        out.append(f"No comparison: {df['reason']}.")
    flags = (lv.get("low_conversion") or []) + (lv.get("low_coverage") or [])
    if flags:
        out.append("Check these samples (Quality tab): " + ", ".join(dict.fromkeys(flags)) + ".")
    return out


def overview(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = wgbs_jobs.load(job_id)
    out = {"job": {k: v for k, v in job.items() if k != "transcript"}, "progress": progress(d, job), "status": status(),
           "done": job["status"] in ("success", "success_with_errors")}
    rd = run_dir(d)
    if not rd:
        return out
    out["run_summary"] = _json(rd / "run_summary.json")
    out["validation"] = _json(rd / "W01_validate_inputs" / "validation_report.json")
    if out["done"]:
        out["headline"] = headline(rd, job)
        out["summaries"] = {k: _json(rd / s / f) for k, s, f in (
            ("levels", "W05_levels_qc", "levels_summary.json"), ("profiles", "W06_regions_profiles", "profiles_summary.json"),
            ("samples", "W07_samples", "samples_summary.json"), ("differential", "W08_differential", "differential_summary.json"))}
        idx = _json(rd / "W09_report" / "figures_index.json")
        out["figures"] = idx if isinstance(idx, list) else []
        for k, f in (("report", "report.md"), ("methods", "methods.md")):
            p = rd / "W09_report" / f
            out[k] = p.read_text() if p.exists() else ""
        al = _csv(rd / "W03_align" / "alignment_summary.csv")
        out["alignment"] = _rec(al) if al is not None else []
    return out


def qc_table(job_id: str) -> dict:
    t = _csv(_rd(job_id) / "W05_levels_qc" / "samples_qc.csv")
    return {"rows": _rec(t) if t is not None else []}


def dmrs(job_id: str, limit: int = 2000) -> dict:
    t = _csv(_rd(job_id) / "W08_differential" / "dmrs.csv")
    if t is None:
        return {"rows": [], "total": 0}
    t = t.copy()
    t.insert(0, "rank", range(1, len(t) + 1))
    return {"rows": _rec(t.head(limit)), "total": int(len(t))}


def genes(job_id: str, q: str = "", limit: int = 500) -> dict:
    """Per-gene levels (gene body CG/CA, promoter CG) joined with the gene-body mCA test, significant first."""
    rd = _rd(job_id)
    g = _csv(rd / "W06_regions_profiles" / "genes_levels.csv")
    t = _csv(rd / "W08_differential" / "genes_ch_test.csv")
    if g is None and t is None:
        return {"rows": [], "total": 0, "tested": False}
    if g is not None and t is not None:
        keep = [c for c in t.columns if c in ("gene_id", "difference", "p", "fdr", "significant")]
        g = g.merge(t[keep], on="gene_id", how="left")
    elif g is None:
        g = t
    if "significant" in g.columns:
        g["significant"] = g["significant"].astype(str).eq("True")
        g = g.sort_values(["significant", "p"], ascending=[False, True], na_position="last")
    if q:
        g = g[g["gene_name"].astype(str).str.contains(re.escape(q), case=False, na=False) | g["gene_id"].astype(str).str.contains(re.escape(q), case=False, na=False)]
    return {"rows": _rec(g.head(limit)), "total": int(len(g)), "tested": t is not None}


def _xpos(b: int, fb: int, bb: int) -> float:
    """Profile bin -> x: upstream bins in [-1, 0], the scaled gene body in [0, 1], downstream in [1, 2] (bin centres)."""
    if b <= fb:
        return round(-1 + (b - 0.5) / fb, 4)
    if b <= fb + bb:
        return round((b - fb - 0.5) / bb, 4)
    return round(1 + (b - fb - bb - 0.5) / fb, 4)


def _group_order(job: dict, present) -> list[str]:
    """The same colour for a group in every chart: the reference group first, then the compared one, then the rest."""
    present = list(dict.fromkeys(str(g) for g in present))
    head = [g for g in (job.get("control"), job.get("case")) if g in present]
    return head + sorted(g for g in present if g not in head)


def chart(job_id: str, name: str, context: str = "CG") -> dict:
    """Interactive chart specs (frontend Chart.tsx)."""
    rd = _rd(job_id)
    job = wgbs_jobs.load(job_id)
    import numpy as np
    if name == "levels":
        t = _csv(rd / "W05_levels_qc" / "samples_qc.csv")
        if t is None:
            raise KeyError(name)
        shown = [c for c in (_json(rd / "W05_levels_qc" / "levels_summary.json").get("shown") or CONTEXTS) if c in t.columns and t[c].notna().any()]
        groups = _group_order(job, t["group"].astype(str))
        t = t.assign(_o=[groups.index(g) for g in t["group"].astype(str)]).sort_values(["_o", "sample_id"])
        panels = []
        for c in shown:
            panels.append({"name": c, "spec": {"type": "bar", "categories": t["sample_id"].tolist(),
                                               "series": [{"name": c, "values": [_r(100 * v) if v == v else None for v in t[c]]}],
                                               "categoryGroups": t["group"].astype(str).tolist(),
                                               "tooltips": [[f"group {g}", f"{c} {100 * v:.2f}%" if v == v else "n/a"] for g, v in zip(t["group"], t[c])],
                                               "yLabel": f"{c} (%)"}})
        return {"type": "panels", "label": "Context", "panels": panels}
    if name == "profile":
        p = _csv(rd / "W06_regions_profiles" / "profiles.csv")
        if p is None:
            return {"type": "message", "text": "No line plots: the run had no gene annotation (GTF)."}
        contexts = [c for c in ("CG", "CA", "CT", "CC", "CH") if c in set(p["group"])]
        ctx = context if context in set(p["group"]) else ("CA" if "CA" in set(p["group"]) else "CG")
        p = p[p["group"] == ctx]
        try:
            import yaml
            prm = yaml.safe_load((rd / "params.yaml").read_text()) or {}
        except Exception:  # noqa: BLE001
            prm = {}
        fb, bb = int(prm.get("flank_bins", 10)), int(prm.get("body_bins", 20))
        order = _group_order(job, p["group_s"].astype(str))
        p = p.assign(_o=[order.index(g) for g in p["group_s"].astype(str)]).sort_values(["_o", "sample_id", "bin"], kind="stable")
        series = []
        for (s, g), x in p.groupby(["sample_id", "group_s"], sort=False):
            x = x.sort_values("bin")
            series.append({"name": s, "group": g, "x": [_xpos(int(b), fb, bb) for b in x["bin"]], "y": [_r(100 * v) for v in x["level"]]})
        means = []
        for g, x in p.groupby("group_s", sort=False):
            sm = x.groupby("bin")[["mc", "cov"]].sum().sort_index()
            m = sm["mc"] / sm["cov"].clip(lower=1)
            means.append({"name": f"{g} (mean)", "group": g, "x": [_xpos(int(b), fb, bb) for b in m.index], "y": [_r(100 * v) for v in m.values], "width": 3.2})
        fl = int(prm.get("flank_bp", 2000)) // 1000
        return {"type": "line", "series": series + means, "xTicks": [{"at": -1, "label": f"−{fl} kb"}, {"at": 0, "label": "TSS"},
                                                                     {"at": 1, "label": "TES"}, {"at": 2, "label": f"+{fl} kb"}],
                "shade": [0, 1], "vRefs": [0, 1], "valueSuffix": "%",
                "xLabel": "Upstream · gene body (scaled; shaded) · downstream", "yLabel": f"m{ctx} (%)", "contexts": contexts}
    if name == "pca":
        t = _csv(rd / "W07_samples" / "pca.csv")
        if t is None:
            return {"type": "message", "text": "No PCA: too few CpG sites were covered in every sample."}
        v = _csv(rd / "W07_samples" / "pca_variance.csv")
        ve = list(v["pct_variance"]) if v is not None else [0, 0]
        groups = _group_order(job, t["group"].astype(str))
        return {"type": "scatter", "x": [_r(x) for x in t["PC1"]], "y": [_r(x) for x in t.get("PC2", pd.Series(0, index=t.index))],
                "group": [groups.index(g) for g in t["group"].astype(str)], "groups": [{"name": g} for g in groups],
                "label": t["sample_id"].tolist(), "labelled": list(range(len(t))), "radius": 7,
                "xLabel": f"PC1 ({ve[0]:.1f}%)", "yLabel": f"PC2 ({ve[1] if len(ve) > 1 else 0:.1f}%)"}
    if name == "correlation":
        t = _csv(rd / "W07_samples" / "sample_correlation.csv")
        if t is None:
            return {"type": "message", "text": "No correlation: too few CpG sites were covered in every sample."}
        qc = _csv(rd / "W05_levels_qc" / "samples_qc.csv")
        grp = dict(zip(qc["sample_id"], qc["group"].astype(str))) if qc is not None else {}
        order = _group_order(job, [grp.get(i, "") for i in t["sample_id"]])
        ids = sorted(t["sample_id"].tolist(), key=lambda i: (order.index(grp.get(i, "")), i))   # same group colours as elsewhere
        t = t.set_index("sample_id").loc[ids].reset_index()
        vals = t[ids].to_numpy()
        return {"type": "heatmap", "rows": ids, "cols": ids, "values": [[_r(x) for x in r] for r in vals], "scale": "sequential",
                "zLabel": "Pearson r", "zMin": _r(float(np.nanmin(vals))), "zMax": 1, "cellText": len(ids) <= 12,
                "colAnnotations": [{"name": "group", "values": [grp.get(i, "") for i in ids]}]}
    if name == "genes_ch":
        t = _csv(rd / "W08_differential" / "genes_ch_test.csv")
        if t is None or not len(t):
            return {"type": "message", "text": "Gene-body non-CpG methylation was not compared in this run (it needs two groups, a GTF and enough reads per gene)."}
        sig = t["significant"].astype(str).eq("True")
        d = t["difference"].astype(float)
        grp = np.where(sig & (d > 0), 0, np.where(sig, 1, 2))
        lab = [int(i) for i in np.argsort(t["p"].to_numpy())[:12] if sig.iloc[int(i)]]
        cs, ctl = job.get("case") or "case", job.get("control") or "control"
        mcols = [c for c in t.columns if c.startswith("m") and c.endswith(("_" + cs, "_" + ctl))]
        return {"type": "scatter", "x": [_r(100 * v) for v in d], "y": [_r(-np.log10(max(float(p), 1e-300))) for p in t["p"]],
                "group": grp.tolist(), "label": t["gene_name"].astype(str).tolist(), "labelled": lab,
                "groups": [{"name": f"higher in {cs}", "color": "#D55E00"}, {"name": f"lower in {cs}", "color": "#0072B2"},
                           {"name": "no difference", "color": "#9a9a9a"}],
                "fields": [{"name": c, "values": [_pct(v, 2) if v == v else None for v in t[c]]} for c in mcols] +
                          [{"name": "FDR", "values": [_r(v) for v in t["fdr"]]}, {"name": "gene length (kb)", "values": [_r(v) for v in t["length_kb"]]}],
                "xLabel": f"Difference in gene-body mCA ({cs} minus {ctl}, percentage points)", "yLabel": "−log10 P", "vLines": [0]}
    if name == "dmrs":
        t = _csv(rd / "W08_differential" / "dmrs.csv")
        if t is None or not len(t):
            return {"type": "message", "text": "No differentially methylated regions."}
        d = t["difference"].astype(float)
        cs = job.get("case") or "case"
        near = t["nearest_gene"].fillna("").astype(str) if "nearest_gene" in t.columns else pd.Series("", index=t.index)
        return {"type": "scatter", "x": [_r(100 * v) for v in d], "y": [_r(np.log10(max(float(v), 1))) for v in t["length"]],
                "group": np.where(d > 0, 0, 1).tolist(), "groups": [{"name": f"more methylated in {cs}", "color": "#D55E00"}, {"name": f"less methylated in {cs}", "color": "#0072B2"}],
                "label": [f"{c}:{s:,}-{e:,}" + (f" ({g})" if g else "") for c, s, e, g in zip(t["chr"], t["start"], t["end"], near)],
                "labelled": list(range(min(8, len(t)))),
                "fields": [{"name": "CpGs", "values": [int(v) for v in t["nCG"]]}, {"name": "length (bp)", "values": [int(v) for v in t["length"]]},
                           {"name": "nearest gene", "values": near.tolist()},
                           {"name": "promoter of", "values": t.get("promoter_of", pd.Series("", index=t.index)).fillna("").astype(str).tolist()}],
                "xLabel": f"Difference in mCG ({cs} minus {job.get('control') or 'control'}, percentage points)", "yLabel": "Region length (log10 bp)", "vLines": [0]}
    raise KeyError(name)


SERVABLE = {".png", ".pdf", ".csv", ".gz", ".md", ".json", ".txt", ".log", ".tsv", ".html"}


def safe_file(job_id: str, rel: str) -> Path:
    rd = _rd(job_id).resolve()
    p = (rd / rel).resolve()
    if rd not in p.parents or not p.is_file() or p.suffix not in SERVABLE:
        raise KeyError(rel)
    return p


def bundle(job_id: str) -> Path:
    """The results without the large intermediate files (BAMs, cytosine reports, per-sample CpG tables)."""
    rd = _rd(job_id)
    z = rd.parent.parent / f"wgbs_{job_id}.zip"
    if not z.exists() or z.stat().st_mtime < rd.stat().st_mtime:
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in rd.rglob("*"):
                rel = p.relative_to(rd)
                if not p.is_file() or p.suffix in (".rds", ".bam", ".bai") or (p.is_symlink() and not p.exists()):
                    continue
                if rel.parts[0] in ("W02_trim_qc", "W03_align", "W04_call_methylation") and p.suffix not in (".csv", ".png", ".pdf", ".txt", ".json"):
                    continue
                if rel.parts[0] in ("W02_trim_qc", "W03_align", "W04_call_methylation") and "report" in p.name.lower() and p.stat().st_size > 5e6:
                    continue
                if "inputs" in rel.parts[:1] and p.stat().st_size > 5e6:
                    continue
                zf.write(p, p.relative_to(rd.parent))
    return z


# ---- Results chat -------------------------------------------------------------------------------------------------
CHAT_PROMPT = """You answer questions about one whole-genome bisulfite sequencing (WGBS) analysis made with the lab's code
bank, for a biologist without a computational background. 'run' says where the analysis is; if it is still running, the
results are not there yet: say so and answer from 'run'. Otherwise answer only from the results given; give numbers
exactly as written, with the sample, group, gene or region they belong to. mCG is CpG methylation (usually 70-85% in
mammalian tissue, low at active promoters); mCA (and mCT, mCC) is non-CpG methylation, a few percent in neurons and much
lower in most other cells, building up over gene bodies. Levels are methylated reads over all reads. A DMR is a region
whose CpG methylation differs between the groups; a difference in methylation is not proof of a change in expression.
Low bisulfite conversion (below 99%) inflates non-CpG levels. If the results do not answer the question, say so and say
which tab shows it (Overview, Levels, Line plots, Regions & genes, Quality, Report, Downloads). Keep answers short (1-5
sentences) and plain. Do not present background knowledge as a result; if you add some, say it is background."""

CHAT_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}, "maxItems": 6}},
               "required": ["answer", "files"]}


def run_info(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = wgbs_jobs.load(job_id)
    steps = progress(d, job)
    info = {"status": job["status"], "steps": [{"step": s["text"], "status": s["status"], **({"took_s": s["seconds"]} if s.get("seconds") else {})} for s in steps]}
    if job.get("error"):
        info["error"] = job["error"]
    if job["status"] in ("queued", "running"):
        cur = next((s for s in steps if s["status"] == "running"), None)
        info["now"] = cur["text"] if cur else "starting"
        info["estimated_time"] = ("from methylation calls: a few minutes per sample for a whole mouse or human genome (samples are read "
                                  "in parallel) plus 10-30 minutes for the comparison; from reads: aligning takes several hours per sample "
                                  "for a whole genome at 30x (much less for a small test); the example (one chromosome, 6 samples) takes about 10 minutes")
        info["what_you_get"] = ("Methylation levels per sample in each context (mCG, mCA, mCT, mCC), line plots of mCG and mCA across "
                                "genes, a PCA of the samples, the regions whose methylation differs between the groups with the genes "
                                "near them, genes whose gene-body mCA differs, quality checks, a report and a methods paragraph.")
    return info


def chat_context(job_id: str, question: str = "") -> dict:
    job = wgbs_jobs.load(job_id)
    ctx = {"title": job.get("title"), "description": job.get("description"), "samples": job.get("n_samples"), "groups": job.get("groups"),
           "comparison": f"{job.get('case')} vs {job.get('control')} (reference)" if job.get("case") else None,
           "input": job.get("input_kind"), "genome": job.get("genome"), "run": run_info(job_id)}
    if job["status"] not in ("success", "success_with_errors"):
        return ctx
    rd = _rd(job_id)
    ctx["headline"] = headline(rd, job)
    qc = _csv(rd / "W05_levels_qc" / "samples_qc.csv")
    if qc is not None:
        keep = [c for c in ("sample_id", "group", "mCG", "mCA", "mCT", "mCC", "mCHG", "mCHH", "cpgs_covered", "cpg_mean_coverage", "conversion") if c in qc.columns]
        ctx["samples_table"] = _rec(qc[keep].head(60))
    al = _csv(rd / "W03_align" / "alignment_summary.csv")
    if al is not None:
        ctx["alignment"] = _rec(al.head(60))
    lv = _json(rd / "W05_levels_qc" / "levels_summary.json")
    ctx["quality_flags"] = {k: lv.get(k) for k in ("low_conversion", "low_coverage", "notes")}
    ctx["profiles"] = _json(rd / "W06_regions_profiles" / "profiles_summary.json")
    ctx["pca"] = _json(rd / "W07_samples" / "samples_summary.json")
    ctx["differential"] = _json(rd / "W08_differential" / "differential_summary.json")
    words = {w.upper() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{1,15}", question)}
    if words:
        g = _csv(rd / "W06_regions_profiles" / "genes_levels.csv")
        if g is not None:
            hit = g[g["gene_name"].astype(str).str.upper().isin(words)]
            if len(hit):
                ctx["asked_genes_levels"] = _rec(hit.head(8))
        t = _csv(rd / "W08_differential" / "genes_ch_test.csv")
        if t is not None:
            hit = t[t["gene_name"].astype(str).str.upper().isin(words)]
            if len(hit):
                ctx["asked_genes_mCA_test"] = _rec(hit.head(8))
        d = _csv(rd / "W08_differential" / "dmrs.csv")
        if d is not None and "nearest_gene" in d.columns:
            hit = d[d["nearest_gene"].astype(str).str.upper().isin(words) | d.get("promoter_of", pd.Series("", index=d.index)).astype(str).str.upper().isin(words)]
            if len(hit):
                ctx["asked_genes_dmrs"] = _rec(hit.head(10))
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
        a = llm.chat_json(CHAT_PROMPT, json.dumps({"results": ctx, "earlier": hist, "question": question}, default=str), CHAT_SCHEMA, max_tokens=700)
        from .singlecell import dedupe_answer
        t.append({"role": "assistant", "text": dedupe_answer(str(a.get("answer") or "").strip()) or "Sorry, I have no answer.",
                  "files": [str(f) for f in a.get("files") or []][:6], "model": getattr(llm, "name", None), "at": _now()})
    except Exception as e:  # noqa: BLE001
        t.append({"role": "assistant", "text": f"The assistant is not available right now ({e}). The results are in the tabs.", "at": _now()})
    _chat_path(job_id).write_text(json.dumps(t, indent=1))
    return {"transcript": t}


def reset_chat(job_id: str) -> dict:
    _chat_path(job_id).unlink(missing_ok=True)
    return {"transcript": []}
