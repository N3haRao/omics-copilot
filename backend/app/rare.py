"""Rare-disease RNA analysis on PoleStarAI: the rare/ module of the RNA-seq code bank (Tier 1 of the lab's plan).

For each patient (proband), what is abnormal compared with a reference cohort of the same tissue and protocol:
expression outliers (OUTRIDER), splicing outliers (FRASER 2), mono-allelic expression, and one ranked list of
candidate genes with the rare variants nearby. The user points at a folder on the server (or tries the example), the
assistant fills in who is the patient, the family and the gene panel from what the user says, and the site runs the
module with its own R ($COPILOT_HOME/envs/rare, rare/install/install_rare.sh).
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

from . import codebank
from .config import settings

FINAL = {"success", "success_with_errors", "failed", "cancelled", "interrupted"}
STEP_START = re.compile(r"Step (\d+)/(\d+): (\S+) \.\.\.")
STEP_DONE = re.compile(r"\bdone in ([0-9.]+) s")
ROLES = ("proband", "affected", "parent", "sibling", "control")
STEP_TEXT = {
    "R01_validate_inputs": "Checking the samples, files and cohort size",
    "R02_qc_identity": "Checking sample quality, sex and identity",
    "R03_expression_outliers": "Finding genes expressed far too low or too high (OUTRIDER)",
    "R04_splicing_outliers": "Finding abnormal splicing (FRASER 2)",
    "R05_monoallelic": "Finding genes expressed from one copy only",
    "R06_candidates": "Ranking candidate genes for each patient",
    "R07_report": "Writing the report and methods",
}
FILE_KINDS = ("sample_sheet", "counts_file", "gtf_file", "junction_counts_file", "site_counts_file")
MAX_EXAMPLE_TRIES = 1


class RareError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def root() -> Path:
    return settings.data_dir / "rare"


def home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or settings.data_dir.parent)


# ---- The module's R ----------------------------------------------------------------------------------
_r_ok: dict[str, bool] = {}


def rscript() -> str | None:
    """$RARE_RSCRIPT, or $COPILOT_HOME/envs/rare/bin/Rscript (rare/install/install_rare.sh), with OUTRIDER and FRASER."""
    for c in (os.environ.get("RARE_RSCRIPT"), str(home() / "envs" / "rare" / "bin" / "Rscript")):
        if c and Path(c).is_file():
            if c not in _r_ok:
                try:
                    p = subprocess.run([c, "-e", "cat(all(sapply(c('OUTRIDER','FRASER'), requireNamespace, quietly = TRUE)))"],
                                       capture_output=True, text=True, timeout=180)
                    _r_ok[c] = p.stdout.strip().endswith("TRUE")
                except (OSError, subprocess.SubprocessError):
                    _r_ok[c] = False
            if _r_ok[c]:
                return c
    return None


def module() -> dict | None:
    return (codebank.manifest().get("modules") or {}).get("rare")


def status() -> dict:
    why = None
    if not module():
        why = "The code bank has no rare-disease module (it needs RNA-seq code bank v0.10.0 or later)."
    elif not rscript():
        why = "The rare-disease R is not installed on this server: run codebank/rare/install/install_rare.sh."
    return {"available": why is None, "why": why, "example": example_status(), "roles": list(ROLES),
            "steps": [{"name": k, "text": v} for k, v in STEP_TEXT.items()]}


# ---- Inputs: a folder on the server -------------------------------------------------------------------
def _head(p: Path, n: int = 2) -> list[str]:
    try:
        op = gzip.open if p.suffix == ".gz" else open
        with op(p, "rt", errors="ignore") as fh:
            return [fh.readline().rstrip("\n\r") for _ in range(n)]
    except (OSError, EOFError):
        return []


def _split(line: str) -> list[str]:
    sep = "\t" if "\t" in line else ","
    return [c.strip().strip('"') for c in line.split(sep)]


def _classify(p: Path) -> dict | None:
    name = p.name.lower()
    stem = re.sub(r"\.(gz|bgz)$", "", name)
    if stem.endswith(".gtf"):
        return {"kind": "gtf_file"}
    if stem.endswith(".vcf"):
        hdr = []
        try:
            op = gzip.open if name.endswith((".gz", ".bgz")) else open
            with op(p, "rt", errors="ignore") as fh:
                for line in fh:
                    if line.startswith("#CHROM"):
                        hdr = line.rstrip("\n").split("\t")[9:]
                        break
                    if not line.startswith("#"):
                        break
        except (OSError, EOFError):
            pass
        return {"kind": "vcf", "samples": hdr}
    if name.endswith(".bam"):
        return {"kind": "bam"}
    if not re.search(r"\.(csv|tsv|txt)$", stem):
        return None
    lines = _head(p)
    if not lines or not lines[0]:
        return None
    cols = _split(lines[0])
    low = [c.lower() for c in cols]
    if {"seqnames", "start", "end"} <= set(low):
        is_site = "type" in low or "splicesiteid" in low
        meta = {"seqnames", "start", "end", "width", "strand", "startid", "endid", "splicesiteid", "type"}
        return {"kind": "site_counts_file" if is_site else "junction_counts_file", "samples": [c for c in cols if c.lower() not in meta]}
    if ({"contig", "position"} <= set(low) or {"chr", "pos"} <= set(low)) and any(c in low for c in ("refcount", "ref_count")):
        return {"kind": "allele_counts"}
    if any(c in low for c in ("sample_id", "sample", "rna_id")) and any(c in low for c in ("role", "status", "group")):
        return {"kind": "sample_sheet", "columns": cols}
    if len(cols) >= 6 and len(lines) > 1:
        vals = _split(lines[1])[1:]
        num = sum(bool(re.fullmatch(r"-?[0-9.]+(e[+-]?[0-9]+)?", v, re.I)) for v in vals)
        if vals and num >= 0.9 * len(vals):
            return {"kind": "counts_file", "samples": cols[1:]}
    return None


def _match_sample(name: str, ids: list[str]) -> str | None:
    """The sample a per-sample file belongs to: the longest sample ID found in its name."""
    hits = [s for s in ids if s and re.search(rf"(^|[^A-Za-z0-9]){re.escape(s)}([^A-Za-z0-9]|$)", name)]
    return max(hits, key=len) if hits else None


def inspect_folder(path: Path) -> dict:
    """The files in a folder (up to three levels): which is the sample sheet, counts, GTF, junction counts, and the
    per-sample allele counts, VCFs and BAMs; the samples (from the sheet, else the counts table)."""
    if not path.is_dir():
        raise RareError("Choose a folder that holds the counts table and the other files.")
    files = []
    for p in sorted(path.rglob("*")):
        rel = p.relative_to(path)
        if not p.is_file() or len(rel.parts) > 4 or any(x.startswith(".") for x in rel.parts):
            continue
        c = _classify(p)
        if c:
            files.append({"rel": str(rel), "name": p.name, "size_mb": round(p.stat().st_size / 1e6, 2), **c})
    if not files:
        raise RareError("No usable files in this folder: it needs at least a gene counts table (genes x samples) or junction counts.")
    pick = {}
    for kind in FILE_KINDS:
        c = [f for f in files if f["kind"] == kind]
        if c:
            pick[kind] = max(c, key=lambda f: f["size_mb"])["rel"]
    rows: list[dict] = []
    if "sample_sheet" in pick:
        df = pd.read_csv(path / pick["sample_sheet"], sep=None, engine="python", dtype=str, keep_default_na=False)
        df.columns = [c.lower() for c in df.columns]
        sid = next(c for c in ("sample_id", "sample", "rna_id") if c in df.columns)
        rcol = next(c for c in ("role", "status", "group") if c in df.columns)
        for r in df.to_dict("records"):
            rows.append({"sample_id": str(r[sid]).strip(), "role": _role(r.get(rcol)), "family_id": r.get("family_id", ""),
                         "sex": r.get("sex", ""), "allele_counts": r.get("allele_counts", ""), "vcf": r.get("vcf", ""), "bam": r.get("bam", "")})
    else:
        ids: list[str] = []
        for kind in ("counts_file", "junction_counts_file"):
            if kind in pick:
                ids = next(f["samples"] for f in files if f["rel"] == pick[kind])
                break
        rows = [{"sample_id": s, "role": "control", "family_id": "", "sex": "", "allele_counts": "", "vcf": "", "bam": ""} for s in ids]
    ids = [r["sample_id"] for r in rows]
    for f in files:
        if f["kind"] in ("allele_counts", "vcf", "bam"):
            s = _match_sample(f["name"], ids)
            if f["kind"] == "vcf" and not s and len(f.get("samples") or []) == 1 and f["samples"][0] in ids:
                s = f["samples"][0]
            if s:
                f["sample"] = s
                field = {"allele_counts": "allele_counts", "vcf": "vcf", "bam": "bam"}[f["kind"]]
                for r in rows:
                    if r["sample_id"] == s and not r[field]:
                        r[field] = f["rel"]
    return {"files": files, "pick": pick, "rows": rows}


def _role(x) -> str:
    v = str(x or "").strip().lower()
    v = {"patient": "proband", "case": "proband", "index": "proband", "mother": "parent", "father": "parent",
         "unaffected": "control", "reference": "control", "healthy": "control"}.get(v, v)
    return v if v in ROLES else "control"


# ---- The example ---------------------------------------------------------------------------------------
def example_dir() -> Path:
    return root() / "example"


def example_status() -> dict:
    return {"ready": _example_current(example_dir())}


def _example_current(d: Path) -> bool:
    """The real-data example (it has expected.json); an older example with planted answers (truth.json) is made again."""
    return (d / "rare.yaml").exists() and (d / "expected.json").exists()


def prepare_example() -> Path:
    d = example_dir()
    if _example_current(d):
        return d
    r = rscript()
    if not r:
        raise RareError(status()["why"] or "The rare-disease R is not installed.")
    tmp = root() / f"example.tmp{secrets.token_hex(3)}"
    tmp.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([r, str(codebank.path("rare", "scripts", "make_example_data.R")), "--out", str(tmp)], capture_output=True,
                       text=True, timeout=900, cwd=settings.codebank_dir)
    if p.returncode != 0 or not (tmp / "rare.yaml").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise RareError("Could not build the example: " + (p.stderr or p.stdout)[-400:])
    shutil.rmtree(d, ignore_errors=True)
    tmp.rename(d)
    return d


def example_spec() -> dict:
    """Real patients, nothing planted: splice-junction counts of 12 individuals from Kremer et al. 2017 (shipped with
    FRASER), two of them diagnosed with a TIMMDC1 or an MCOLN1 splice defect (rare/scripts/make_example_data.R)."""
    d = prepare_example()
    info = inspect_folder(d)
    return {"folder": str(d), "folder_label": "Example: real patients from Kremer et al. 2017 (splicing)",
            **info, "candidate_genes": [], "min_cohort": 10,
            "title": "Example: two patients with known splice defects",
            "description": ("Real fibroblast RNA-seq from Kremer et al. 2017 (Nat Commun), the subset shipped with the FRASER package: "
                            "splice-junction counts of 12 people around the genes TIMMDC1 and MCOLN1. sample1 and sample3 are patients "
                            "the study diagnosed with a splice defect (TIMMDC1 and MCOLN1); the analysis is not told which. The other ten "
                            "are the reference cohort, smaller than the 50 recommended. Nothing is planted. These public data have only "
                            "splicing, so expression outliers, one-copy expression and variants are not part of this example.")}


# ---- Setup assistant ------------------------------------------------------------------------------------------
SETUP_PROMPT = """You set up a rare-disease RNA analysis on PoleStarAI for a clinician or biologist without a computational
background. The analysis is the lab's tested code bank: each patient's RNA is compared with a reference cohort of other
people's RNA (same tissue and protocol) to find genes expressed abnormally, abnormal splicing and genes expressed from one
copy only, then candidate genes are ranked. You only say who is who and which genes are of interest. Speak plainly and
briefly (2-4 sentences): say what you filled in and ask about anything you could not tell.

