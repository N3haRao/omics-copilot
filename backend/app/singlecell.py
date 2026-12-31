"""Single-cell RNA-seq on the site: inputs, setup (with the assistant), runs of the code bank's scrna module, results.

A single-cell job is one run of codebank/scrna/scripts/run_scrna.R with the module's own R
($COPILOT_HOME/envs/scrna, scrna/install/install_scrna.sh). Its folder (data/scrna/<job>/) holds job.json,
samples.csv, config.yaml, console.log and runs/<code-bank run folder>/.

Inputs are never copied: a folder on the server with one 10x output per sample (or a Seurat / SingleCellExperiment
.rds) is used where it is; an uploaded .zip of sample folders is unpacked once into data/scrna/uploads/<id>/.

The setup assistant (open-weight model) proposes the groups, the donor of each sample and the cell-type reference
from the researcher's description and the sample names; it cannot leave samples out or choose methods. The run chat
answers from the run's own result files; findings about cell types and samples must agree with the code bank's
(SC07 labels, SC02 flags), or they are labelled as the assistant's own observation.
"""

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

from . import codebank, server_files
from .config import settings

FINAL = {"success", "success_with_errors", "failed", "cancelled", "interrupted"}
STEP_START = re.compile(r"Step (\d+)/(\d+): (\S+) \.\.\.")
STEP_DONE = re.compile(r"\bdone in ([0-9.]+) s")
REFERENCES = {
    "auto": "Automatic (human: Human Primary Cell Atlas; mouse: mouse bulk RNA-seq)",
    "monaco_immune": "Monaco immune cells (human blood / PBMC)",
    "dice": "DICE (human immune cells)",
    "hpca": "Human Primary Cell Atlas (human, many tissues)",
    "blueprint_encode": "Blueprint / ENCODE (human, immune and stroma)",
    "immgen": "ImmGen (mouse immune cells)",
    "mouse_rnaseq": "Mouse bulk RNA-seq (mouse, many tissues)",
    "none": "No reference: clusters only",
}
# settings the page (and the assistant) may change; everything else stays at the module's defaults
SETTINGS = {
    "cluster_resolution": (float, 0.1, 3.0),
    "padj_cutoff": (float, 0.0001, 0.2),
    "log2fc_cutoff": (float, 0.0, 5.0),
    "max_mito_pct": (float, 1.0, 100.0),
    "annotation_label": (str, ("main", "fine")),
    "doublet_method": (str, ("scdblfinder", "none")),
    "normalisation": (str, ("lognormalize", "sctransform")),
}
MAX_UNZIPPED = 50 * 1024**3


class ScError(ValueError):
    """A problem in plain language."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def root() -> Path:
    return settings.data_dir / "scrna"


def _job_dir(job_id: str) -> Path:
    if not job_id or any(ch not in "0123456789abcdef-" for ch in job_id):
        raise KeyError(job_id)
    d = root() / job_id
    if not (d / "job.json").exists():
        raise KeyError(job_id)
    return d


# ---- The module's R ---------------------------------------------------------------------------------
_r_ok: dict[str, bool] = {}


def rscript() -> str | None:
    """The scrna module's Rscript: $SCRNA_RSCRIPT, or $COPILOT_HOME/envs/scrna/bin/Rscript (install_scrna.sh)."""
    home = Path(os.environ.get("COPILOT_HOME") or settings.data_dir.parent)
    for c in (os.environ.get("SCRNA_RSCRIPT"), str(home / "envs" / "scrna" / "bin" / "Rscript")):
        if c and Path(c).is_file():
            if c not in _r_ok:
                try:
                    p = subprocess.run([c, "-e", "cat(requireNamespace('Seurat', quietly = TRUE))"], capture_output=True,
                                       text=True, timeout=120)
                    _r_ok[c] = p.stdout.strip().endswith("TRUE")
                except (OSError, subprocess.SubprocessError):
                    _r_ok[c] = False
            if _r_ok[c]:
                return c
    return None


def status() -> dict:
    r = rscript()
    module = (codebank.manifest().get("modules") or {}).get("scrna")
    why = None
    if not module:
        why = "The code bank has no single-cell module (it needs code bank v0.8.0 or later)."
    elif not r:
        why = "The single-cell R is not installed on this server: run codebank/scrna/install/install_scrna.sh."
    return {"available": why is None, "why": why, "rscript": r, "references": REFERENCES,
            "python": bool(scrna_python()), "star": bool(star_path()), "genomes": genomes(),
            "v011": _codebank_has_reads(),
            "settings": {k: (list(v[1]) if isinstance(v[1], tuple) else [v[1], v[2]]) for k, v in SETTINGS.items()},
            "steps": [{"name": s["name"], "description": s.get("description", "")} for s in (module or {}).get("steps") or []]}


# ---- Code bank v0.11.0: raw reads, other omics -------------------------------------------------------------------------
FASTQ_RE = re.compile(r"^(.*?)(?:_S[0-9]+)?(?:_L[0-9]{3})?_(R[12]|I[12])(?:_[0-9]{3})?\.f(?:ast)?q(?:\.gz)?$")


def _codebank_has_reads() -> bool:
    """The installed code bank can start from FASTQ and has steps 11-15 (v0.11.0+)."""
    try:
        return codebank.path("scrna", "scripts", "SC00_reads.R").exists()
    except Exception:  # noqa: BLE001
        return False


def scrna_python() -> str | None:
    """The single-cell Python (scVelo, LIANA, mofapy2), as the code bank looks for it."""
    for c in (os.environ.get("SCRNA_PYTHON"), str(Path(os.environ.get("COPILOT_HOME", "")) / "envs" / "scpy" / "bin" / "python")
              if os.environ.get("COPILOT_HOME") else None):
        if c and Path(c).exists():
            return c
    return None


def star_path() -> str | None:
    """STAR next to the single-cell R (the scrna environment holds it), else on the PATH."""
    r = rscript()
    if r:
        p = Path(r).resolve().parent / "STAR"
        if p.exists():
            return str(p)
    return shutil.which("STAR")


def genomes() -> list[dict]:
    """The genomes the bulk FASTQ workflow keeps on this server (GENCODE, downloaded once): reused for single-cell reads."""
    from . import fastq
    out = []
    for sp in fastq.REFERENCES:
        try:
            st = fastq.reference_status(sp)
        except Exception:  # noqa: BLE001
            continue
        out.append({"species": sp, "label": st["label"], "ready": bool(st["files"].get("genome_fasta") and st["files"].get("gtf")),
                    "downloading": (st.get("download") or {}).get("status") == "running"})
    return out


def genome_files(species: str) -> dict:
    """genome_fasta, gtf and (when its format suits this STAR) the existing STAR index of a species."""
    from . import fastq
    p = fastq._ref_paths(species)
    out = {"genome_fasta": p["genome_fasta"], "gtf": p["gtf"], "star_index": None}
    gp = p["star_index"] / "genomeParameters.txt"
    if (p["star_index"] / "SA").exists() and gp.exists() and "versionGenome\t2.7.4a" in gp.read_text():
        out["star_index"] = p["star_index"]
    return out


def fastq_samples(path: Path) -> list[dict]:
    """Samples from FASTQ file names (as the code bank's SC00): <sample>_S1_L001_R1_001.fastq.gz, or one folder per sample."""
    found: dict[str, dict] = {}
    for f in sorted(list(path.glob("*.f*q*")) + list(path.glob("*/*.f*q*"))):
        m = FASTQ_RE.match(f.name)
        if not m or m.group(2) not in ("R1", "R2"):
            continue
        sample = f.parent.name if f.parent != path else m.group(1)
        e = found.setdefault(sample, {"sample": sample, "format": "fastq", "cells": None, "R1": 0, "R2": 0, "size_gb": 0.0})
        e[m.group(2)] += 1
        e["size_gb"] += f.stat().st_size / 1e9
    for e in found.values():
        e["lanes"] = e["R1"]
        e["size_gb"] = round(e["size_gb"], 2)
    return list(found.values())


def _table_header(p: Path) -> list[str]:
    opener = gzip.open if p.name.endswith(".gz") else open
    with opener(p, "rt", errors="replace") as f:
        first = f.readline()
    sep = "\t" if first.count("\t") > first.count(",") else ","
    return [c.strip().strip('"') for c in first.rstrip("\n").split(sep)]


