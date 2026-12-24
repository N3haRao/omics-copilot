"""The chat panel docked on every page ("PoleStarAI").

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
GUIDE_PROMPT = """You are PoleStarAI, the assistant on the PoleStarAI website, where biologists with no coding experience
analyse their data by talking to you. The analyses themselves are the lab's tested code banks; you set them up and
explain them, you never change the methods. Answer in plain, friendly language, in 1-4 short sentences, and say what
to click. Offer up to 3 buttons from the allowed actions when one helps (open a page, try an example, open an analysis).
Do not invent features, numbers or results; if you do not know, say where to look. Never claim to have run anything.

What the site has:
- Home (/): choose the kind of data. Available: bulk RNA-seq, single-cell RNA-seq, spatial lipidomics. Coming:
  CUT&RUN/CUT&Tag and ATAC-seq, each with its own code bank.
- Bulk RNA-seq (/bulk): describe the experiment and upload a counts table and a sample table, or try an example
  (airway: dexamethasone vs control in airway smooth-muscle cells; pasilla: fly knockdown; gse60450: mouse mammary gland),
  or import a public dataset from GEO by its GSE number, or start from FASTQ files on the server (/fastq). The setup
  assistant proposes the comparison; you approve; the analysis (QC, PCA, DESeq2, pathways, report) runs in minutes.
  Finished runs also get splicing (rMATS, SUPPA2, MAJIQ) and isoform analyses, IGV and sashimi plots.
- Single-cell RNA-seq (/sc): 10x folders (one per sample) on the server or a Seurat .rds; describe the experiment, check,
  start. Results: cell QC, doublets, clusters and UMAP, cell types (SingleR), composition, pseudobulk DESeq2 per cell type.
- Spatial lipidomics (/msi): imaging mass spectrometry (MALDI, imzML files in a folder on the server) of tissue sections.
  Describe which section is which sample and group in the chat; the analysis finds the sections, names the lipids, finds
  tissue regions (for mouse brain: the Allen brain atlas regions, automatically) and compares the groups with each
  section as one sample. Results: what changed (interactive volcano and table), ion images, region maps, lipid classes,
  publication figures (PNG and PDF) and an Excel workbook. There is a mouse brain example.
- Rare disease (/rare): one patient's RNA (or several patients and relatives) against a reference cohort of other people's
  RNA of the same tissue and protocol (ideally 50 or more samples): genes expressed far too low or too high (OUTRIDER),
  abnormal splicing (FRASER 2), genes expressed from one copy only, and a ranked list of candidate genes per patient with
  the rare variants nearby (from a VCF). Files in a folder on the server; say in the chat who is the patient, the family
  and the suspected genes. An outlier is evidence to review, not a diagnosis. There is an example (three patients against
  a 119-sample fibroblast cohort).
- DNA methylation (/wgbs): whole-genome bisulfite sequencing, from reads (FASTQ, aligned with Bismark) or existing
  methylation calls (Bismark cytosine reports or .cov, allc files from GEO). Say in the chat which samples are in which
  group. Results: methylation levels per sample in each context (mCG, mCA, mCT, mCC), line plots of mCG and mCA across
  genes (upstream, gene body, downstream), a PCA of the samples, differentially methylated regions between two groups
  (DSS) with the genes near them, genes whose gene-body mCA differs, quality checks (bisulfite conversion, coverage), a
  report and methods. There is an example (simulated reads with known answers).
- Comparing studies: there is no separate page in the menu; ask in this chat, e.g. "compare my airway study with the
  GEO one" or "do my two latest studies agree?", and a button starts the comparison. Earlier comparisons are listed
  under My analyses. To compare with a published table, the comparison page (/compare) takes an upload.
- My analyses (/runs): every analysis and comparison. Settings (/settings): add a Claude API key to use Claude here.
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

PAGES = {"/": "Home", "/bulk": "Bulk RNA-seq", "/sc": "Single-cell RNA-seq", "/msi": "Spatial lipidomics", "/rare": "Rare disease (RNA)", "/wgbs": "DNA methylation (WGBS)",
         "/runs": "My analyses", "/compare": "Compare with a published table", "/fastq": "Start from FASTQ files",
         "/settings": "Settings"}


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
    from . import msi
    for j in msi.msi_jobs.all()[:6]:
        out[f"open:/msi/{j['id']}"] = f"open the spatial lipidomics analysis {j.get('title')} ({j.get('status')})"
    from . import rare
    for j in rare.rare_jobs.all()[:6]:
        out[f"open:/rare/{j['id']}"] = f"open the rare-disease analysis {j.get('title')} ({j.get('status')})"
    from . import wgbs
    for j in wgbs.wgbs_jobs.all()[:6]:
        out[f"open:/wgbs/{j['id']}"] = f"open the DNA methylation analysis {j.get('title')} ({j.get('status')})"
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


# ---- Comparing studies from the chat ---------------------------------------------------------------------------
COMPARE_RE = re.compile(r"\bcompar(e|es|ed|ing|ison|isons)\b|\bagree(s|ment)?\b|\boverlap\b|\bsame genes\b", re.I)

COMPARE_PROMPT = """You help a biologist with no coding experience compare finished RNA-seq studies on PoleStarAI. A comparison
asks whether two to eight studies agree: fold-change correlation, overlap of significant genes, a rank-rank map and
pathway agreement. Read the request and the list of finished analyses (and earlier comparisons), then:
- 'start': the request names (or clearly means) two or more of the finished analyses: list their ids in 'runs'. When the
  user is on an analysis's page ('current_analysis') and says "this study" or "this one", include that id.
- 'open': the user asks for an earlier comparison: put its id in 'comparison'.
- 'tables': the user wants to compare with a published table or a file of their own: they can upload it on the
  comparison page.
- 'ask': it is not clear which studies: ask which, naming the available ones in plain words.
Answer in 1-3 short, friendly sentences; never invent analyses or results."""