You get the samples found (with their current role), the files found, the current setup and the conversation. Fill in:
- roles: only for samples the user talks about: {sample_id, role, family_id, sex}. role: proband (the patient),
  affected (an affected relative), parent, sibling, control. Everyone else stays a control (the cohort). family_id: a
  short label shared by a patient and their relatives (e.g. F1). sex: male, female or "" if not said.
- candidate_genes: gene symbols the user names as suspected or as their gene panel (e.g. "we suspect TIMMDC1 or
  NDUFS4"). Never add genes the user did not name, even if the phenotype suggests some.
- title: a short name, if the user gives one or it is obvious (e.g. the family or patient ID).
Never invent sample IDs: use only the ones listed. If the user has not said who the patient is, ask."""

SETUP_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "roles": {"type": "array", "maxItems": 50, "items": {"type": "object", "properties": {
            "sample_id": {"type": "string"}, "role": {"type": "string", "enum": list(ROLES)},
            "family_id": {"type": "string"}, "sex": {"type": "string", "enum": ["male", "female", ""]}},
            "required": ["sample_id", "role"]}},
        "candidate_genes": {"type": "array", "maxItems": 200, "items": {"type": "string"}},
        "title": {"type": "string"},
    },
    "required": ["answer", "roles", "candidate_genes"],
}
GENE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-\.]{0,19}$")


def assist(spec: dict, messages: list[dict], llm) -> dict:
    rows = spec.get("rows") or []
    ids = {r["sample_id"] for r in rows}
    current = {"rows": rows, "candidate_genes": spec.get("candidate_genes") or [], "title": spec.get("title") or ""}
    user = json.dumps({"samples": [{"sample_id": r["sample_id"], "role": r["role"], "family_id": r.get("family_id", "")} for r in rows][:400],
                       "n_samples": len(rows), "files": [{k: f.get(k) for k in ("name", "kind", "sample")} for f in (spec.get("files") or [])][:60],
                       "current_setup": {"candidate_genes": current["candidate_genes"], "title": current["title"],
                                         "probands": [r["sample_id"] for r in rows if r["role"] in ("proband", "affected")]},
                       "conversation": [{"from": m.get("role"), "text": str(m.get("text", ""))[:1500]} for m in messages[-10:]]})
    try:
        a = llm.chat_json(SETUP_PROMPT, user, SETUP_SCHEMA, max_tokens=1800)
    except Exception as e:  # noqa: BLE001
        return {"answer": f"The setup assistant is not available right now ({e}). You can set the roles in the table yourself.",
                "setup": current, "changes": []}
    new_rows = [dict(r) for r in rows]
    by_id = {r["sample_id"]: r for r in new_rows}
    changed_rows = False
    for x in a.get("roles") or []:
        sid = str(x.get("sample_id") or "").strip()
        if sid not in ids or x.get("role") not in ROLES:
            continue
        r = by_id[sid]
        for k in ("role", "family_id", "sex"):
            v = str(x.get(k) or "").strip()[:20] if k != "role" else x["role"]
            if v and r.get(k) != v:
                r[k] = v
                changed_rows = True
    genes = list(dict.fromkeys([g.strip().upper() for g in (a.get("candidate_genes") or []) if GENE_OK.match(str(g).strip())]))
    new = {"rows": new_rows, "candidate_genes": list(dict.fromkeys(current["candidate_genes"] + genes)),
           "title": str(a.get("title") or "").strip()[:80] or current["title"]}
    changes = (["roles"] if changed_rows else []) + (["candidate_genes"] if new["candidate_genes"] != current["candidate_genes"] else []) + \
              (["title"] if new["title"] != current["title"] else [])
    return {"answer": str(a.get("answer") or "").strip() or "I filled in what I could; please check the table.",
            "setup": new, "changes": changes}


# ---- Checks ---------------------------------------------------------------------------------------------------
def _within(folder: Path, rel: str) -> Path | None:
    """A file named relative to the chosen folder, which must stay inside it ('..' is refused). The file itself may be a
    link to data elsewhere on the server (e.g. a genome or GEO downloads linked into the folder): it is used as named."""
    if not rel:
        return None
    base = Path(os.path.abspath(folder))
    p = Path(os.path.abspath(base / rel))
    return p if base in p.parents and p.is_file() else None


def _header_samples(p: Path | None) -> list[str]:
    if not p:
        return []
    c = _classify(p)
    return (c or {}).get("samples") or []


def check(spec: dict) -> dict:
    lines: list[dict] = []

    def add(st: str, text: str):
        lines.append({"status": st, "text": text})
    folder = Path(spec.get("folder") or "/nonexistent")
    pick = spec.get("pick") or {}
    rows = spec.get("rows") or []
    if not folder.is_dir():
        add("fail", "Choose the folder with your files first (or try the example).")
        return {"ok": False, "lines": lines}
    counts = _within(folder, pick.get("counts_file", ""))
    junc = _within(folder, pick.get("junction_counts_file", ""))
    if not counts and not junc and not any(r.get("bam") for r in rows):
        add("fail", "No gene counts table, junction counts or BAM files: the analysis needs at least one of them.")
    ids = [r["sample_id"] for r in rows]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        add("fail", f"Each sample needs its own ID; repeated: {', '.join(dup[:5])}.")
    pro = [r["sample_id"] for r in rows if r.get("role") in ("proband", "affected")]
    if not pro:
        add("fail", "Say which sample is the patient (proband): tell PoleStarAI, or set the role in the table.")
    else:
        add("pass", f"Patient{'s' if len(pro) > 1 else ''}: {', '.join(pro[:8])}{' …' if len(pro) > 8 else ''}.")
    fam = {}
    for r in rows:
        if r.get("family_id"):
            fam.setdefault(r["family_id"], []).append(r)
    if fam:
        add("pass", "Families: " + "; ".join(f"{f}: " + ", ".join(f"{x['sample_id']} ({x['role']})" for x in m) for f, m in list(fam.items())[:5]) + ".")
    minc = int(spec.get("min_cohort") or 30)
    for label, p in (("expression", counts), ("splicing", junc)):
        if not p:
            continue
        n = len(set(_header_samples(p)) & set(ids))
        if n < minc:
            add("warn", f"{n} samples for {label} outliers: at least {minc} are needed to learn what is normal, so {label} outliers will not "
                        "be called. Add more samples of the same tissue and protocol (public ones such as GTEx can serve).")
        elif n < 50:
            add("pass", f"{n} samples for {label} outliers (enough; 50 or more give more reliable calls).")
        else:
            add("pass", f"{n} samples for {label} outliers.")
    if pick.get("gtf_file"):
        add("pass", "Gene annotation (GTF): gene lengths, names and positions are used.")
    else:
        add("warn", "No GTF: genes are filtered by read counts, and variants cannot be placed near genes.")
    mae = [r["sample_id"] for r in rows if r.get("role") in ("proband", "affected") and r.get("allele_counts")]
    vcf = [r["sample_id"] for r in rows if r.get("role") in ("proband", "affected") and r.get("vcf")]
    if mae:
        add("pass", f"Allele counts for {', '.join(mae[:5])}: genes expressed from one copy only are looked for.")
    if vcf:
        add("pass", f"Genome variants (VCF) for {', '.join(vcf[:5])}: rare variants near each candidate gene are listed.")
    elif pro:
        add("warn", "No VCF for the patient: candidate genes are ranked on the RNA alone.")
    for r in rows:
        for k in ("allele_counts", "vcf", "bam"):
            if r.get(k) and not _within(folder, r[k]):
                add("fail", f"{k} file of {r['sample_id']} not found in the folder: {r[k]}.")
    genes = spec.get("candidate_genes") or []
    if genes:
        add("pass", f"Gene panel: {', '.join(genes[:12])}{' …' if len(genes) > 12 else ''} (always listed and marked).")
    return {"ok": not any(l["status"] == "fail" for l in lines), "lines": lines}


# ---- Jobs -----------------------------------------------------------------------------------------------------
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


class RareManager:
    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rare")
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
            raise RareError(" ".join(l["text"] for l in chk["lines"] if l["status"] == "fail"))
        folder = Path(spec["folder"]).resolve()
        pick = spec.get("pick") or {}
        job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        d = root() / "jobs" / job_id
        d.mkdir(parents=True)
        rows = spec["rows"]
        with open(d / "samples.tsv", "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            w.writerow(["sample_id", "role", "family_id", "sex", "allele_counts", "vcf", "bam"])
            for r in rows:
                w.writerow([r["sample_id"], r.get("role") or "control", _clean_id(r.get("family_id")), r.get("sex") or ""] +
                           [str(_within(folder, r.get(k) or "") or "") for k in ("allele_counts", "vcf", "bam")])
        cfg = {"run_name": _clean_id(spec.get("title")) or "rare", "sample_sheet": str(d / "samples.tsv")}
        for k in ("counts_file", "gtf_file", "junction_counts_file", "site_counts_file"):
            p = _within(folder, pick.get(k, ""))
            if p:
                cfg[k] = str(p)
        genes = [g for g in (spec.get("candidate_genes") or []) if GENE_OK.match(str(g))]
        if genes:
            cfg["candidate_genes"] = genes
        if spec.get("min_cohort"):
            cfg["min_cohort"] = int(spec["min_cohort"])
        import yaml
        (d / "rare.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
        pro = [r["sample_id"] for r in rows if r.get("role") in ("proband", "affected")]
        job = {"id": job_id, "kind": "rare", "status": "queued", "created": _now(), "started": None, "finished": None, "error": None,
               "title": (spec.get("title") or f"{', '.join(pro[:3])} against {len(rows) - len(pro)} samples").strip()[:80],
               "description": spec.get("description") or "", "folder": str(folder), "folder_label": spec.get("folder_label"),
               "probands": pro, "n_samples": len(rows), "candidate_genes": genes, "transcript": spec.get("transcript") or [],
               "codebank": codebank.version_info()}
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
        cmd = [r, str(codebank.path("rare", "scripts", "run_rare.R")), "--config", str(d / "rare.yaml"), "--runs_dir", str(d / "runs")]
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


rare_jobs = RareManager()


def _tail_error(p: Path) -> str:
    if not p.exists():
        return "The analysis stopped before writing a log."
    lines = p.read_text(errors="replace").splitlines()
    bad = [l for l in lines if "FAILED" in l or "ERROR" in l or "[fail]" in l]
    return " ".join((bad[-3:] or lines[-3:]))[:600]


def _json(p: Path) -> dict:
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def progress(d: Path, job: dict) -> list[dict]:
    """Steps from the module's console lines ('Step i/n: name ...', '  done in s s', 'FAILED')."""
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
        s = st.get(name, {}).get("status", "waiting")
        if s == "running" and job["status"] in FINAL:
            s = "failed" if job["status"] == "failed" else "waiting"
        out.append({"name": name, "text": text, "status": s, "seconds": st.get(name, {}).get("seconds")})
    return out


# ---- Results --------------------------------------------------------------------------------------------------
def _rd(job_id: str) -> Path:
    rd = run_dir(_job_dir(job_id))
    if not rd:
        raise KeyError(job_id)
    return rd


def _csv(p: Path) -> pd.DataFrame | None:
    try:
        return pd.read_csv(p, keep_default_na=False, na_values=[""], dtype={"sampleID": str, "sample_id": str, "proband": str}) if p.exists() else None
    except Exception:  # noqa: BLE001
        return None


def _r(v, d=4):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None if v is None or (isinstance(v, float) and v != v) else v
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return float(f"{f:.{d}g}")


def _rec(df: pd.DataFrame) -> list[dict]:
    return [{k: (_r(v) if isinstance(v, float) else (None if v is None or (isinstance(v, float) and v != v) else v)) for k, v in r.items()}
            for r in df.to_dict("records")]


def headline(rd: Path, job: dict) -> list[str]:
    ca = _json(rd / "R06_candidates" / "candidates_summary.json")
    out = []
    an = ca.get("analyses") or {}
    done = [x for x, k in (("expression", "expression"), ("splicing", "splicing"), ("one-copy expression", "mae")) if an.get(k)]
    if done:
        out.append("Looked for abnormal " + ", ".join(done) + ".")
    for s, v in (ca.get("per_proband") or {}).items():
        top = (v.get("top") or [])[:3]
        if not top:
            out.append(f"{s}: no gene with an RNA signal.")
            continue
        strong = [t["gene"] for t in top if (t.get("signals") or 0) >= 2]
        out.append(f"{s}: top candidates " + ", ".join(t["gene"] for t in top) + "." +
                   (f" {', '.join(strong)} {'has' if len(strong) == 1 else 'have'} two or more independent RNA signals." if strong else ""))
    return out


def overview(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = rare_jobs.load(job_id)
    out = {"job": {k: v for k, v in job.items() if k != "transcript"}, "progress": progress(d, job), "status": status(),
           "done": job["status"] in ("success", "success_with_errors")}
    rd = run_dir(d)
    if not rd:
        return out
    out["run_summary"] = _json(rd / "run_summary.json")
    out["validation"] = _json(rd / "R01_validate_inputs" / "validation_report.json")
    if out["done"]:
        out["headline"] = headline(rd, job)
        out["qc"] = _json(rd / "R02_qc_identity" / "qc_summary.json")
        out["summaries"] = {k: _json(rd / s / f) for k, s, f in (
            ("expression", "R03_expression_outliers", "expression_summary.json"), ("splicing", "R04_splicing_outliers", "splicing_summary.json"),
            ("mae", "R05_monoallelic", "mae_summary.json"), ("candidates", "R06_candidates", "candidates_summary.json"))}
        idx = _json(rd / "R07_report" / "figures_index.json")
        out["figures"] = idx if isinstance(idx, list) else []
        rep = rd / "R07_report" / "report.md"
        out["report"] = rep.read_text() if rep.exists() else ""
        m = rd / "R07_report" / "methods.md"
        out["methods"] = m.read_text() if m.exists() else ""
    return out


def candidates(job_id: str, proband: str) -> dict:
    rd = _rd(job_id)
    if proband not in rare_jobs.load(job_id).get("probands", []):
        raise KeyError(proband)
    t = _csv(rd / "R06_candidates" / proband / "candidates.csv")
    return {"rows": _rec(t) if t is not None else []}


def chart(job_id: str, name: str, proband: str) -> dict:
    """Interactive scatter specs (frontend Chart.tsx) for one proband: expression, splicing, mae."""
    rd = _rd(job_id)
    if proband not in rare_jobs.load(job_id).get("probands", []):
        raise KeyError(proband)
    import numpy as np
    if name == "expression":
        t = _csv(rd / "R03_expression_outliers" / proband / "expression.csv")
        if t is None or not len(t):
            return {"type": "message", "text": "No expression outliers were looked for in this run."}
        ab = t["aberrant"].astype(str).eq("True")
        cand = t.get("candidate_gene", pd.Series(False, index=t.index)).astype(str).eq("True")
        grp = np.where(ab & (t["zScore"] < 0), 0, np.where(ab, 1, np.where(cand, 2, 3)))
        lab = [int(i) for i in np.flatnonzero(ab.to_numpy())[:15]] + [int(i) for i in np.flatnonzero((cand & ~ab).to_numpy())[:5]]
        return {"type": "scatter", "x": [_r(v) for v in t["zScore"]], "y": [_r(-np.log10(max(float(p), 1e-300))) for p in t["pValue"]],
                "group": grp.tolist(), "label": t["gene_name"].astype(str).tolist(), "labelled": lab,
                "groups": [{"name": "outlier, too low", "color": "#0072B2"}, {"name": "outlier, too high", "color": "#D55E00"},
                           {"name": "gene panel", "color": "#009E73"}, {"name": "not an outlier", "color": "#9a9a9a"}],
                "fields": [{"name": "z score", "values": [_r(v) for v in t["zScore"]]}, {"name": "FDR", "values": [_r(v) for v in t["padjust"]]},
                           {"name": "fold change (log2)", "values": [_r(v) for v in t["l2fc"]]},
                           {"name": "reads", "values": [_r(v) for v in t["rawcounts"]]}],
                "xLabel": "z score (negative = lower than expected)", "yLabel": "−log10 P", "vLines": [0]}
    if name == "splicing":
        t = _csv(rd / "R04_splicing_outliers" / proband / "splicing.csv")
        if t is None or not len(t):
            return {"type": "message", "text": "No splicing outliers were looked for in this run."}
        out_j = t["outlier_junction"].astype(str).eq("True")
        grp = np.where(out_j, 0, 1)
        order = np.argsort(t["pValue"].to_numpy())
        lab = [int(i) for i in order[:8]]
        return {"type": "scatter", "x": [_r(v) for v in t["deltaPsi"]], "y": [_r(-np.log10(max(float(p), 1e-300))) for p in t["pValue"]],
                "group": grp.tolist(), "label": t["gene_name"].fillna(t["intron"]).astype(str).tolist(), "labelled": lab,
                "groups": [{"name": "splicing outlier", "color": "#D55E00"}, {"name": "not an outlier", "color": "#9a9a9a"}],
                "fields": [{"name": "intron", "values": t["intron"].astype(str).tolist()},
                           {"name": "change in Jaccard index", "values": [_r(v) for v in t["deltaPsi"]]},
                           {"name": "FDR", "values": [_r(v) for v in t["padjust"]]}, {"name": "reads", "values": [_r(v) for v in t["counts"]]}],
                "xLabel": "Change in Intron Jaccard Index (patient minus expected)", "yLabel": "−log10 P", "vLines": [0]}
    if name == "mae":
        t = _csv(rd / "R05_monoallelic" / proband / "mae.csv")
        if t is None or not len(t):
            return {"type": "message", "text": "No allele counts for this patient."}
        mae = t["mae"].astype(str).eq("True")
        grp = np.where(mae & (t["mae_for"] == "alternative"), 0, np.where(mae, 1, 2))
        return {"type": "scatter", "x": [_r(np.log10(max(float(v), 1))) for v in t["total_count"]], "y": [_r(v) for v in t["alt_fraction"]],
                "group": grp.tolist(), "label": t["gene_name"].fillna("").astype(str).tolist(),
                "labelled": [int(i) for i in np.flatnonzero(mae.to_numpy())[:12]],
                "groups": [{"name": "one copy only (alternative allele)", "color": "#D55E00"},
                           {"name": "one copy only (reference allele)", "color": "#0072B2"}, {"name": "both copies", "color": "#9a9a9a"}],
                "fields": [{"name": "position", "values": [f"{c}:{p}" for c, p in zip(t["chr"], t["pos"])]},
                           {"name": "reads", "values": [_r(v) for v in t["total_count"]]},
                           {"name": "alternative allele share", "values": [_r(v) for v in t["alt_fraction"]]},
                           {"name": "FDR", "values": [_r(v) for v in t["padjust"]]},
                           {"name": "one copy in cohort", "values": [_r(v) for v in t.get("cohort_mae_fraction", pd.Series(None, index=t.index))]}],
                "xLabel": "Reads over the SNV (log10)", "yLabel": "Share of reads with the alternative allele", "hLines": [0.2, 0.5, 0.8]}
    raise KeyError(name)


def qc_table(job_id: str) -> dict:
    t = _csv(_rd(job_id) / "R02_qc_identity" / "qc_samples.csv")
    return {"rows": _rec(t) if t is not None else []}


SERVABLE = {".png", ".csv", ".gz", ".md", ".json", ".txt", ".log", ".tsv"}


def safe_file(job_id: str, rel: str) -> Path:
    rd = _rd(job_id).resolve()
    p = (rd / rel).resolve()
    if rd not in p.parents or not p.is_file() or p.suffix not in SERVABLE:
        raise KeyError(rel)
    return p


def bundle(job_id: str) -> Path:
    rd = _rd(job_id)
    z = rd.parent.parent / f"rare_{job_id}.zip"
    if not z.exists() or z.stat().st_mtime < rd.stat().st_mtime:
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in rd.rglob("*"):
                if p.is_file() and p.suffix != ".rds" and "fraser_work" not in p.parts:
                    zf.write(p, p.relative_to(rd.parent))
    return z


# ---- Results chat ---------------------------------------------------------------------------------------------
CHAT_PROMPT = """You answer questions about one rare-disease RNA analysis made with the lab's code bank, for a clinician or
biologist without a computational background. 'run' says where the analysis is; if it is still running, the results are
not there yet: say so and answer from 'run'. Otherwise answer only from the results given; give numbers exactly as written
with the gene and patient they belong to. An outlier means unusual compared with this cohort: evidence to review, never a
diagnosis; genes with two or more independent RNA signals, a rare variant nearby and no similar signal in unaffected people
are the strongest leads. One-copy (mono-allelic) expression that is common in the cohort is not evidence. Suggest
confirming a candidate with an independent method (e.g. RT-PCR, Sanger sequencing). If the results do not answer the
question, say so and say which tab shows it (Overview, a patient's tab, Quality, Report, Downloads). Keep answers short
(1-5 sentences) and plain. Do not present background knowledge as a result; if you add some, say it is background."""

CHAT_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}, "maxItems": 6}},
               "required": ["answer", "files"]}