def other_omics(spec: dict, samples: list[str]) -> tuple[dict, list[dict]]:
    """The optional inputs of step 15: bulk counts (+ their sample table) and extra layers. Returns (config, check lines)."""
    cfg, lines = {}, []

    def pick(tok):
        try:
            return server_files.resolve(tok)
        except server_files.PickError as e:
            raise ScError(str(e))
    if spec.get("bulk_server"):
        try:
            bp = pick(spec["bulk_server"])
            head = _table_header(bp)
            if not bp.is_file() or len(head) < 3:
                raise ScError("The bulk counts table needs genes in rows and one column per bulk sample.")
            cfg["bulk_counts_file"] = str(bp)
            lines.append({"status": "pass", "text": f"bulk RNA-seq: {len(head) - 1} samples in {bp.name}; their cell-type shares are "
                                                    "estimated from this study's cell types"})
            if spec.get("bulk_samples_server"):
                sp_ = pick(spec["bulk_samples_server"])
                cols = _table_header(sp_)
                cond = _clean(spec.get("bulk_condition")) or (cols[1] if len(cols) > 1 else "")
                if cond not in cols:
                    lines.append({"status": "fail", "text": f"The bulk sample table has no column '{cond}' (it has: {', '.join(cols)})."})
                else:
                    cfg.update(bulk_metadata_file=str(sp_), bulk_condition=cond)
                    lines.append({"status": "pass", "text": f"bulk groups from the column '{cond}': their shares are compared"})
        except ScError as e:
            lines.append({"status": "fail", "text": f"Bulk counts: {e}"})
    layers = []
    for tok in spec.get("extra_layers_server") or []:
        try:
            lp = pick(tok)
            cols = _table_header(lp)[1:]
            hit = [c for c in cols if c in samples]
            if not hit:
                lines.append({"status": "fail", "text": f"{lp.name}: no column is named like a sample ({', '.join(samples[:3])} ...). "
                                                        "Features in rows, one column per sample."})
                continue
            layers.append(str(lp))
            miss = [n for n in samples if n not in cols]
            lines.append({"status": "pass" if not miss else "note",
                          "text": f"extra layer {lp.name}: {len(hit)} of {len(samples)} samples" + (f" (missing: {', '.join(miss[:4])})" if miss else "")})
        except ScError as e:
            lines.append({"status": "fail", "text": f"Extra layer: {e}"})
    if layers:
        cfg["extra_layers"] = layers
    return cfg, lines


# ---- Inputs -------------------------------------------------------------------------------------------
def _tenx(entry: Path) -> dict | None:
    """A sample entry: a 10x folder (directly or in filtered_feature_bc_matrix/, outs/filtered_feature_bc_matrix/),
    a folder with filtered_feature_bc_matrix.h5, or an .h5 file. Same rules as the module (scrna_utils.R find_10x)."""
    if entry.is_file() and entry.suffix == ".h5":
        return {"type": "h5", "path": entry}
    if not entry.is_dir():
        return None
    for d in (entry, entry / "filtered_feature_bc_matrix", entry / "outs" / "filtered_feature_bc_matrix"):
        if d.is_dir() and any((d / n).exists() for n in ("matrix.mtx", "matrix.mtx.gz")):
            return {"type": "mtx", "path": d}
    for h in (entry / "filtered_feature_bc_matrix.h5", entry / "outs" / "filtered_feature_bc_matrix.h5"):
        if h.exists():
            return {"type": "h5", "path": h}
    h5 = list(entry.glob("*.h5"))
    return {"type": "h5", "path": h5[0]} if len(h5) == 1 else None


def _n_cells(src: dict) -> int | None:
    if src["type"] != "mtx":
        return None
    for n in ("barcodes.tsv.gz", "barcodes.tsv"):
        p = src["path"] / n
        if p.exists():
            opener = gzip.open if n.endswith(".gz") else open
            with opener(p, "rt") as f:
                return sum(1 for _ in f)
    return None


def inspect_folder(path: Path) -> dict:
    samples, skipped = [], []
    for e in sorted(path.iterdir(), key=lambda p: p.name):
        if e.name.startswith("."):
            continue
        src = _tenx(e)
        if src is None:
            skipped.append(e.name)
            continue
        samples.append({"sample": e.stem if e.is_file() else e.name, "format": src["type"], "cells": _n_cells(src)})
    if not samples:
        fq = fastq_samples(path)
        if fq:
            if not _codebank_has_reads():
                raise ScError("This folder holds FASTQ files. Starting from raw reads needs code bank v0.11.0 or later "
                              "(installed: " + str(codebank.version_info().get("version", "?")) + "). Use Cell Ranger / STARsolo output meanwhile.")
            bad = [e["sample"] for e in fq if e["R1"] != e["R2"]]
            if bad:
                raise ScError("These samples do not have an R2 file for every R1 file: " + ", ".join(bad[:5]))
            return {"kind": "fastq", "path": str(path), "samples": fq, "skipped": [], "columns": {}}
    if not samples:
        raise ScError("No 10x sample found in this folder. It needs one folder per sample (with matrix.mtx(.gz), features.tsv(.gz) "
                      "and barcodes.tsv(.gz), or filtered_feature_bc_matrix.h5), one .h5 file per sample, or FASTQ files "
                      "(<sample>_S1_L001_R1_001.fastq.gz and _R2_).")
    return {"kind": "tenx", "path": str(path), "samples": samples, "skipped": skipped, "columns": {}}


INSPECT_RDS = r"""
args <- commandArgs(trailingOnly = TRUE)
obj <- readRDS(args[1])
md <- if (inherits(obj, "Seurat")) obj[[]] else as.data.frame(SummarizedExperiment::colData(obj))
keep <- vapply(md, function(v) { u <- length(unique(v)); u >= 1 && u <= 500 && !is.numeric(v) || (is.numeric(v) && u <= 50) }, logical(1))
md <- md[, keep, drop = FALSE]
md[] <- lapply(md, as.character)
data.table::fwrite(md, args[2])
cat(class(obj)[1], ncol(obj), nrow(obj), sep = "\t")
"""


def inspect_rds(path: Path, work: Path) -> dict:
    r = rscript()
    if not r:
        raise ScError("Reading an .rds needs the single-cell R (codebank/scrna/install/install_scrna.sh).")
    work.mkdir(parents=True, exist_ok=True)
    out = work / "cell_metadata.csv"
    p = subprocess.run([r, "-e", INSPECT_RDS, str(path), str(out)], capture_output=True, text=True, timeout=900)
    if p.returncode != 0 or not out.exists():
        raise ScError("The .rds could not be read: " + (p.stderr.strip().splitlines() or ["no output"])[-1][:300])
    cls, n_cells, n_genes = (p.stdout.strip().splitlines() or ["?\t0\t0"])[-1].split("\t")
    with open(out, newline="") as f:
        rows = list(csv.DictReader(f))
    return {"kind": "rds", "path": str(path), "object": cls, "n_cells": int(n_cells), "n_genes": int(n_genes),
            "columns": _column_summary(rows), "samples": [], "skipped": []}


def _column_summary(rows: list[dict]) -> dict:
    cols = list(rows[0].keys()) if rows else []
    return {c: sorted({r[c] for r in rows}, key=str)[:200] for c in cols}