def compare_offer(message: str, history: list[dict], page: str, model: str | None, llm=None) -> dict:
    """The chat's answer to a request to compare studies, with a button that starts (or opens) the comparison."""
    from . import comparisons
    runs = [{"id": j["id"], "study": comparisons.default_label(j), "dataset": j.get("dataset"),
             "comparison": f"{j['settings']['test_level']} vs {j['settings']['reference_level']}", "created": j.get("created")}
            for j in jobs.all_jobs() if j.get("status") in ("success", "success_with_errors") and j.get("run_dir")]
    earlier = [{"id": c.get("id"), "title": c.get("title"), "status": c.get("status")} for c in comparisons.list_all()[:10]]
    m = re.match(r"^/runs/([^/]+)", page or "")
    current = m.group(1) if m and any(r["id"] == m.group(1) for r in runs) else None
    if not comparisons.available():
        return {"text": "Comparing studies needs the code bank's compare module (v0.5.0 or newer), which is not installed on "
                        "this server yet.", "actions": [], "model": None}
    if len(runs) < 2 and not earlier:
        return {"text": "To compare studies you need at least two finished bulk RNA-seq analyses. Run another one first "
                        "(your own data, an example, or a GEO dataset), or compare with a published table.",
                "actions": [{"label": "Start a bulk analysis", "action": "open:/bulk"},
                            {"label": "Compare with a published table", "action": "open:/compare"}], "model": None}
    ids = [r["id"] for r in runs]
    schema = {"type": "object", "properties": {
        "answer": {"type": "string"},
        "intent": {"type": "string", "enum": ["start", "open", "tables", "ask"]},
        "runs": {"type": "array", "items": {"type": "string", "enum": ids or ["none"]}, "maxItems": 8},
        "comparison": {"type": "string", "enum": [c["id"] for c in earlier] or ["none"]},
    }, "required": ["answer", "intent", "runs"]}
    llm = llm or llm_for(model)
    user = json.dumps({"finished_analyses": runs, "earlier_comparisons": earlier, "current_analysis": current,
                       "earlier": [{"from": h.get("role"), "text": str(h.get("text", ""))[:300]} for h in history[-4:]],
                       "message": message}, default=str)
    try:
        a = llm.chat_json(COMPARE_PROMPT, user, schema, max_tokens=500)
    except Exception as e:  # noqa: BLE001
        return {"text": f"The assistant is not available right now ({e}).", "actions": [], "model": None}
    answer = singlecell.dedupe_answer(str(a.get("answer") or "").strip())
    intent = a.get("intent")
    chosen = list(dict.fromkeys(r for r in a.get("runs") or [] if r in ids))
    if current and intent == "start" and current not in chosen and len(chosen) == 1:
        chosen.insert(0, current)
    label = {r["id"]: r["study"] for r in runs}
    actions = []
    if intent == "start" and len(chosen) >= 2:
        names = [label[r] for r in chosen]
        actions.append({"label": ("Compare " + " with ".join(names) if len(names) == 2 else f"Compare these {len(names)} studies")[:80],
                        "action": "compare:" + ",".join(chosen)})
    elif intent == "open" and a.get("comparison") in {c["id"] for c in earlier}:
        actions.append({"label": "Open the comparison", "action": f"open:/compare/{a['comparison']}"})
    elif intent == "tables":
        actions.append({"label": "Upload a published table", "action": "open:/compare"})
    if intent == "start" and len(chosen) < 2 and not answer:
        answer = "Which studies would you like to compare? " + "; ".join(label[i] for i in ids[:8])
    return {"text": answer or "Which studies would you like to compare?", "actions": actions, "model": getattr(llm, "name", None)}


# ---- "Explain this figure" -----------------------------------------------------------------------------------
EXPLAIN_PROMPT = """You are PoleStarAI. A biologist with no computational background pressed "Explain" on a figure in their
analysis. Explain it in plain, friendly words: (1) what the figure shows (what each point, bar or colour is), (2) how to
read it (the axes, the colours, any lines), (3) what stands out in THIS figure, using only the names and numbers in the
summary given, never other numbers. Avoid jargon; when you must use a term (log2 fold change, q value, PCA), say in a
few words what it means. 4-7 short sentences or a few bullet points. Do not claim more than the figure shows; if
something would need a statistical test that is not shown, say where to look (the results tables or the chat)."""

EXPLAIN_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def explain_figure(title: str, caption: str, summary: str, page: str, model: str | None, llm=None) -> dict:
    llm = llm or llm_for(model)
    user = json.dumps({"figure_title": title[:200], "caption": caption[:1500], "what_the_figure_shows": summary[:4500],
                       "page": page})
    try:
        a = llm.chat_json(EXPLAIN_PROMPT, user, EXPLAIN_SCHEMA, max_tokens=700)
    except Exception as e:  # noqa: BLE001
        return {"text": f"The assistant is not available right now ({e}). The caption under the figure says what it shows.",
                "model": None}
    text = singlecell.dedupe_answer(str(a.get("answer") or "").strip())
    return {"text": text or "Sorry, I could not explain this figure.", "model": getattr(llm, "name", None)}