def run_info(job_id: str) -> dict:
    d = _job_dir(job_id)
    job = rare_jobs.load(job_id)
    steps = progress(d, job)
    info = {"status": job["status"], "steps": [{"step": s["text"], "status": s["status"], **({"took_s": s["seconds"]} if s.get("seconds") else {})} for s in steps]}
    if job.get("error"):
        info["error"] = job["error"]
    if job["status"] in ("queued", "running"):
        cur = next((s for s in steps if s["status"] == "running"), None)
        info["now"] = cur["text"] if cur else "starting"
        info["estimated_time"] = ("usually 5-15 minutes for a cohort of about 100 samples from count tables; counting reads from BAM "
                                  "files adds about a minute per sample")
        info["what_you_get"] = ("For each patient: a ranked list of candidate genes (abnormal expression, abnormal splicing, one-copy "
                                "expression, rare variants nearby), interactive plots, quality checks, a report and a methods paragraph.")
    return info


def chat_context(job_id: str, question: str = "") -> dict:
    job = rare_jobs.load(job_id)
    ctx = {"title": job.get("title"), "description": job.get("description"), "probands": job.get("probands"),
           "samples": job.get("n_samples"), "gene_panel": job.get("candidate_genes"), "run": run_info(job_id)}
    if job["status"] not in ("success", "success_with_errors"):
        return ctx
    rd = _rd(job_id)
    ctx["headline"] = headline(rd, job)
    ctx["qc_flags"] = _json(rd / "R02_qc_identity" / "qc_summary.json")
    words = {w.upper() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{1,15}", question)}
    per = {}
    for s in job.get("probands") or []:
        t = _csv(rd / "R06_candidates" / s / "candidates.csv")
        rec = {"candidates": []}
        if t is not None:
            keep = ["rank", "gene", "expression", "splicing", "mae", "n_rna_signals", "candidate_panel", "rare_variants", "variant_list",
                    "same_outlier_in_family", "same_outlier_in_cohort"]
            rec["candidates"] = _rec(t[[c for c in keep if c in t.columns]].head(15))
        e = _csv(rd / "R03_expression_outliers" / s / "expression.csv")
        if e is not None and words:
            hit = e[e["gene_name"].astype(str).str.upper().isin(words)]
            if len(hit):
                rec["asked_expression"] = _rec(hit[["gene_name", "zScore", "padjust", "aberrant", "rawcounts"]].head(10))
        sp = _csv(rd / "R04_splicing_outliers" / s / "splicing.csv")
        if sp is not None and words:
            hit = sp[sp["gene_name"].astype(str).str.upper().isin(words)]
            if len(hit):
                rec["asked_splicing"] = _rec(hit[["gene_name", "intron", "deltaPsi", "padjust", "counts"]].head(10))
        per[s] = rec
    ctx["patients"] = per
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