def rds_samples(job_inputs: Path, sample_column: str) -> dict:
    """With a sample column chosen: the samples, their cell counts and the columns that are constant within a sample."""
    with open(job_inputs / "cell_metadata.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows or sample_column not in rows[0]:
        raise ScError(f"'{sample_column}' is not a column of the cell metadata.")
    per: dict[str, dict] = {}
    for r in rows:
        s = r[sample_column]
        d = per.setdefault(s, {"cells": 0, "values": {}})
        d["cells"] += 1
        for c, v in r.items():
            d["values"].setdefault(c, set()).add(v)
    constant = [c for c in rows[0] if c != sample_column and all(len(d["values"][c]) == 1 for d in per.values())]
    samples = [{"sample": s, "format": "rds", "cells": d["cells"], "values": {c: next(iter(d["values"][c])) for c in constant}}
               for s, d in sorted(per.items())]
    return {"samples": samples, "sample_columns": constant}


def uploads_root() -> Path:
    return root() / "uploads"


def save_upload(name: str, fh) -> dict:
    """An uploaded .zip of sample folders (unpacked) or an .rds (kept): {upload_id, path}."""
    uid = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    d = uploads_root() / uid
    d.mkdir(parents=True)
    low = name.lower()
    if low.endswith(".rds"):
        dest = d / re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        with open(dest, "wb") as out:
            shutil.copyfileobj(fh, out, 1024 * 1024)
        return {"upload_id": uid, "path": str(dest), "kind": "rds"}
    if not low.endswith(".zip"):
        shutil.rmtree(d)
        raise ScError("Upload a .zip with one folder per sample (10x output), or an .rds with a Seurat object / SingleCellExperiment.")
    tmp = d / "upload.zip"
    with open(tmp, "wb") as out:
        shutil.copyfileobj(fh, out, 1024 * 1024)
    dest = d / "samples"
    try:
        with zipfile.ZipFile(tmp) as zf:
            if sum(i.file_size for i in zf.infolist()) > MAX_UNZIPPED:
                raise ScError("The .zip file unpacks to more than 50 GB: put the folders on the server and choose them instead.")
            base = dest.resolve()
            for info in zf.infolist():
                if info.is_dir() or "__MACOSX" in info.filename or Path(info.filename).name.startswith("."):
                    continue
                target = (dest / info.filename).resolve()
                if base not in target.parents:
                    raise ScError(f"The .zip file contains an unsafe path: {info.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile:
        raise ScError("This is not a valid .zip file.")
    finally:
        tmp.unlink(missing_ok=True)
    # one top folder holding the sample folders: use it
    items = [p for p in dest.iterdir() if not p.name.startswith(".")]
    if len(items) == 1 and items[0].is_dir() and _tenx(items[0]) is None:
        dest = items[0]
    return {"upload_id": uid, "path": str(dest), "kind": "tenx"}


def resolve_input(spec: dict) -> Path:
    """The input path of a spec: a server choice (token) or an upload."""
    if spec.get("upload_id"):
        uid = str(spec["upload_id"])
        if any(ch not in "0123456789abcdef-" for ch in uid):
            raise ScError("Unknown upload.")
        d = uploads_root() / uid
        if not d.is_dir():
            raise ScError("The upload was not found.")
        rds = list(d.glob("*.rds"))
        if rds:
            return rds[0]
        s = d / "samples"
        items = [p for p in s.iterdir() if not p.name.startswith(".")] if s.is_dir() else []
        return items[0] if len(items) == 1 and items[0].is_dir() and _tenx(items[0]) is None else s
    if spec.get("server"):
        try:
            return server_files.resolve(spec["server"])
        except server_files.PickError as e:
            raise ScError(str(e))
    raise ScError("Choose the data: a folder on the server, an upload, or an .rds.")


def inspect(spec: dict) -> dict:
    p = resolve_input(spec)
    if p.is_file() and p.suffix.lower() == ".rds":
        key = re.sub(r"[^A-Za-z0-9]+", "_", str(p))[-80:]
        work = root() / "inspect" / key
        if (work / "info.json").exists():
            info = json.loads((work / "info.json").read_text())
        else:
            info = inspect_rds(p, work)
            (work / "info.json").write_text(json.dumps(info))
        if spec.get("sample_column"):
            info = {**info, **rds_samples(work, spec["sample_column"]), "sample_column": spec["sample_column"]}
        return info
    if p.is_dir():
        return inspect_folder(p)
    raise ScError("Choose a folder with one 10x output per sample, or an .rds file.")


# ---- The setup assistant ---------------------------------------------------------------------------------
ASSIST_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "groups": {"type": "object", "additionalProperties": {"type": "string"}},
        "donors": {"type": "object", "additionalProperties": {"type": "string"}},
        "reference_level": {"type": "string"},
        "test_level": {"type": "string"},
        "organism": {"type": "string", "enum": ["human", "mouse", "unknown"]},
        "annotation_reference": {"type": "string", "enum": list(REFERENCES)},
        "settings": {"type": "object"},
    },
    "required": ["reply", "groups", "reference_level", "test_level", "annotation_reference"],
}
ASSIST_PROMPT = """You help set up a single-cell RNA-seq analysis (the lab's code bank: QC, doublets, clusters, cell types
with SingleR, composition, pseudobulk DESeq2 per cell type). You get the sample names (with any sample properties already
known), the setup so far and the conversation. Answer in JSON:
- "reply": two to four plain sentences to the researcher: what you set up and what they should confirm. If something
  needed is unknown (which samples are which group, which is the control), ask.
- "groups": every sample -> its experimental group (short names, e.g. ctrl, stim, WT, KO).
- "donors": sample -> donor / animal / patient, ONLY when the same donor appears in both groups (paired design); else {}.
- "reference_level": the control group; "test_level": the group compared with it.
- "organism": human or mouse if known.
- "annotation_reference": the cell-type reference that fits the tissue: monaco_immune or dice for human blood / PBMC /
  immune cells, immgen for mouse immune cells, hpca or blueprint_encode for other human tissue, mouse_rnaseq for other
  mouse tissue, auto when unsure.
- "settings": only what the researcher asked to change, from: cluster_resolution (0.1-3, default 0.5), padj_cutoff,
  log2fc_cutoff, max_mito_pct, annotation_label (main | fine), doublet_method (scdblfinder | none),
  normalisation (lognormalize | sctransform).
Rules: you set up the analysis; you never decide what the cells are, never leave samples out, and never choose other
methods. Samples, not cells, are the replicates: if a group has one sample, say that the comparisons need at least two."""


CONTROL_WORDS = {"ctrl", "control", "ctl", "untreated", "vehicle", "veh", "wt", "wildtype", "mock", "naive", "baseline", "pre",
                 "healthy", "hc", "nt", "unstim", "unstimulated", "dmso", "pbs", "sham"}


