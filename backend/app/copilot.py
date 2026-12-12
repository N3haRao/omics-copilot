"""The chat panel docked on every page ("Copilot").

The panel talks to whichever assistant fits the page: the setup assistants on setup pages, the results chats on an
analysis's page, and on every other page the site guide here, which explains the site and offers buttons that open
the right page or example. The user chooses the model: the open-weight model on this computer (Ollama) or Claude
(Anthropic API, with a key saved in Settings).

The bulk RNA-seq results chat with the open-weight model (or Claude in its quick, no-code mode) is also here: it
answers from the run's own result files, and the code bank's sample checks are the only source of sample findings.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import results, singlecell
from .jobs import jobs
from .llm.base import LLMClient

MODELS = ("ollama", "claude")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def llm_for(model: str | None) -> LLMClient:
    """The structured-answer client for the model the user chose in the panel."""
    if model == "claude":
        from .llm.claude_json import ClaudeJSON
        return ClaudeJSON()
    from .llm.factory import executor_llm
    return executor_llm()


def status() -> dict:
    """Which models the panel can offer (no model is called; Ollama is asked whether it is running)."""
    from .chat.model import configured
    from .llm.factory import executor_llm
    try:
        o = executor_llm().status()
    except Exception as e:  # noqa: BLE001
        o = {"available": False, "model": "ollama", "detail": str(e)}
    c = configured()
    return {"ollama": {"available": bool(o.get("available")), "model": str(o.get("model", "")).removeprefix("ollama:"),
                       "detail": o.get("detail", "")},
            "claude": {"available": bool(c.get("configured")), "model": c.get("model", ""),
                       "detail": "ready" if c.get("configured") else "Add your Claude API key in Settings to use Claude."}}


# ---- The site guide ------------------------------------------------------------------------------------------
GUIDE_PROMPT = """You are the guide of Omics Copilot, a website where biologists with no coding experience analyse sequencing
data. The analyses themselves are the lab's tested code bank; assistants set them up and explain them, they never change
the methods. Answer in plain, friendly language, in 1-4 short sentences, and say what to click. Offer up to 3 buttons
from the allowed actions when one helps (open a page, try an example, open an analysis). Do not invent features,
numbers or results; if you do not know, say where to look. Never claim to have run anything yourself.

What the site has:
- Home (/): choose the kind of data. Bulk RNA-seq and single-cell RNA-seq are available; CUT&RUN/CUT&Tag and ATAC-seq
  are coming, each with its own code bank.
- Bulk RNA-seq (/bulk): describe the experiment and upload a counts table and a sample table, or try an example
  (airway: dexamethasone vs control in airway smooth-muscle cells; pasilla: fly knockdown; gse60450: mouse mammary gland),
  or import a public dataset from GEO by its GSE number, or start from FASTQ files on the server (/fastq). A setup
  assistant proposes the comparison; you approve; the analysis (QC, PCA, DESeq2, pathways, report) runs in a few minutes.
  Finished runs also get splicing (rMATS, SUPPA2, MAJIQ) and isoform analyses, IGV and sashimi plots.
- Single-cell RNA-seq (/sc): choose 10x folders (one per sample) on the server or a Seurat .rds, describe the
  experiment, check the setup, start. Results: cell QC, doublets, clusters and UMAP, cell types (SingleR), composition,
  pseudobulk DESeq2 per cell type.