def _rules(names: list[str], known: dict[str, dict]) -> dict:
    """Groups (and donors) from the sample names, e.g. donor101_ctrl / donor101_stim: the name part with a few repeated
    values is the group (one with a control word preferred); a part whose values each occur in more than one group is the
    donor. Falls back to the FASTQ page's rules."""
    parts = [re.split(r"[_\-.]+", n) for n in names]
    out = {"groups": {}, "control": None, "donors": {}}
    if len({len(p) for p in parts}) == 1 and len(names) >= 4:
        cand = []
        for i in range(len(parts[0])):
            vals = [p[i] for p in parts]
            levels = set(vals)
            if 2 <= len(levels) <= max(2, len(names) // 2) and all(vals.count(v) >= 2 for v in levels):
                ctl = [v for v in levels if v.lower() in CONTROL_WORDS]
                cand.append((0 if ctl else 1, len(levels), i, ctl))
        if cand:
            _, _, gi, ctl = sorted(cand)[0]
            groups = {n: p[gi] for n, p in zip(names, parts)}
            out.update(groups=groups, control=ctl[0] if ctl else sorted(set(groups.values()))[0])
            for i in range(len(parts[0])):
                if i == gi:
                    continue
                vals = {n: p[i] for n, p in zip(names, parts)}
                by = {}
                for n, v in vals.items():
                    by.setdefault(v, set()).add(groups[n])
                if 1 < len(by) < len(names) and all(len(g) > 1 for g in by.values()):
                    out["donors"] = vals
                    break
            return out
    from .fastq import suggest_groups
    g = suggest_groups(names)
    return {"groups": g.get("groups") or {}, "control": g.get("control"), "donors": {}}


def assist(samples: list[dict], messages: list[dict], current: dict | None = None, llm=None) -> dict:
    """The assistant's proposal for this conversation, checked; falls back to rules built from the sample names."""
    names = [s["sample"] for s in samples]
    known = {s["sample"]: s.get("values") or {} for s in samples}
    current = current or {}
    if llm is None:
        from .llm.factory import executor_llm
        llm = executor_llm()
    user = json.dumps({"samples": [{"sample": n, **({"properties": known[n]} if known[n] else {})} for n in names],
                       "setup_so_far": {k: current.get(k) for k in ("groups", "donors", "reference_level", "test_level",
                                                                     "annotation_reference", "settings") if current.get(k)},
                       "conversation": [{"from": m.get("role"), "text": m.get("text")} for m in messages[-12:]]})
    try:
        a = llm.chat_json(ASSIST_PROMPT, user, ASSIST_SCHEMA)
        origin = getattr(llm, "name", "assistant")
    except Exception as e:  # noqa: BLE001 - no model: the rules answer
        r = _rules(names, known)
        levels = sorted(set(r["groups"].values()))
        test = next((x for x in levels if x != r["control"]), None)
        return {"reply": f"The assistant is not available ({e}). I grouped the samples from their names"
                         + (" and paired them by donor" if r["donors"] else "") + "; check the setup below.",
                "groups": r["groups"], "donors": r["donors"], "reference_level": r["control"], "test_level": test,
                "annotation_reference": current.get("annotation_reference") or "auto", "settings": {}, "origin": "rules", "notes": []}
    notes = []
    groups = {n: str((a.get("groups") or {}).get(n) or (current.get("groups") or {}).get(n) or "").strip() for n in names}
    levels = sorted(set(v for v in groups.values() if v))
    ref, test = str(a.get("reference_level") or "").strip(), str(a.get("test_level") or "").strip()
    if ref not in levels or test not in levels or ref == test:
        notes.append("The assistant's groups did not name a control and a test group among the samples' groups; choose them below.")
        ref, test = (current.get("reference_level"), current.get("test_level"))
    donors = {n: str(v).strip() for n, v in (a.get("donors") or {}).items() if n in groups and str(v).strip()}
    if donors and len(donors) != len(names):
        notes.append("Donors were given for some samples only; they were left out.")
        donors = {}
    if not donors and not (current.get("donors") or {}):
        # the model often leaves donors out; when the names pair every sample with the same donor in both groups, use that
        r = _rules(names, known)
        rd = r.get("donors") or {}
        if len(rd) == len(names) and _paired(rd, groups):
            donors = rd
            notes.append("Donors read from the sample names (each donor is in both groups): a paired design. Clear the donor column for an unpaired one.")
    elif not donors:
        donors = dict(current.get("donors") or {})
    ann = a.get("annotation_reference") if a.get("annotation_reference") in REFERENCES else "auto"
    sets, dropped = clean_settings(a.get("settings") or {})
    defaults = _setting_defaults()
    same = lambda k, v: k in defaults and (str(v) == str(defaults[k]) or (isinstance(v, float) and _num_eq(v, defaults[k])))  # noqa: E731
    sets = {k: v for k, v in sets.items() if not same(k, v)}                       # the default is not a change
    asked = " ".join(str(m.get("text") or "") for m in messages if m.get("role") == "user").lower()
    unasked = [k for k in sets if not re.search(SETTING_WORDS[k], asked)]
    if unasked:                                                                    # only what the researcher asked for
        notes.append("Left at the default (not asked for): " + ", ".join(unasked) + ".")
        sets = {k: v for k, v in sets.items() if k not in unasked}
    if dropped:
        notes.append("Not changed (not a setting the assistant may change, or out of range): " + ", ".join(dropped) + ".")
    return {"reply": str(a.get("reply") or "").strip(), "groups": groups, "donors": donors, "reference_level": ref, "test_level": test,
            "annotation_reference": ann, "settings": {k: v for k, v in {**(current.get("settings") or {}), **sets}.items() if not same(k, v)},
            "organism": a.get("organism") if a.get("organism") in ("human", "mouse") else None, "origin": origin, "notes": notes}


SETTING_WORDS = {"cluster_resolution": r"resolution|cluster", "padj_cutoff": r"p[- ]?val|padj|fdr|cutoff|cut-off|threshold|stricter|looser",
                 "log2fc_cutoff": r"fold|log2|lfc|cutoff|cut-off|threshold|stricter|looser", "max_mito_pct": r"mito",
                 "annotation_label": r"fine|label|subtype|detail", "doublet_method": r"doublet",
                 "normalisation": r"normali|sctransform|lognormal"}


def _num_eq(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return False


def _paired(donors: dict, groups: dict) -> bool:
    """Every donor appears in more than one group."""
    by: dict[str, set] = {}
    for n, d in donors.items():
        by.setdefault(d, set()).add(groups.get(n))
    return bool(by) and all(len(g - {""}) >= 2 for g in by.values())


def _setting_defaults() -> dict:
    """The scrna module's defaults for the settings the assistant may change (from the code bank)."""
    try:
        import yaml
        from . import codebank
        d = yaml.safe_load(codebank.path("scrna", "config", "default_params.yaml").read_text()) or {}
    except Exception:  # noqa: BLE001
        return {}
    return {k: d[k] for k in SETTINGS if k in d}


def clean_settings(s: dict) -> tuple[dict, list[str]]:
    out, dropped = {}, []
    for k, v in (s or {}).items():
        rule = SETTINGS.get(k)
        if rule is None:
            dropped.append(k)
            continue
        if rule[0] is float:
            try:
                x = float(v)
            except (TypeError, ValueError):
                dropped.append(k)
                continue
            if not rule[1] <= x <= rule[2]:
                dropped.append(k)
                continue
            out[k] = x
        else:
            if str(v) not in rule[1]:
                dropped.append(k)
                continue
            out[k] = str(v)
    return out, dropped


# ---- Checks, start, run ----------------------------------------------------------------------------------
def _clean(x) -> str:
    return re.sub(r"\s+", " ", str(x or "")).strip()


def check(spec: dict) -> dict:
    lines = []

    def add(st, text):
        lines.append({"status": st, "text": text})
    st = status()
    if not st["available"]:
        add("fail", st["why"])
    try:
        info = inspect(spec)
    except ScError as e:
        add("fail", str(e))
        return {"ok": False, "lines": lines}
    if info["kind"] == "rds" and not spec.get("sample_column"):
        add("fail", "Choose the cell-metadata column that names each cell's sample.")
        return {"ok": False, "lines": lines}
    names = [s["sample"] for s in info["samples"]]
    groups = {n: _clean((spec.get("groups") or {}).get(n)) for n in names}
    donors = {n: _clean((spec.get("donors") or {}).get(n)) for n in names}
    add("pass", f"{len(names)} samples" + (f" ({sum(s['cells'] for s in info['samples'] if s.get('cells')):,} cells)"
                                            if all(s.get("cells") for s in info["samples"]) else ""))
    missing = [n for n, g in groups.items() if not g]
    if missing:
        add("fail", "No group for: " + ", ".join(missing))
    levels = sorted(set(g for g in groups.values() if g))
    ref, test = _clean(spec.get("reference_level")), _clean(spec.get("test_level"))
    if len(levels) < 2:
        add("fail", "At least two groups are needed to compare them.")
    elif ref not in levels or test not in levels or ref == test:
        add("fail", f"Choose the control and the test group among: {', '.join(levels)}.")
    else:
        n_ref = sum(1 for g in groups.values() if g == ref)
        n_test = sum(1 for g in groups.values() if g == test)
        if min(n_ref, n_test) < 2:
            add("note", f"{ref}: {n_ref} sample(s), {test}: {n_test}. Cell types and clusters are found, but the composition test and "
                        "differential expression need at least 2 samples per group (cells are not replicates): they will be skipped.")
        else:
            add("pass", f"{test} ({n_test} samples) vs {ref} ({n_ref} samples)")
    if any(donors.values()):
        if not all(donors.values()):
            add("fail", "Donor is filled in for some samples only.")
        else:
            in_both = {donors[n] for n in names if groups[n] == ref} & {donors[n] for n in names if groups[n] == test}
            if not in_both:
                add("fail", "No donor has samples in both groups, so donor and group cannot be told apart. Leave the donors empty.")
            else:
                add("pass", f"paired design: {len(in_both)} donor(s) with samples in both groups; donor is in the model")
    if info["kind"] == "fastq":
        add("pass", f"raw reads: {sum(e['lanes'] for e in info['samples'])} lane(s), {sum(e['size_gb'] for e in info['samples']):.1f} GB; "
                    "STARsolo maps and counts them first (chemistry from the read length, cells called as Cell Ranger does)")
        sp = spec.get("organism")
        g = {x["species"]: x for x in genomes()}
        if sp not in g:
            add("fail", "Choose the species (human or mouse): the reads are mapped to its genome.")
        elif not g[sp]["ready"]:
            add("fail", f"The {g[sp]['label']} genome is not on this server yet" + (" (downloading now)." if g[sp]["downloading"]
                else ": download it once (button next to the species); it is shared with the bulk FASTQ workflow."))
        else:
            gf = genome_files(sp)
            add("pass", f"genome: {g[sp]['label']}" + ("; its STAR index is reused" if gf["star_index"] else
                "; a STAR index is built the first time (about an hour, ~32 GB of memory), then kept"))
        if not star_path():
            add("fail", "STAR is not installed with the single-cell R: run codebank/scrna/install/install_scrna.sh again (v0.11.0 adds it).")
        if spec.get("assay") == "nuclei":
            add("pass", "single nuclei: intronic reads are counted too")
    if _codebank_has_reads():
        if not scrna_python():
            add("note", "The single-cell Python (scVelo, LIANA, MOFA2) is not installed: velocity, cell-cell communication and "
                        "multi-omics factors will be skipped (codebank/scrna/install/install_scrna.sh adds it).")
        if info["kind"] == "fastq":
            add("pass", "also from the reads: RNA velocity, splicing and poly(A) site usage per cell type")
        else:
            add("note", "RNA velocity, splicing and poly(A) sites need the raw reads (FASTQ); from count matrices they are skipped.")
        _, oo = other_omics(spec, names)
        lines.extend(oo)
        if len(names) >= 6 and scrna_python():
            add("pass", "multi-omics factors (MOFA2) across cell types" + (", composition and the extra layers" if spec.get("extra_layers_server") else
                        " and composition") + f" of the {len(names)} samples")
    elif spec.get("bulk_server") or spec.get("extra_layers_server"):
        add("fail", "Bulk RNA-seq and extra layers need code bank v0.11.0 or later.")
    ann = spec.get("annotation_reference") or "auto"
    if ann not in REFERENCES:
        add("fail", f"Unknown cell-type reference '{ann}'.")
    else:
        add("pass", f"cell types: {REFERENCES[ann]}")
    _, dropped = clean_settings(spec.get("settings") or {})
    if dropped:
        add("fail", "Settings out of range or unknown: " + ", ".join(dropped))
    return {"ok": not any(l["status"] == "fail" for l in lines), "lines": lines, "samples": names}


class ScManager:
    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scrna")
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def load(self, job_id: str) -> dict:
        return json.loads((_job_dir(job_id) / "job.json").read_text())

    def _save(self, job: dict) -> None:
        d = root() / job["id"]
        (d / "job.json.tmp").write_text(json.dumps(job, indent=2))
        (d / "job.json.tmp").replace(d / "job.json")

    def _update(self, job_id: str, **fields) -> dict:
        with self._lock:
            job = self.load(job_id)
            job.update(fields)
            self._save(job)
            return job

    def all(self) -> list[dict]:
        if not root().exists():
            return []
        return [json.loads((d / "job.json").read_text()) for d in sorted(root().iterdir(), reverse=True) if (d / "job.json").exists()]

    def recover(self) -> None:
        for j in self.all():
            if j["status"] not in FINAL:
                self._update(j["id"], status="interrupted", finished=_now(), error="The site was stopped while this analysis was running. Start it again.")

    def start(self, spec: dict) -> dict:
        chk = check(spec)
        if not chk["ok"]:
            raise ScError("; ".join(l["text"] for l in chk["lines"] if l["status"] == "fail"))
        info = inspect(spec)
        names = chk["samples"]
        groups = {n: _clean(spec["groups"][n]) for n in names}
        donors = {n: _clean((spec.get("donors") or {}).get(n)) for n in names}
        has_donor = all(donors.values())
        job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        d = root() / job_id
        d.mkdir(parents=True)
        with open(d / "samples.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sample", "condition"] + (["donor"] if has_donor else []))
            for n in names:
                w.writerow([n, groups[n]] + ([donors[n]] if has_donor else []))
        path = resolve_input(spec)
        sets, _ = clean_settings(spec.get("settings") or {})
        cfg = {"run_name": re.sub(r"[^A-Za-z0-9_]+", "_", f"{spec['test_level']}_vs_{spec['reference_level']}")[:40] or "scrna",
               "metadata_file": str(d / "samples.csv"), "condition": "condition",
               "reference_level": _clean(spec["reference_level"]), "test_level": _clean(spec["test_level"]),
               "covariates": ["donor"] if has_donor else [], "annotation_reference": spec.get("annotation_reference") or "auto", **sets}
        if spec.get("organism") in ("human", "mouse"):
            cfg["organism"] = spec["organism"]
        if info["kind"] == "rds":
            cfg.update(input_rds=str(path), sample_column=spec["sample_column"])
        elif info["kind"] == "fastq":
            gf = genome_files(spec["organism"])
            cfg.update(fastq_dir=str(path), genome_fasta=str(gf["genome_fasta"]), gtf=str(gf["gtf"]),
                       assay="nuclei" if spec.get("assay") == "nuclei" else "cells",
                       threads=max(2, min(16, (os.cpu_count() or 4) - 1)))
            if gf["star_index"]:
                cfg["star_index"] = str(gf["star_index"])
        else:
            cfg["input_dir"] = str(path)
        if _codebank_has_reads():
            oo, _ = other_omics(spec, names)
            cfg.update(oo)
            py = scrna_python()
            if py:
                cfg["scrna_python"] = py
        import yaml
        (d / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
        job = {"id": job_id, "kind": "scrna", "status": "queued", "created": _now(), "started": None, "finished": None, "error": None,
               "title": _clean(spec.get("title")) or f"{cfg['test_level']} vs {cfg['reference_level']}",
               "description": spec.get("description") or "", "input": {"kind": info["kind"], "path": str(path), "server": spec.get("server"),
                                                                        "upload_id": spec.get("upload_id"), "sample_column": spec.get("sample_column")},
               "samples": names, "groups": groups, "donors": donors if has_donor else {}, "config": cfg,
               "assay": cfg.get("assay"), "other_omics": {k: cfg[k] for k in ("bulk_counts_file", "bulk_metadata_file", "extra_layers") if k in cfg},
               "setup_origin": spec.get("setup_origin"), "transcript": spec.get("transcript") or [], "codebank": codebank.version_info()}
        self._save(job)
        self._pool.submit(self._run, job_id)
        return job

    def _run(self, job_id: str) -> None:
        d = root() / job_id
        if self.load(job_id)["status"] == "cancelled":
            return
        r = rscript()
        if not r:
            self._update(job_id, status="failed", finished=_now(), error=status()["why"])
            return
        self._update(job_id, status="running", started=_now())
        cmd = [r, str(codebank.path("scrna", "scripts", "run_scrna.R")), "--config", str(d / "config.yaml"), "--runs_dir", str(d / "runs")]
        try:
            with open(d / "console.log", "w") as log:
                proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=settings.codebank_dir, start_new_session=True)
                self._procs[job_id] = proc
                code = proc.wait()
        finally:
            self._procs.pop(job_id, None)
        if self.load(job_id)["status"] == "cancelled":
            self._update(job_id, finished=_now())
            return
        rd = run_dir(d)
        summ = json.loads((rd / "run_summary.json").read_text()) if rd and (rd / "run_summary.json").exists() else {}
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


def run_dir(d: Path) -> Path | None:
    runs = sorted(p for p in (d / "runs").iterdir() if p.is_dir()) if (d / "runs").exists() else []
    return runs[-1] if runs else None


def _tail_error(p: Path) -> str:
    if not p.exists():
        return "The analysis stopped before writing a log."
    lines = p.read_text(errors="replace").splitlines()
    bad = [l for l in lines if "FAILED" in l or "ERROR" in l or "fail]" in l]
    return " ".join((bad[-3:] or lines[-3:]))[:600]


# ---- Results ------------------------------------------------------------------------------------------------
FIGURES = [
    ("SC07_cell_types/umap_cell_types.png", "Cell types", "UMAP of all cells, coloured by the cell type of their cluster (SingleR)."),
    ("SC05_clusters/umap_clusters.png", "Clusters", "Clusters on the integrated embedding (Harmony across samples)."),
    ("SC05_clusters/umap_condition.png", "Groups", "The same UMAP coloured by group: the same cell type from both groups should overlap."),
    ("SC05_clusters/umap_samples.png", "Samples", "Coloured by sample: a cluster of one sample only is flagged."),
    ("SC08_composition/composition.png", "Composition", "Share of each sample's cells per cell type."),
    ("SC09_pseudobulk_de/de_genes_per_cell_type.png", "Genes per cell type", "Significant genes per cell type (pseudobulk DESeq2)."),
    ("SC09_pseudobulk_de/top_genes_heatmap.png", "Top genes", "log2 fold change of each cell type's top genes, across cell types."),
    ("SC06_markers/markers_dotplot.png", "Marker genes", "Top 3 marker genes of each cluster (they describe clusters, not the groups)."),
    ("SC02_cell_qc/qc_violins.png", "Cell QC", "UMIs, genes and % mitochondrial per sample, and the QC limits used (in the code bank figure: orange marks; interactive: in the tooltip)."),
    ("SC02_cell_qc/qc_scatter.png", "UMIs vs genes", "Each cell, coloured by % mitochondrial UMIs."),
    ("SC03_doublets/doublet_rates.png", "Doublets", "Doublets called per sample (bar) and the rate expected from the number of cells (line)."),
    ("SC04_normalise_integrate/pca_elbow.png", "PCA", "Variance per component; the dashed line marks the components used."),
    # code bank v0.11.0 (shown when the run made them)
    ("SC11_velocity/velocity_stream_cell_types.png", "RNA velocity", "Arrows: where cells are heading, from spliced vs unspliced RNA (scVelo), on the same UMAP. Streamlines stay an image; the pseudotime map below is interactive."),
    ("SC11_velocity/velocity_pseudotime.png", "Velocity pseudotime", "Each cell's position along the velocity arrows (early = dark, late = bright)."),
    ("SC12_communication/top_interactions.png", "Cell-cell communication", "Strongest ligand -> receptor interactions per group (LIANA consensus). Predictions from expression."),
    ("SC12_communication/interaction_changes.png", "Communication changes", "Interactions whose strength changes most between the groups (strength per sample, samples as replicates)."),
    ("SC13_splicing/junctions_per_cell_type.png", "Splicing per cell type", "Genes tested and genes with a change in junction usage, per cell type."),
    ("SC14_polya_sites/apa_proximal_shift.png", "Poly(A) sites", "Change in the share of each gene's proximal poly(A) site; > 0 = shorter 3' ends in the compared group."),
    ("SC15_integration/deconvolution.png", "Bulk deconvolution", "Estimated share of each cell type in each bulk RNA-seq sample, from this study's cell types."),
    ("SC15_integration/mofa_variance.png", "Multi-omics factors", "MOFA2: % of each layer's variance explained by each factor."),
    ("SC15_integration/mofa_factors.png", "Samples on the factors", "Samples on the first two MOFA2 factors, coloured by group."),
]
TABLES = [
    ("SC09_pseudobulk_de/pseudobulk_de_all.csv", "Pseudobulk DE, all cell types and genes"),
    ("SC09_pseudobulk_de/pseudobulk_de_significant.csv", "Pseudobulk DE, significant genes"),
    ("SC07_cell_types/cell_types_per_cluster.csv", "Cell type of each cluster"),
    ("SC08_composition/composition_test.csv", "Composition test"),
    ("SC08_composition/proportions.csv", "Cell-type proportions per sample"),
    ("SC06_markers/markers_all.csv", "Marker genes, all clusters"),
    ("SC02_cell_qc/qc_per_sample.csv", "Cell QC per sample"),
    ("SC03_doublets/doublets_per_sample.csv", "Doublets per sample"),
    ("SC05_clusters/cells.csv.gz", "Every cell: sample, group, cluster, UMAP"),
    # code bank v0.11.0 (listed when the run made them)
    ("SC00_reads/reads_per_sample.csv", "Reads per sample (STARsolo): valid barcodes, mapping, cells"),
    ("SC11_velocity/velocity_per_gene_and_cell_type.csv", "Velocity per gene and cell type"),
    ("SC12_communication/interactions_differential.csv", "Cell-cell communication: changes between the groups"),
    ("SC13_splicing/splicing_genes_all.csv", "Splicing per cell type, all genes tested"),
    ("SC14_polya_sites/apa_genes_all.csv", "Poly(A) site usage per cell type"),
    ("SC15_integration/deconvolution_proportions.csv", "Bulk deconvolution: cell shares"),
    ("SC15_integration/mofa_variance_explained.csv", "MOFA2 variance explained"),
]
SERVABLE = {".png", ".csv", ".gz", ".md", ".json", ".txt", ".log"}


def _json(p: Path):
    try:
        return json.loads(p.read_text()) if p.exists() else None
    except ValueError:
        return None


def _csv(p: Path, limit: int | None = None) -> list[dict]:
    if not p.exists():
        return []
    with open(p, newline="") as f:
        out = []
        for r in csv.DictReader(f):
            out.append(r)
            if limit and len(out) >= limit:
                break
        return out


def progress(d: Path, job: dict) -> list[dict]:
    steps = [{"name": s["name"], "description": s["description"], "status": "waiting", "seconds": None} for s in status()["steps"]]
    by = {s["name"]: s for s in steps}
    log = d / "console.log"
    current = None
    if log.exists():
        for line in log.read_text(errors="replace").splitlines():
            if m := STEP_START.search(line):
                current = m.group(3)
                if current in by:
                    by[current]["status"] = "running"
            elif current and (m := STEP_DONE.search(line)):
                if current in by:
                    by[current].update(status="success", seconds=float(m.group(1)))
            elif current and "FAILED (exit code" in line and current in by:
                by[current]["status"] = "failed"
    if job["status"] in FINAL:
        for s in steps:
            if s["status"] == "running":
                s["status"] = "failed" if job["status"] == "failed" else "stopped"
    return steps


def overview(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = sc_jobs.load(job_id)
    steps = progress(d, job)
    out = {**job, "steps": steps, "progress": round(100 * sum(s["status"] == "success" for s in steps) / max(1, len(steps))),
           "log_tail": (d / "console.log").read_text(errors="replace").splitlines()[-20:] if (d / "console.log").exists() else []}
    rd = run_dir(d)
    if not rd:
        return out
    j = lambda rel: _json(rd / rel)  # noqa: E731
    pb = j("SC09_pseudobulk_de/pseudobulk_summary.json") or {}
    out.update(
        run_id=rd.name,
        summary=j("run_summary.json"),
        validation=j("SC01_validate_scrna/validation_report.json"),
        qc=j("SC02_cell_qc/qc_summary.json"), qc_per_sample=_csv(rd / "SC02_cell_qc/qc_per_sample.csv"),
        doublets=j("SC03_doublets/doublet_summary.json"),
        clusters=j("SC05_clusters/cluster_summary.json"),
        cell_types=j("SC07_cell_types/cell_type_summary.json"),
        cell_types_per_cluster=_csv(rd / "SC07_cell_types/cell_types_per_cluster.csv"),
        markers=j("SC06_markers/marker_summary.json"),
        composition=j("SC08_composition/composition_summary.json"), composition_test=_csv(rd / "SC08_composition/composition_test.csv"),
        pseudobulk=pb,
        methods_md=(rd / "SC10_scrna_report/methods.md").read_text() if (rd / "SC10_scrna_report/methods.md").exists() else None,
        figures=[{"path": p, "title": t, "caption": c} for p, t, c in FIGURES if (rd / p).exists()],
        tables=[{"path": p, "label": t} for p, t in TABLES if (rd / p).exists()],
        headline=headline(rd, job),
        more=extra_results(rd).get("more_analyses") or {},
    )
    return out


def headline(rd: Path, job: dict) -> list[str]:
    s = _json(rd / "run_summary.json") or {}
    cfg = job.get("config") or {}
    out = []
    cells = s.get("cells") or {}
    if cells.get("input"):
        out.append(f"**{cells.get('final') or cells.get('after_qc'):,}** of {cells['input']:,} cells kept after QC and doublet removal "
                   f"({cells.get('doublets') or 0:,} doublets).")
    ct = s.get("cell_types") or {}
    if ct:
        top = sorted(ct.items(), key=lambda kv: -kv[1])
        out.append(f"**{len(ct)} cell types** in {s.get('n_clusters')} clusters ({s.get('cell_type_reference')}): "
                   + ", ".join(f"{k} ({v:,})" for k, v in top[:6]) + ("…" if len(top) > 6 else "") + ".")
    comp = s.get("composition") or {}
    if comp.get("tested"):
        sig = comp.get("significant") or []
        out.append("Composition: " + ("; ".join(f"**{x['cell_type']}** {x['direction']} (ratio {x['ratio']}, FDR {x['fdr']})" for x in sig)
                                      if sig else "no cell type's share differs significantly between the groups") + ".")
    elif comp.get("reason"):
        out.append("Composition: " + comp["reason"])
    pb = s.get("pseudobulk_de") or {}
    if pb.get("tested") and pb.get("cell_types"):
        parts = sorted(pb["cell_types"].items(), key=lambda kv: -kv[1]["n_significant"])
        out.append(f"Differential expression ({cfg.get('test_level')} vs {cfg.get('reference_level')}, {pb.get('significance_rule')}): "
                   + ", ".join(f"**{k}** {v['n_up']} up / {v['n_down']} down" for k, v in parts) + ".")
    elif pb.get("reason"):
        out.append("Differential expression: " + pb["reason"])
    return out


def de_table(job_id: str, cell_type: str, q: str = "", only_significant: bool = False, limit: int = 200) -> dict:
    d = _job_dir(job_id)
    rd = run_dir(d)
    if not rd:
        raise KeyError("no results")
    rows = []
    p = rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv"
    q = q.strip().lower()
    total = 0
    for r in _csv(p):
        if r.get("cell_type") != cell_type:
            continue
        if only_significant and r.get("significant") != "TRUE":
            continue
        if q and q not in (r.get("gene") or "").lower():
            continue
        total += 1
        if len(rows) < limit:
            rows.append({k: r.get(k) for k in ("gene", "gene_id", "baseMean", "log2FoldChange", "padj", "pvalue", "significant", "direction")})
    return {"cell_type": cell_type, "rows": rows, "total": total}


def safe_file(job_id: str, rel: str) -> Path:
    rd = run_dir(_job_dir(job_id))
    if rd is None:
        raise KeyError(rel)
    p = (rd / rel).resolve()
    if rd.resolve() not in p.parents or not p.is_file() or p.suffix.lower() not in SERVABLE:
        raise KeyError(rel)
    return p


def bundle(job_id: str) -> Path:
    """Every result file except the Seurat object (it can be GBs; downloaded on its own)."""
    d = _job_dir(job_id)
    rd = run_dir(d)
    if rd is None:
        raise KeyError("no results")
    target = d / f"{rd.name}.zip"
    if not target.exists() or target.stat().st_mtime < (rd / "run_summary.json").stat().st_mtime:
        tmp = d / f"{rd.name}_tmp.zip"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(rd.rglob("*")):
                if p.is_file() and p.name != "sc.rds":
                    z.write(p, f"{rd.name}/{p.relative_to(rd)}")
        tmp.replace(target)
    return target


def seurat_object(job_id: str) -> Path:
    rd = run_dir(_job_dir(job_id))
    p = rd / "SC07_cell_types" / "sc.rds" if rd else None
    if not p or not p.exists():
        raise KeyError("sc.rds")
    return p


# ---- The run chat ------------------------------------------------------------------------------------------
CHAT_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}}},
               "required": ["answer"]}
CHAT_PROMPT = """You answer questions about one finished single-cell RNA-seq analysis made with the lab's code bank (scrna module).
"more_analyses" (when present) has RNA velocity, cell-cell communication, splicing, poly(A) sites and integration with
other omics: say plainly when one did not run and why.
You get a summary of the analysis's own results (JSON), lookups for what the question names, and the question.
Answer in JSON: "answer" (plain prose, at most about 150 words, numbers from the results; say each fact once) and
"files" (the result files the answer comes from).
How to read the results:
- "which_respond_most": the code bank's ranking of cell types by number of significant genes, as a sentence. For questions
  such as which cell types respond most, answer from it: number 1 there is the cell type with the most significant genes.
- "de_ranking": the same ranking with each cell type's up / down counts and top genes.
- "gene_lookup": a gene the question names, in every cell type where it was tested (log2FC, padj, significant). A cell type
  missing there did not test that gene (too few counts) or was not tested at all ("not_tested").
- "cell_type_lookup": the top genes of a cell type the question names.
Rules:
- Use only these results. If they do not answer the question, say so and name the tab or file that would.
- Cell types are the code bank's (SingleR, step SC07): explain them, never relabel a cluster or call cells something else.
- Findings about samples (poor quality, outliers) come only from "qc.flags" (step SC02).
- Positive log2FC = higher in the test group. Do not recompute statistics or suggest per-cell tests.
- Do not invent genes, numbers or cell types."""
# An 8k-token model window holds the instructions, this context and the answer: the context stays under about 4-5k tokens.
CHAT_BUDGET_CHARS = int(os.environ.get("SC_CHAT_BUDGET_CHARS", "14000"))
GENE_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.\-]{1,19}")