- My analyses (/runs): every bulk and single-cell analysis. Compare studies (/compare): do two to eight studies agree?
- Settings (/settings): add a Claude API key to use Claude in this chat.
- On an analysis's page, this chat answers questions about its results; figures are interactive (hover, zoom, labels).
"""

GUIDE_SCHEMA_BASE = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "actions": {"type": "array", "maxItems": 3, "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "action": {"type": "string"}}, "required": ["label", "action"]}},
    },
    "required": ["answer", "actions"],
}

PAGES = {"/": "Home", "/bulk": "Bulk RNA-seq", "/sc": "Single-cell RNA-seq", "/runs": "My analyses",
         "/compare": "Compare studies", "/fastq": "Start from FASTQ files", "/settings": "Settings"}


def allowed_actions() -> dict[str, str]:
    """action id -> what it does (the only actions the guide may offer)."""
    out = {f"open:{p}": f"open {t}" for p, t in PAGES.items()}
    from . import codebank
    try:
        for ex in codebank.examples():
            if ex.get("available"):
                out[f"example:{ex['name']}"] = f"start the {ex['name']} example"
    except Exception:  # noqa: BLE001
        pass
    for j in jobs.all_jobs()[:6]:
        s = j.get("settings") or {}
        out[f"open:/runs/{j['id']}"] = f"open the bulk analysis {s.get('test_level')} vs {s.get('reference_level')} ({j.get('status')})"
    for j in singlecell.sc_jobs.all()[:6]:
        out[f"open:/sc/{j['id']}"] = f"open the single-cell analysis {j.get('title')} ({j.get('status')})"
    return out


def guide(message: str, history: list[dict], page: str, model: str | None, llm=None) -> dict:
    acts = allowed_actions()
    schema = json.loads(json.dumps(GUIDE_SCHEMA_BASE))
    schema["properties"]["actions"]["items"]["properties"]["action"]["enum"] = list(acts)
    llm = llm or llm_for(model)
    user = json.dumps({"page": page, "allowed_actions": acts,
                       "earlier": [{"from": m.get("role"), "text": str(m.get("text", ""))[:400]} for m in history[-6:]],
                       "message": message})
    try:
        a = llm.chat_json(GUIDE_PROMPT, user, schema, max_tokens=500)
    except Exception as e:  # noqa: BLE001
        return {"text": f"The assistant is not available right now ({e}). You can still use every page from the menu at the top.",
                "actions": [], "model": None}
    answer = singlecell.dedupe_answer(str(a.get("answer") or "").strip()) or "Sorry, I have no answer for that."
    actions = [{"label": str(x.get("label") or acts[x["action"]])[:60], "action": x["action"]}
               for x in a.get("actions") or [] if isinstance(x, dict) and x.get("action") in acts][:3]
    return {"text": answer, "actions": actions, "model": getattr(llm, "name", None)}


# ---- Bulk RNA-seq results chat (structured answers, either model) ---------------------------------------------
BULK_PROMPT = """You answer questions about one finished bulk RNA-seq analysis made with the lab's code bank (DESeq2).
Answer only from the results given; give numbers exactly as written there, with the gene or pathway they belong to.
Use 'gene_lookup' for genes asked about, 'top_up'/'top_down' for the strongest genes and 'pathways' for gene sets.
A gene counts as significant only by the run's significance rule. Say which part of the results you used in 'files'.
Findings about samples (outliers, mislabels, poor quality) come only from 'sample_flags', the code bank's checks: you
may explain them but never add your own. If the results do not answer the question, say so and say which tab of the
page shows it (Quality control, Samples (PCA), Differential expression, Heatmap, Pathways, Splicing & isoforms).
Keep answers short (1-5 sentences) and plain. Do not use your own knowledge as if it were a result; if you add
background from the literature, say so."""

BULK_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"},
                                                "files": {"type": "array", "items": {"type": "string"}, "maxItems": 6}},
               "required": ["answer", "files"]}


def _genes_in(question: str, known: set[str]) -> list[str]:
    words = set(re.findall(r"[A-Za-z][A-Za-z0-9.\-]{1,20}", question))
    lower = {k.lower(): k for k in known}
    return [lower[w.lower()] for w in words if w.lower() in lower][:8]


def bulk_context(job_id: str, question: str) -> dict:
    rd = _run_dir(job_id)
    ov = results.overview(rd)
    s = ov.get("summary") or {}
    rp = ov.get("resolved_params") or {}
    from .agents.claims import SampleFlags
    sf = SampleFlags.from_run(rd)
    ctx = {
        "comparison": s.get("comparison"), "design": s.get("design_formula"), "significance_rule": s.get("significance_rule"),
        "sign_convention": (ov.get("de") or {}).get("sign_convention"),
        "samples": s.get("n_samples"), "group_sizes": s.get("group_sizes"), "genes_tested": s.get("n_genes_tested"),
        "significant": s.get("n_significant"), "up": s.get("n_up"), "down": s.get("n_down"),
        "top_up": [{k: g.get(k) for k in ("gene_symbol", "gene_id", "log2FoldChange", "padj")} for g in (s.get("top_up") or [])[:10]],
        "top_down": [{k: g.get(k) for k in ("gene_symbol", "gene_id", "log2FoldChange", "padj")} for g in (s.get("top_down") or [])[:10]],
        "pca_percent_variance": s.get("pca_percent_variance"),
        "warnings": s.get("warnings"),
        "sample_flags": sf.what_code_bank_says(),
        "settings": {k: rp.get(k) for k in ("condition", "reference_level", "test_level", "covariates", "organism", "padj_cutoff", "log2fc_cutoff")},
    }
    enr = ov.get("enrichment") or {}
    pw = []
    test, ref = rp.get("test_level", "test"), rp.get("reference_level", "reference")
    for coll, c in (enr.get("collections") or {}).items() if isinstance(enr.get("collections"), dict) else []:
        lists = [(f"GSEA: higher in {test}", (c.get("gsea") or {}).get("top_higher_in_test")),
                 (f"GSEA: higher in {ref}", (c.get("gsea") or {}).get("top_higher_in_reference")),
                 (f"over-represented among genes up in {test}", (c.get("ora_up") or {}).get("top") if isinstance(c.get("ora_up"), dict) else None),
                 (f"over-represented among genes down in {test}", (c.get("ora_down") or {}).get("top") if isinstance(c.get("ora_down"), dict) else None)]
        for label, rows in lists:
            if isinstance(rows, dict):                       # R wrote a table column-wise
                keys = list(rows)
                rows = [dict(zip(keys, vals)) for vals in zip(*[v if isinstance(v, list) else [v] for v in rows.values()])]
            for r in (rows or [])[:5]:
                if isinstance(r, dict):
                    pw.append({"collection": coll, "list": label, **{kk: r.get(kk) for kk in ("pathway", "NES", "padj", "n_overlap") if kk in r}})
    ctx["pathways"] = pw[:30] if pw else (enr.get("reason") or enr.get("status") or "not run")
    names = results.gene_names(rd)
    lookup = {}
    for g in _genes_in(question, names):
        t = results.de_table(rd, search=g, direction="all", page_size=3)
        for r in t["rows"][:1]:
            lookup[g] = {k: r.get(k) for k in ("gene_symbol", "gene_id", "log2FoldChange", "padj", "baseMean", "direction", "significant")}
    if lookup:
        ctx["gene_lookup"] = lookup
    return ctx


def _run_dir(job_id: str) -> Path:
    d = jobs.run_dir(job_id)
    if not d or not d.exists():
        raise KeyError(job_id)
    return d


def _bulk_path(job_id: str) -> Path:
    d = jobs.job_dir(job_id) / "copilot"
    d.mkdir(parents=True, exist_ok=True)
    return d / "chat.json"


def bulk_transcript(job_id: str) -> list:
    p = _bulk_path(job_id)
    return json.loads(p.read_text()) if p.exists() else []


def bulk_chat(job_id: str, question: str, model: str | None, llm=None) -> dict:
    path = _bulk_path(job_id)
    transcript = bulk_transcript(job_id)
    transcript.append({"role": "user", "text": question, "at": _now()})
    llm = llm or llm_for(model)
    ctx = bulk_context(job_id, question)
    history = [{"from": m["role"], "text": m["text"][:400]} for m in transcript[-5:-1] if m["role"] in ("user", "assistant")]
    answer = ""
    try:
        a = llm.chat_json(BULK_PROMPT, json.dumps({"results": ctx, "earlier": history, "question": question}, default=str),
                          BULK_SCHEMA, max_tokens=700)
        answer = singlecell.dedupe_answer(str(a.get("answer") or "").strip())
        transcript.append({"role": "assistant", "text": answer, "files": [str(f) for f in a.get("files") or []][:6],
                           "model": getattr(llm, "name", "assistant"), "at": _now()})
    except Exception as e:  # noqa: BLE001
        transcript.append({"role": "assistant", "text": f"The assistant is not available ({e}). The results are in the tabs.",
                           "files": [], "at": _now()})
    if answer:
        from .agents.claims import SampleFlags, note, unsupported
        sf = SampleFlags.from_run(_run_dir(job_id))
        found = unsupported(answer, sf)
        if found:
            transcript.append({"role": "guardrail", "text": note(found, sf), "at": _now()})
    path.write_text(json.dumps(transcript, indent=1))
    return {"transcript": transcript}


def reset_bulk(job_id: str) -> dict:
    _bulk_path(job_id).unlink(missing_ok=True)
    return {"transcript": []}