def _r(x, d=3):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    return float(f"{v:.{d}g}")


def chat_context(job_id: str, question: str = "") -> dict:
    """What the chat model gets: a compact summary of the run, plus lookups for the genes and cell types the question
    names (from the full tables), kept under CHAT_BUDGET_CHARS so it always fits the model's window."""
    ov = overview(job_id)
    cfg = ov.get("config") or {}
    pb = ov.get("pseudobulk") or {}
    s = ov.get("summary") or {}
    ranking = sorted(((k, v) for k, v in (pb.get("cell_types") or {}).items()), key=lambda kv: -kv[1].get("n_significant", 0))
    as_list = lambda x: x if isinstance(x, list) else ([] if x is None else [x])  # noqa: E731
    ctx = {
        "which_respond_most": ranking_sentence(ranking),
        "comparison": f"{cfg.get('test_level')} (test) vs {cfg.get('reference_level')} (reference)",
        "design": "paired by donor" if cfg.get("covariates") else "unpaired",
        "samples": {g: sum(1 for x in ov["groups"].values() if x == g) for g in sorted(set(ov["groups"].values()))},
        "cells": s.get("cells"),
        "clusters": [f"cluster {r['cluster']}: {r['cell_type']} ({r['n_cells']} cells, {round(100 * float(r['fraction'] or 0))}% with this label)"
                     for r in ov.get("cell_types_per_cluster") or []],
        "cluster_markers": {k: as_list(v)[:5] for k, v in ((ov.get("markers") or {}).get("top_markers") or {}).items()},
        "de_rule": pb.get("significance_rule"),
        "de_ranking": [{"cell_type": k, "significant": v.get("n_significant"), "up": v.get("n_up"), "down": v.get("n_down"),
                        "cells": v.get("n_cells"), "top_up": as_list(v.get("top_up"))[:5], "top_down": as_list(v.get("top_down"))[:5]}
                       for k, v in ranking],
        "not_tested": pb.get("not_tested") or {},
        "composition": [{"cell_type": r["cell_type"], "ratio_test_vs_reference": _r(r.get("ratio_test_vs_reference")), "fdr": _r(r.get("fdr")),
                         "change": r.get("direction")} for r in ov.get("composition_test") or []] or (ov.get("composition") or {}).get("reason"),
        "qc": {"rule": (ov.get("qc") or {}).get("rule"), "flags": [f["message"] for f in as_list((ov.get("qc") or {}).get("flags"))],
               "per_sample": {r["sample_id"]: f"{r['cells_before']} -> {r['cells_after']} cells" for r in ov.get("qc_per_sample") or []}},
        "doublets": {k: (ov.get("doublets") or {}).get(k) for k in ("method", "n_doublets", "doublet_rate")},
        "cell_type_reference": (ov.get("cell_types") or {}).get("reference"),
    }
    # lookups for what the question names
    rd = run_dir(_job_dir(job_id))
    if rd:
        ctx.update(extra_results(rd))
    rows = _csv(rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv") if rd else []
    genes = {r["gene"].upper(): r["gene"] for r in rows}
    asked = []
    for t in GENE_TOKEN.findall(question):
        if (any(c.isdigit() for c in t) or t.isupper()) and t.upper() in genes and genes[t.upper()] not in asked:
            asked.append(genes[t.upper()])
    if asked:
        ctx["gene_lookup"] = {g: [{"cell_type": r["cell_type"], "log2FC": _r(r["log2FoldChange"]), "padj": _r(r["padj"]),
                                   "significant": r["significant"] == "TRUE"} for r in rows if r["gene"] == g] for g in asked[:8]}
    q = question.lower()
    names = [k for k, _ in ranking] or list(dict.fromkeys(r["cell_type"] for r in rows))
    types = [k for k in names if k.lower() in q or k.lower().rstrip("s") in q or k.lower().split()[0].rstrip("s") in q.split()]
    if types:
        look = {}
        for ct in types[:2]:
            sig = [r for r in rows if r["cell_type"] == ct and r["significant"] == "TRUE"]
            up = sorted((r for r in sig if float(r["log2FoldChange"]) > 0), key=lambda r: float(r["padj"] or 1))
            dn = sorted((r for r in sig if float(r["log2FoldChange"]) < 0), key=lambda r: float(r["padj"] or 1))
            look[ct] = {"up": [f"{r['gene']} ({_r(r['log2FoldChange'])})" for r in up[:30]],
                        "down": [f"{r['gene']} ({_r(r['log2FoldChange'])})" for r in dn[:15]]}
        ctx["cell_type_lookup"] = look
    # keep it under the budget: drop the least needed parts first
    for trim in (lambda c: c["qc"].pop("per_sample", None),
                 lambda c: c.update(cluster_markers={k: v[:3] for k, v in c["cluster_markers"].items()}),
                 lambda c: [v.update(up=v["up"][:15], down=v["down"][:8]) for v in (c.get("cell_type_lookup") or {}).values()],
                 lambda c: [r.update(top_up=r["top_up"][:3], top_down=r["top_down"][:3]) for r in c["de_ranking"]],
                 lambda c: c.pop("cluster_markers", None),
                 lambda c: [v.pop("top", None) for v in (c.get("more_analyses") or {}).values() if isinstance(v, dict)],
                 lambda c: c.update(gene_lookup=dict(list((c.get("gene_lookup") or {}).items())[:3])) if c.get("gene_lookup") else None):
        if len(json.dumps(ctx, default=str)) <= CHAT_BUDGET_CHARS:
            break
        trim(ctx)
    return ctx


def extra_results(rd: Path) -> dict:
    """Short summaries of the code bank v0.11.0 steps (velocity, communication, splicing, poly(A) sites, integration) for
    the chat: what ran, what did not and why, and the top results with their numbers."""
    out = {}
    v = _json(rd / "SC11_velocity" / "velocity_summary.json")
    if v:
        out["velocity"] = ({"ran": False, "why": v.get("reason")} if not v.get("run") else
                           {"ran": True, "method": v.get("method"), "unspliced_fraction": _r(v.get("unspliced_fraction")),
                            "mean_confidence": _r(v.get("mean_confidence")), "flags": v.get("flags"),
                            "note": "Velocity describes where cells are heading; it does not compare the groups."})
    c = _json(rd / "SC12_communication" / "communication_summary.json")
    if c:
        if not c.get("run"):
            out["communication"] = {"ran": False, "why": c.get("reason")}
        else:
            rows = _csv(rd / "SC12_communication" / "interactions_differential.csv")
            top = [f"{r['source']} -> {r['target']}: {r['ligand_complex']}-{r['receptor_complex']} log2FC {_r(r.get('log2fc'))}, FDR {_r(r.get('fdr'))}"
                   for r in rows[:8] if r.get("p") not in (None, "", "NA")]
            out["communication"] = {"ran": True, "method": c.get("method"), "tested": c.get("interactions_tested"),
                                    "significant": c.get("significant"), "up": c.get("up"), "down": c.get("down"), "top": top,
                                    "note": "Predictions from expression, to test experimentally."}
    sp = _json(rd / "SC13_splicing" / "splicing_summary.json")
    if sp:
        if not sp.get("run"):
            out["splicing"] = {"ran": False, "why": sp.get("reason")}
        else:
            sig = [r for r in _csv(rd / "SC13_splicing" / "splicing_genes_significant.csv")][:10]
            out["splicing"] = {"ran": True, "per_cell_type": {k: f"{x.get('n_significant')} of {x.get('genes_tested')} genes"
                                                               for k, x in (sp.get("cell_types") or {}).items()},
                               "top": [f"{r['gene']} in {r['cell_type']} (FDR {_r(r['FDR'])})" for r in sig], "limits": sp.get("limits")}
    ap = _json(rd / "SC14_polya_sites" / "apa_summary.json")
    if ap:
        if not ap.get("run"):
            out["polya_sites"] = {"ran": False, "why": ap.get("reason")}
        else:
            sig = [r for r in _csv(rd / "SC14_polya_sites" / "apa_genes_significant.csv")][:10]
            out["polya_sites"] = {"ran": True, "sites_found": ap.get("sites_found"),
                                  "per_cell_type": {k: f"{x.get('n_significant')} of {x.get('genes_tested')} genes ({x.get('shorter')} shorter, {x.get('longer')} longer 3' ends)"
                                                    for k, x in (ap.get("cell_types") or {}).items()},
                                  "top": [f"{r['gene']} in {r['cell_type']}: {r['direction']} (FDR {_r(r['FDR'])})" for r in sig]}
    ig = _json(rd / "SC15_integration" / "integration_summary.json")
    if ig:
        d, m = ig.get("deconvolution") or {}, ig.get("mofa") or {}
        out["integration"] = {
            "bulk_deconvolution": ({"ran": False, "why": d.get("reason")} if not d.get("run") else
                                   {"ran": True, "bulk_samples": d.get("bulk_samples"), "median_fit_r": _r(d.get("median_fit_r")),
                                    "group_test": [f"{g['cell_type']}: {_r(g.get('mean_reference'))} -> {_r(g.get('mean_test'))} (FDR {_r(g.get('fdr'))})"
                                                   for g in (d.get("group_test") or [])], "flags": d.get("flags")}),
            "mofa": ({"ran": False, "why": m.get("reason")} if not m.get("run") else
                     {"ran": True, "layers": list((m.get("layers") or {}).keys()), "factor_most_related_to_groups": m.get("factor_most_related_to_groups"),
                      "note": m.get("note")})}
    return {"more_analyses": out} if out else {}


def ranking_sentence(ranking: list) -> str:
    if not ranking:
        return "Differential expression was not tested, so there is no ranking."
    parts = [f"{i}. {k}: {v.get('n_significant', 0):,} significant genes ({v.get('n_up', 0):,} up, {v.get('n_down', 0):,} down)"
             for i, (k, v) in enumerate(ranking, 1)]
    return "Ranked by number of significant genes (most first): " + "; ".join(parts) + "."


MOST_CLAIM = re.compile(r"\b(respond(?:s|ed|ing)?\s+(?:the\s+)?(?:most|strongest)|strongest\s+response|most\s+(?:responsive|affected|changed|"
                        r"significant|differentially\s+expressed|DEGs?)|highest\s+number\s+of|largest\s+number\s+of|most\s+(?:genes|DEGs))\b", re.I)


def ranking_problems(text: str, ranking: list) -> list[str]:
    """Sentences that put another cell type first than the code bank's ranking (by number of significant genes)."""
    if not ranking:
        return []
    from .agents.claims import NEGATION, split
    first, top = ranking[0][0], ranking[0][1]
    names = sorted((k for k, _ in ranking), key=len, reverse=True)
    out = []
    for sentence in split(text):
        if not MOST_CLAIM.search(sentence) or NEGATION.search(sentence):
            continue
        named = []
        rest = sentence
        for k in names:                                   # longest names first: "mixed (CD4+ T cells)" before "CD4+ T cells"
            if k.lower() in rest.lower():
                named.append(k)
                rest = re.sub(re.escape(k), " ", rest, flags=re.I)
        if named and first not in named:
            n = dict(ranking)[named[0]].get("n_significant", 0)
            out.append(f"{named[0]} has {n:,} significant genes; the code bank's ranking puts {first} first ({top.get('n_significant', 0):,})")
    return out


def dedupe_answer(text: str) -> str:
    """A small model can get stuck repeating itself: keep each sentence once, and stop where the repeating starts."""
    from .agents.claims import split
    seen, out, repeats = set(), [], 0
    for sentence in split(text):
        key = re.sub(r"\W+", " ", sentence.lower()).strip()
        if key in seen:
            repeats += 1
            if repeats >= 3:
                break
            continue
        seen.add(key)
        out.append(sentence)
    joined = " ".join(out)
    return joined + (" (The answer started repeating itself and was shortened.)" if repeats >= 3 else "")


CELLTYPE_CLAIM = re.compile(r"\bcluster\s+(\d+)\s+(?:is|are|looks?\s+like|appears?\s+to\s+be|represents?|consists?\s+of|contains?)\s+"
                            r"(?:(?:likely|probably|mostly|mainly|clearly|actually)\s+)?(?:(?:an?|the)\s+)?"
                            r"((?:[A-Za-z0-9+\-]+\s+){0,2}?cells?)\b", re.I)


def celltype_problems(text: str, per_cluster: list[dict]) -> list[str]:
    """Sentences that give a cluster another cell type than the code bank's."""
    lab = {r["cluster"]: r["cell_type"] for r in per_cluster}
    out = []
    from .agents.claims import split
    for s in split(text):
        for m in CELLTYPE_CLAIM.finditer(s):
            k, claimed = m.group(1), m.group(2).strip()
            code = lab.get(k)
            if code is None:
                continue
            norm = lambda x: re.sub(r"[^a-z0-9]+", "", x.lower().replace("cells", "").replace("cell", ""))  # noqa: E731
            if norm(claimed) and norm(claimed) not in norm(code) and norm(code) not in norm(claimed):
                out.append(f"cluster {k}: the code bank labelled it {code}, not {claimed}")
    return out


def sample_flags(job_id: str):
    from .agents.claims import SampleFlags
    ov = overview(job_id)
    sf = SampleFlags(samples=set(ov["samples"]))
    for f in (ov.get("qc") or {}).get("flags") or []:
        sf.flags.setdefault(f["sample_id"], []).append({"source": "code bank step SC02 (qc_summary.json)", "flag": f["flag"], "message": f["message"]})
    return sf


def chat(job_id: str, question: str, llm=None) -> dict:
    d = _job_dir(job_id)
    job = sc_jobs.load(job_id)
    if job["status"] not in ("success", "success_with_errors"):
        raise ScError("The analysis has not finished yet.")
    path = d / "chat.json"
    transcript = json.loads(path.read_text()) if path.exists() else []
    transcript.append({"role": "user", "text": question, "at": _now()})
    if llm is None:
        from .llm.factory import executor_llm
        llm = executor_llm()
    ctx = chat_context(job_id, question)
    history = [{"from": m["role"], "text": m["text"][:400]} for m in transcript[-5:-1] if m["role"] in ("user", "assistant")]
    try:
        a = llm.chat_json(CHAT_PROMPT, json.dumps({"results": ctx, "earlier": history, "question": question}, default=str), CHAT_SCHEMA,
                          max_tokens=700)
        answer = dedupe_answer(str(a.get("answer") or "").strip())
        files = [str(f) for f in a.get("files") or []][:8]
        msg = {"role": "assistant", "text": answer, "files": files, "model": getattr(llm, "name", "assistant"), "at": _now()}
    except Exception as e:  # noqa: BLE001
        msg = {"role": "assistant", "text": f"The assistant is not available ({e}). The results are in the tabs above.", "files": [], "at": _now()}
        answer = ""
    transcript.append(msg)
    if answer:
        from .agents.claims import note, unsupported
        ov = overview(job_id)
        per_cluster = ov.get("cell_types_per_cluster") or []
        problems = celltype_problems(answer, per_cluster)
        ranking = sorted(((k, v) for k, v in ((ov.get("pseudobulk") or {}).get("cell_types") or {}).items()),
                         key=lambda kv: -kv[1].get("n_significant", 0))
        rank_problems = ranking_problems(answer, ranking)
        sf = sample_flags(job_id)
        found = unsupported(answer, sf)
        if problems or found or rank_problems:
            labels = "; ".join(f"{r['cluster']}: {r['cell_type']}" for r in per_cluster)
            text = []
            if problems:
                text.append("Guardrail: this answer names cell types the code bank did not assign (" + "; ".join(problems) +
                            "). Treat it as the assistant's own reading of the markers, not a result. The code bank's labels (SingleR): " + labels + ".")
            if rank_problems:
                text.append("Guardrail: this answer does not match the code bank's ranking (" + "; ".join(rank_problems) + "). "
                            + ranking_sentence(ranking))
            if found:
                text.append(note(found, sf))
            transcript.append({"role": "guardrail", "text": " ".join(text), "at": _now()})
    path.write_text(json.dumps(transcript, indent=1))
    return {"transcript": transcript}


def transcript(job_id: str) -> list:
    p = _job_dir(job_id) / "chat.json"
    return json.loads(p.read_text()) if p.exists() else []


sc_jobs = ScManager()
