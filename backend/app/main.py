"""HTTP API for the RNA-seq analysis site (Phase 1: no LLM yet).

Flow: upload (or example) -> check (step 01) -> setup -> run (steps 1-7) -> results.
"""

import json
import re
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles

from . import code_bundle, codebank, comparisons, copilot, extras, fastq, figspecs, geo, igv, msi, plots, rare, report, results, secrets_store, server_files, singlecell, uploads, wgbs
from .config import settings
from .jobs import jobs
from .chat import model as chat_model
from .agents.setup_chat import SetupChat
from .chat.agent import Conversation
from .llm import executor_llm
from .params import ADVANCED_PARAMS, AnalysisSettings, manifest_params, validate


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    jobs.recover()
    extras.extras.recover(settings.jobs_dir)
    comparisons.base_dir().mkdir(parents=True, exist_ok=True)
    comparisons.comparisons.recover()
    fastq.jobs_root().mkdir(parents=True, exist_ok=True)
    fastq.fastq_jobs.recover()
    singlecell.root().mkdir(parents=True, exist_ok=True)
    singlecell.sc_jobs.recover()
    (msi.root() / "jobs").mkdir(parents=True, exist_ok=True)
    msi.msi_jobs.recover()
    (rare.root() / "jobs").mkdir(parents=True, exist_ok=True)
    rare.rare_jobs.recover()
    (wgbs.root() / "jobs").mkdir(parents=True, exist_ok=True)
    wgbs.wgbs_jobs.recover()
    yield


app = FastAPI(title="PoleStarAI", version="0.1.0", lifespan=lifespan)


def _not_found(what: str):
    raise HTTPException(status_code=404, detail=f"{what} not found.")


def _plot_json(request: Request, data: dict) -> Response:
    """Plot data (every gene, every cell) is large JSON that compresses ~5x. Compressed here, not with a site-wide
    middleware, so file downloads and IGV's byte-range requests are left untouched."""
    import gzip as _gzip
    body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    if "gzip" in request.headers.get("accept-encoding", "") and len(body) > 2000:
        return Response(_gzip.compress(body, 5), media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(body, media_type="application/json")


# ---- System ---------------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict:
    r_version = None
    try:
        out = subprocess.run([settings.rscript, "--version"], capture_output=True, text=True, timeout=20)
        r_version = (out.stdout or out.stderr).strip().splitlines()[0] if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        pass
    manifest_ok = codebank.path("manifest", "tools.yaml").exists()
    return {
        "ok": bool(r_version) and manifest_ok,
        "r": r_version, "rscript": settings.rscript,
        "pandoc": shutil.which("pandoc") is not None,
        "codebank": codebank.version_info() if manifest_ok else None,
        "codebank_dir": str(settings.codebank_dir),
    }


@app.get("/api/options")
def options() -> dict:
    """Allowed values for settings, from the code bank manifest."""
    specs = manifest_params()
    pick = ("organism", *ADVANCED_PARAMS)
    defaults = codebank.defaults()
    return {"parameters": {k: {**specs[k], "default": defaults.get(k, specs[k].get("default"))}
                           for k in pick if k in specs},
            "steps": codebank.steps()}


# ---- Examples and templates ---------------------------------------------------------------
@app.get("/api/examples")
def list_examples() -> list[dict]:
    return [{k: v for k, v in e.items() if k not in ("counts_file", "metadata_file")}
            for e in codebank.examples()]


@app.post("/api/examples/{name}")
def use_example(name: str) -> dict:
    try:
        rec = uploads.create_from_example(name)
    except KeyError:
        _not_found("Example")
    except uploads.UploadError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return uploads.describe(rec["id"])


@app.get("/api/templates/{kind}")
def template(kind: str):
    path = codebank.templates().get(kind)
    if not path or not path.exists():
        _not_found("Template")
    return FileResponse(path, filename=f"{kind}_template.csv", media_type="text/csv")


# ---- Import from GEO ------------------------------------------------------------------------
class GeoRequest(BaseModel):
    accession: str = Field(min_length=4, max_length=20)
    counts_option: str | None = None


@app.post("/api/geo/inspect")
def geo_inspect(body: GeoRequest) -> dict:
    """What GEO has for this series: title, summary, samples and the count tables on offer."""
    try:
        return geo.inspect(body.accession)
    except geo.GeoError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/geo/import")
def geo_import(body: GeoRequest) -> dict:
    """Download the chosen count table, build the sample table from GEO, and create an upload."""
    if not body.counts_option:
        raise HTTPException(status_code=422, detail="Choose a count table (counts_option).")
    try:
        out = geo.import_dataset(body.accession, body.counts_option)
    except geo.GeoError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except uploads.UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {**uploads.describe(out["upload_id"]), "geo": out["geo"], "description": out["description"]}


# ---- Uploads ------------------------------------------------------------------------------
@app.post("/api/uploads")
def create_upload(counts: UploadFile = File(...), metadata: UploadFile = File(...)) -> dict:
    try:
        rec = uploads.create((counts.filename or "counts.csv", counts.file),
                             (metadata.filename or "metadata.csv", metadata.file))
    except uploads.UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return uploads.describe(rec["id"])


@app.get("/api/uploads/{upload_id}")
def get_upload(upload_id: str, condition: str | None = None) -> dict:
    try:
        return uploads.describe(upload_id, condition=condition)
    except KeyError:
        _not_found("Upload")
    except uploads.UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/uploads/{upload_id}/check")
def check_upload(upload_id: str, body: AnalysisSettings) -> dict:
    s, problems = validate(body)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    try:
        return uploads.check(upload_id, s)
    except KeyError:
        _not_found("Upload")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---- Executor agent ---------------------------------------------------------------------------
@app.get("/api/agent/status")
def agent_status() -> dict:
    return executor_llm().status()


@app.post("/api/uploads/{upload_id}/agent/setup")
def agent_setup(upload_id: str, condition: str | None = None, refresh: bool = False) -> dict:
    try:
        return uploads.agent_setup(upload_id, condition, refresh=refresh)
    except KeyError:
        _not_found("Upload")
    except uploads.UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/uploads/{upload_id}/agent/explain-check")
def agent_explain_check(upload_id: str) -> dict:
    try:
        return uploads.agent_explain_check(upload_id)
    except KeyError:
        _not_found("Input check")


# ---- Setup chat (open-weight model) -------------------------------------------------------------
def _setup_chat(upload_id: str, model: str | None = None) -> SetupChat:
    try:
        return SetupChat(uploads.upload_dir(upload_id), uploads.record(upload_id),
                         llm=copilot.llm_for(model) if model == "claude" else None)
    except KeyError:
        _not_found("Upload")


class SetupMessage(BaseModel):
    text: str = Field(default="", max_length=8000)
    model: str | None = None  # "ollama" (default) or "claude", from the chat panel
    current: dict | None = None  # the setup card as the user left it


@app.get("/api/uploads/{upload_id}/setup-chat")
def get_setup_chat(upload_id: str) -> dict:
    return _setup_chat(upload_id).state()


@app.post("/api/uploads/{upload_id}/setup-chat")
def send_setup_chat(upload_id: str, body: SetupMessage) -> dict:
    """The user's message; returns the conversation with the assistant's reply and the new setup."""
    return _setup_chat(upload_id, body.model).send(body.text, body.current)


@app.delete("/api/uploads/{upload_id}/setup-chat")
def reset_setup_chat(upload_id: str) -> dict:
    chat = _setup_chat(upload_id)
    chat.path.unlink(missing_ok=True)
    return chat.state()


@app.post("/api/runs/{job_id}/agent/warnings")
def agent_run_warnings(job_id: str) -> dict:
    _job_or_404(job_id)
    try:
        return jobs.agent_warnings(job_id)
    except KeyError:
        raise HTTPException(status_code=409, detail="This run has no results yet.")


# ---- Runs ---------------------------------------------------------------------------------
def _job_or_404(job_id: str) -> dict:
    try:
        return jobs.load(job_id)
    except (KeyError, FileNotFoundError):
        _not_found("Run")


def _run_dir_or_404(job_id: str) -> Path:
    _job_or_404(job_id)
    d = jobs.run_dir(job_id)
    if not d or not d.exists():
        raise HTTPException(status_code=409, detail="This run has no results yet.")
    return d


class RunRequest(AnalysisSettings):
    upload_id: str
    setup_origin: dict | None = None


@app.post("/api/runs")
def start_run(body: RunRequest) -> dict:
    s, problems = validate(AnalysisSettings(**body.model_dump(exclude={"upload_id", "setup_origin"})))
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    try:
        uploads.record(body.upload_id)
    except KeyError:
        _not_found("Upload")
    try:
        return jobs.start(body.upload_id, s, setup_origin=body.setup_origin)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get("/api/runs")
def list_runs() -> list[dict]:
    return [{k: j.get(k) for k in ("id", "status", "created", "finished", "dataset", "settings", "error")}
            for j in jobs.all_jobs()]


@app.get("/api/runs/{job_id}")
def get_run(job_id: str) -> dict:
    job = _job_or_404(job_id)
    job = {k: v for k, v in job.items() if k != "command"}
    job["steps"] = jobs.progress(job_id)
    return job


@app.post("/api/runs/{job_id}/cancel")
def cancel_run(job_id: str) -> dict:
    _job_or_404(job_id)
    return jobs.cancel(job_id)


@app.get("/api/runs/{job_id}/results")
def run_results(job_id: str) -> dict:
    return results.overview(_run_dir_or_404(job_id))


@app.get("/api/runs/{job_id}/de")
def run_de(job_id: str, search: str = "", direction: str = "all", sort: str = "padj", order: str = "asc",
           page: int = 1, page_size: int = 50) -> dict:
    try:
        return results.de_table(_run_dir_or_404(job_id), search=search, direction=direction, sort=sort,
                                order=order, page=page, page_size=page_size)
    except KeyError:
        _not_found("Differential expression table")


def _figspec(request: Request, base: Path, rel: str) -> Response:
    """The interactive version of a code bank figure: the chart description built from the table it was drawn from.
    Callers first pass the figure through the same safe-file check as the image, so only existing figures are read."""
    return _plot_json(request, figspecs.spec(base, rel))


@app.get("/api/runs/{job_id}/figspec/{rel:path}")
def run_figspec(job_id: str, rel: str, request: Request) -> Response:
    rd = _run_dir_or_404(job_id)
    try:
        results.safe_path(rd, rel)
    except KeyError:
        _not_found("Figure")
    return _figspec(request, rd, rel)


@app.get("/api/runs/{job_id}/viz/{name}")
def run_viz(job_id: str, name: str, request: Request) -> Response:
    """New figures (not drawn by the code bank), some for a gene or gene set: ?gene=, ?genes=, ?folder=&pathway=, ?kind="""
    return _plot_json(request, figspecs.viz("bulk", _run_dir_or_404(job_id), name, dict(request.query_params)))


@app.get("/api/runs/{job_id}/plot/de")
def run_plot_de(job_id: str, request: Request) -> Response:
    try:
        return _plot_json(request, plots.bulk_de(_run_dir_or_404(job_id)))
    except KeyError:
        _not_found("Differential expression table")


@app.get("/api/runs/{job_id}/plot/pca")
def run_plot_pca(job_id: str, request: Request) -> Response:
    try:
        return _plot_json(request, plots.bulk_pca(_run_dir_or_404(job_id)))
    except KeyError:
        _not_found("PCA coordinates")


@app.get("/api/runs/{job_id}/enrichment/{collection}/{kind}")
def run_enrichment(job_id: str, collection: str, kind: str) -> dict:
    try:
        return results.enrichment_table(_run_dir_or_404(job_id), collection, kind)
    except KeyError:
        _not_found("Pathway table")


@app.get("/api/runs/{job_id}/files/{rel:path}")
def run_file(job_id: str, rel: str, download: bool = False):
    try:
        p = results.safe_path(_run_dir_or_404(job_id), rel)
    except KeyError:
        _not_found("File")
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


# ---- Report (report agent) ---------------------------------------------------------------
@app.get("/api/runs/{job_id}/report")
def report_status(job_id: str) -> dict:
    _run_dir_or_404(job_id)
    return report.status(jobs.job_dir(job_id))


@app.post("/api/runs/{job_id}/report")
def report_build(job_id: str, refresh: bool = False) -> dict:
    """Write (or rewrite, with refresh=true) the narrative and the HTML report. Takes up to a minute with the model."""
    run_dir = _run_dir_or_404(job_id)
    return report.build(jobs.load(job_id), jobs.job_dir(job_id), run_dir, refresh=refresh)


@app.get("/api/runs/{job_id}/report/html")
def report_html(job_id: str, download: bool = False):
    _run_dir_or_404(job_id)
    p = jobs.job_dir(job_id) / "report" / "report.html"
    if not p.exists():
        raise HTTPException(status_code=409, detail="Create the report first.")
    return FileResponse(p, media_type="text/html", filename=f"report_{job_id}.html" if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/runs/{job_id}/report/pdf")
def report_pdf(job_id: str):
    _run_dir_or_404(job_id)
    try:
        p = report.pdf(jobs.job_dir(job_id))
    except report.ReportError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return FileResponse(p, media_type="application/pdf", filename=f"report_{job_id}.pdf")


@app.get("/api/runs/{job_id}/report/pptx")
def report_pptx(job_id: str):
    run_dir = _run_dir_or_404(job_id)
    p = report.pptx(jobs.load(job_id), jobs.job_dir(job_id), run_dir)
    return FileResponse(p, filename=f"report_{job_id}.pptx",
                        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation")


# ---- Settings (API key) -----------------------------------------------------------------------
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _require_local_same_origin(request: Request) -> None:
    """Only this computer, and only this site's own pages, may change the key.

    Blocks requests from other machines and from other websites open in the
    same browser (which could otherwise send requests to localhost).
    """
    host = request.client.host if request.client else ""
    if host not in LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="The API key can only be changed on the computer running the site.")
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="The API key can only be changed from this site's own Settings page.")
    if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        raise HTTPException(status_code=403, detail="The API key can only be changed from this site's own Settings page.")


def _key_status() -> dict:
    st = chat_model.configured()
    return {"configured": st["configured"], "source": st.get("source"), "masked": st.get("masked"),
            "model": st["model"], "can_change": st.get("source") != "environment",
            "storage": {"keychain": "your computer's keychain", "file": "a private file in the data folder",
                        "environment": "the ANTHROPIC_API_KEY setting (.env or environment)"}.get(st.get("source") or "")}


class ApiKey(BaseModel):
    key: str = Field(min_length=1, max_length=400)


@app.get("/api/settings")
def get_settings() -> dict:
    return {"anthropic": _key_status()}


@app.put("/api/settings/anthropic-key")
def set_anthropic_key(body: ApiKey, request: Request) -> dict:
    _require_local_same_origin(request)
    key = body.key.strip()
    if secrets_store.get_key()[1] == "environment":
        raise HTTPException(status_code=409, detail="A key is set in .env / the environment and takes precedence. "
                                                    "Remove ANTHROPIC_API_KEY there to manage the key here.")
    if not secrets_store.looks_like_key(key):
        raise HTTPException(status_code=422, detail="That does not look like an Anthropic API key (it starts with sk-ant-).")
    ok, message = chat_model.verify_key(key)
    if ok is False:
        raise HTTPException(status_code=422, detail=message)
    secrets_store.save_key(key)
    return {"anthropic": _key_status(), "message": message}


@app.delete("/api/settings/anthropic-key")
def delete_anthropic_key(request: Request) -> dict:
    _require_local_same_origin(request)
    if secrets_store.get_key()[1] == "environment":
        raise HTTPException(status_code=409, detail="This key comes from .env / the environment; remove it there.")
    secrets_store.delete_key()
    return {"anthropic": _key_status()}


# ---- Chat (interpreter agent, Claude API) -------------------------------------------------------
@app.get("/api/chat/status")
def chat_status() -> dict:
    return chat_model.configured()


def _conversation(job_id: str, conv_id: str) -> Conversation:
    run_dir = _run_dir_or_404(job_id)
    try:
        return Conversation(jobs.job_dir(job_id), run_dir, jobs.load(job_id), conv_id)
    except KeyError:
        _not_found("Conversation")


@app.get("/api/runs/{job_id}/chats")
def list_chats(job_id: str) -> list[dict]:
    _run_dir_or_404(job_id)
    return Conversation.all_for(jobs.job_dir(job_id))


@app.post("/api/runs/{job_id}/chats")
def new_chat(job_id: str) -> dict:
    run_dir = _run_dir_or_404(job_id)
    conv = Conversation.create(jobs.job_dir(job_id), run_dir, jobs.load(job_id))
    return {"id": conv.id, "transcript": []}


@app.get("/api/runs/{job_id}/chats/{conv_id}")
def get_chat(job_id: str, conv_id: str) -> dict:
    conv = _conversation(job_id, conv_id)
    return {"id": conv.id, "transcript": conv.transcript()}


class ChatMessage(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@app.post("/api/runs/{job_id}/chats/{conv_id}/messages")
def send_chat(job_id: str, conv_id: str, body: ChatMessage):
    """Claude's answer as a stream of server-sent events (text pieces, tool calls, files, proposals)."""
    conv = _conversation(job_id, conv_id)

    def events():
        try:
            model = chat_model.chat_model()
            for ev in conv.send(body.text.strip(), model):
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        except Exception as e:  # never leave the browser waiting on a broken stream
            yield f"data: {json.dumps({'type': 'error', 'text': f'The assistant stopped: {e}'})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/runs/{job_id}/chats/{conv_id}/files/{rel:path}")
def chat_file(job_id: str, conv_id: str, rel: str, download: bool = False):
    conv = _conversation(job_id, conv_id)
    try:
        p = conv.workspace.resolve(rel)
    except ValueError:
        _not_found("File")
    if not p.is_file() or not (rel.startswith("outputs/") or rel.startswith("run/")):
        _not_found("File")
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


# ---- Optional analyses: splicing and isoforms ---------------------------------------------------
@app.get("/api/runs/{job_id}/extras")
def list_extras(job_id: str) -> dict:
    """The optional analyses the code bank offers on this run (from its manifest), with their forms and latest results.
    from_fastq: for a dataset made from FASTQ files on the server, which analyses can use those results directly."""
    _run_dir_or_404(job_id)
    job = jobs.load(job_id)
    fq = fastq.source_for_run(job)
    return {"available": extras.available(), "forms": {m: extras.form_spec(m, job) for m in extras.modules()},
            "analyses": extras.all_for(jobs.job_dir(job_id)),
            "from_fastq": {"job_id": fq["job_id"], "folder": fq.get("folder"),
                           "modules": fastq.extras_available(fq["job_id"], job)} if fq else None}


def _start_extra_from_fastq(job_id: str, module: str, fields: dict | None = None) -> dict:
    run_dir = _run_dir_or_404(job_id)
    job = jobs.load(job_id)
    fq = fastq.source_for_run(job)
    if not fq:
        raise HTTPException(status_code=422, detail="This analysis was not made from FASTQ files on the server.")
    files = fastq.extras_inputs(fq["job_id"], module, job)
    try:
        return extras.extras.start(module, job, jobs.job_dir(job_id), run_dir, files, {k: str(v) for k, v in (fields or {}).items()})
    finally:
        for lst in files.values():
            for _, fh in lst:
                fh.close()


class ExtraSettings(BaseModel):
    settings: dict = {}


@app.post("/api/runs/{job_id}/extras/{module}/from-fastq")
def start_extra_from_fastq(job_id: str, module: str, body: ExtraSettings | None = None) -> dict:
    """Start an analysis with the FASTQ job's files (BAMs, rMATS tables, Salmon results); body {"settings": {...}} optional."""
    if module not in extras.modules():
        raise HTTPException(status_code=404, detail=f"This code bank offers no '{module}' analysis on a run.")
    try:
        return _start_extra_from_fastq(job_id, module, body.settings if body else None)
    except (fastq.FastqError, extras.ExtraError) as e:
        raise HTTPException(status_code=422, detail=str(e))


def _auto_fastq_extras(job: dict) -> None:
    """A finished analysis of FASTQ-made counts: start every splicing / isoform analysis whose inputs and tools are on the
    server (rMATS tables, Salmon, SUPPA2, MAJIQ), with the job's results; they run one after another."""
    if job.get("status") not in ("success", "success_with_errors") or not job.get("run_dir"):
        return
    fq = fastq.source_for_run(job)
    if not fq:
        return
    done = extras.all_for(jobs.job_dir(job["id"])) or {}
    for module, info in fastq.extras_available(fq["job_id"], job).items():
        if info["available"] and info.get("auto") and module in extras.modules() and not done.get(module):
            try:
                _start_extra_from_fastq(job["id"], module)
            except Exception:  # noqa: BLE001 - the user can start it from the tab
                pass


jobs.on_finished.append(_auto_fastq_extras)


@app.post("/api/runs/{job_id}/extras/{module}")
async def start_extra(job_id: str, module: str, request: Request) -> dict:
    """Start an optional analysis. Multipart form: one file field per manifest input (by its name), plus the form settings.
    Files already on the server: a field "server:<input name>" per choice, valued "<root>:<path>" (see server_files)."""
    run_dir = _run_dir_or_404(job_id)
    if module not in extras.modules():
        raise HTTPException(status_code=404, detail=f"This code bank offers no '{module}' analysis on a run.")
    form = await request.form()
    files: dict[str, list] = {}
    fields: dict[str, str] = {}
    picks: dict[str, list[str]] = {}
    for key, value in form.multi_items():
        if hasattr(value, "filename") and hasattr(value, "file"):
            if value.filename:
                files.setdefault(key, []).append((value.filename, value.file))
        elif key.startswith("server:"):
            picks.setdefault(key[len("server:"):], []).append(str(value))
        else:
            fields[key] = str(value)
    try:
        for name, ups in extras.server_uploads(module, picks).items():
            files.setdefault(name, []).extend(ups)
        return extras.extras.start(module, jobs.load(job_id), jobs.job_dir(job_id), run_dir, files, fields)
    except extras.ExtraError as e:
        raise HTTPException(status_code=422, detail=str(e))


# ---- IGV: the reads behind the splicing results -------------------------------------------------
class IgvBams(BaseModel):
    picks: list[str]


def _igv(job_id: str):
    run_dir = _run_dir_or_404(job_id)
    return jobs.load(job_id), jobs.job_dir(job_id), run_dir


@app.get("/api/runs/{job_id}/igv")
def igv_config(job_id: str) -> dict:
    """Genome, groups and BAM tracks for the IGV page (starts building the genome index the first time)."""
    job, jd, rd = _igv(job_id)
    try:
        return igv.view_config(job, jd, rd)
    except igv.IgvError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/runs/{job_id}/igv/bams")
def igv_choose_bams(job_id: str, body: IgvBams) -> dict:
    job, jd, rd = _igv(job_id)
    try:
        return igv.choose_bams(job, jd, rd, body.picks)
    except igv.IgvError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get("/api/runs/{job_id}/igv/file/{key}")
def igv_file(job_id: str, key: str):
    """A BAM, .bai, FASTA or .fai registered for this run; range requests supported (igv.js reads pieces)."""
    _, jd, _ = _igv(job_id)
    try:
        p = igv.served_file(jd, key)
    except KeyError:
        _not_found("File")
    if not p.is_file():
        _not_found("File")
    return FileResponse(p, media_type="application/octet-stream")


@app.get("/api/runs/{job_id}/igv/junctions")
def igv_junctions(job_id: str, group: str, chr: str, start: float, end: float, min_reads: int = 2) -> list[dict]:
    job, jd, rd = _igv(job_id)
    return igv.junctions(job, jd, rd, group, chr, max(0, int(start)), int(end) + 1, min_reads)


@app.get("/api/runs/{job_id}/igv/sashimi.{fmt}")
def igv_sashimi(job_id: str, fmt: str, locus: str, mode: str = "sample", min_reads: int = 5, event: str | None = None,
                title: str | None = None, download: bool = False):
    """A sashimi plot of the region (svg, png or pdf), from the BAMs' coverage and STAR's junction counts."""
    job, jd, rd = _igv(job_id)
    try:
        data = igv.sashimi(job, jd, rd, locus, mode if mode in ("sample", "group") else "sample", max(1, min_reads), fmt, event,
                           (title or "")[:120] or None)
    except igv.IgvError as e:
        raise HTTPException(status_code=422, detail=str(e))
    media = {"svg": "image/svg+xml", "png": "image/png", "pdf": "application/pdf"}[fmt]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"sashimi_{title or locus}")[:80] + f".{fmt}"
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'{"attachment" if download else "inline"}; filename="{name}"'})


@app.get("/api/igv/{species}/features")
def igv_features(species: str, chr: str, start: float, end: float) -> list[dict]:
    try:
        return igv.features(species, chr, max(0, int(start)), int(end) + 1)
    except igv.IgvError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/api/server-files")
def server_file_list(root: str | None = None, path: str = "", accept: str = "") -> dict:
    """Browse the server folders the site may read (data/incoming, the FASTQ jobs, the references, SERVER_FILE_ROOTS)."""
    try:
        return server_files.browse(root, path, [a for a in accept.split(",") if a.strip()])
    except server_files.PickError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _extra_dir(job_id: str, module: str) -> Path:
    _run_dir_or_404(job_id)
    try:
        d = extras.latest(jobs.job_dir(job_id), module)
    except KeyError:
        d = None
    if d is None:
        _not_found("Analysis")
    return d


@app.get("/api/runs/{job_id}/extras/{module}")
def get_extra(job_id: str, module: str) -> dict:
    return extras.overview(_extra_dir(job_id, module))


@app.get("/api/runs/{job_id}/extras/{module}/files/{rel:path}")
def extra_file(job_id: str, module: str, rel: str, download: bool = False):
    try:
        p = extras.safe_file(_extra_dir(job_id, module), rel)
    except KeyError:
        _not_found("File")
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/runs/{job_id}/extras/{module}/figspec/{rel:path}")
def extra_figspec(job_id: str, module: str, rel: str, request: Request) -> Response:
    d = _extra_dir(job_id, module)
    try:
        extras.safe_file(d, rel)
    except KeyError:
        _not_found("Figure")
    return _figspec(request, extras.run_dir_of(d), rel)


@app.get("/api/runs/{job_id}/extras/{module}/download")
def extra_download(job_id: str, module: str):
    try:
        z = extras.bundle(_extra_dir(job_id, module))
    except KeyError:
        raise HTTPException(status_code=409, detail="No results yet.")
    return FileResponse(z, filename=z.name, media_type="application/zip")


@app.get("/api/runs/{job_id}/code")
def run_code(job_id: str, include_data: bool = False):
    """All code that produced this run (code bank at its commit, settings, custom chat code) as a .zip."""
    run_dir = _run_dir_or_404(job_id)
    try:
        z = code_bundle.build(jobs.load(job_id), jobs.job_dir(job_id), run_dir, include_data=include_data)
    except code_bundle.BundleError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return FileResponse(z, filename=z.name, media_type="application/zip")


@app.get("/api/runs/{job_id}/bundle")
def run_bundle(job_id: str):
    run_dir = _run_dir_or_404(job_id)
    z = results.bundle(run_dir, jobs.job_dir(job_id))
    return FileResponse(z, filename=z.name, media_type="application/zip")


# ---- Cross-study comparison (results level, never merged counts) -------------------------------
# ---- Start from FASTQ files (on the server) ----------------------------------------------------------
class FastqSpec(BaseModel):
    folder: str
    groups: dict[str, str] = Field(default_factory=dict)
    batch: dict[str, str] = Field(default_factory=dict)
    control: str | None = None
    species: str | None = None
    steps: list[str] | None = None
    threads: int | None = None
    description: str = ""
    setup_origin: str | None = None


class FastqAssist(BaseModel):
    folder: str
    description: str = ""


def _fastq_call(fn, *a):
    try:
        return fn(*a)
    except fastq.FastqError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        _not_found("FASTQ job")


@app.get("/api/fastq/folders")
def fastq_folders() -> dict:
    return {**fastq.list_folders(), "references": fastq.references(), "steps": [{"id": i, "label": l} for i, l in fastq.STEPS],
            "required_steps": sorted(fastq.REQUIRED_STEPS), "max_threads": fastq.max_threads(), "jobs": fastq.fastq_jobs.all()[:20]}


@app.get("/api/fastq/folders/{folder}")
def fastq_folder(folder: str) -> dict:
    return _fastq_call(fastq.pair_files, folder)


@app.post("/api/fastq/assist")
def fastq_assist(body: FastqAssist) -> dict:
    return _fastq_call(fastq.assist, body.folder, body.description)


@app.post("/api/fastq/references/{species}")
def fastq_reference(species: str) -> dict:
    return _fastq_call(fastq.download_reference, species)


@app.post("/api/fastq/check")
def fastq_check(body: FastqSpec) -> dict:
    return _fastq_call(fastq.fastq_jobs.check, body.model_dump())


@app.post("/api/fastq/jobs")
def fastq_start(body: FastqSpec) -> dict:
    return _fastq_call(fastq.fastq_jobs.start, body.model_dump())


@app.get("/api/fastq/jobs/{fid}")
def fastq_job(fid: str) -> dict:
    return _fastq_call(fastq.fastq_jobs.overview, fid)


@app.post("/api/fastq/jobs/{fid}/cancel")
def fastq_cancel(fid: str) -> dict:
    return _fastq_call(fastq.fastq_jobs.cancel, fid)


@app.post("/api/fastq/jobs/{fid}/dataset")
def fastq_dataset(fid: str) -> dict:
    """The counts table and sample table become a dataset; the page then opens its setup."""
    rec = _fastq_call(fastq.fastq_jobs.to_dataset, fid)
    return uploads.describe(rec["id"])


@app.get("/api/fastq/jobs/{fid}/files/{rel:path}")
def fastq_file(fid: str, rel: str, download: bool = False):
    p = _fastq_call(fastq.fastq_jobs.file, fid, rel)
    if p.is_dir():
        buf = __import__("io").BytesIO()
        import zipfile
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.stat().st_size < 200_000_000:
                    z.write(f, f.relative_to(p.parent).as_posix())
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{p.name}.zip"'})
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/comparisons")
def list_comparisons() -> dict:
    runs = [{"id": j["id"], "label": comparisons.default_label(j), "dataset": j.get("dataset"),
             "comparison": f"{j['settings']['test_level']} vs {j['settings']['reference_level']}", "created": j["created"]}
            for j in jobs.all_jobs() if j["status"] in ("success", "success_with_errors") and j.get("run_dir")]
    return {"available": comparisons.available(), "comparisons": comparisons.list_all(), "runs": runs}


@app.post("/api/comparisons")
def start_comparison(spec: str = Form(...), files: list[UploadFile] | None = File(None)) -> dict:
    """spec: JSON {title?, studies: [{kind: "run", job_id, label?, flip?} | {kind: "table", file: <index in files>,
    label, organism?, comparison?, flip?}], padj_cutoff?, log2fc_cutoff?, compare_pathways?}"""
    try:
        body = json.loads(spec)
    except json.JSONDecodeError:
        raise HTTPException(status_code=422, detail="spec must be JSON.")
    try:
        return comparisons.comparisons.start(body, [(f.filename or "table.csv", f.file) for f in files or [] if f.filename])
    except comparisons.CompareError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _comparison_dir(cid: str) -> Path:
    try:
        return comparisons.comparison_dir(cid)
    except KeyError:
        _not_found("Comparison")


@app.get("/api/comparisons/{cid}")
def get_comparison(cid: str) -> dict:
    return comparisons.overview(_comparison_dir(cid))


@app.get("/api/comparisons/{cid}/files/{rel:path}")
def comparison_file(cid: str, rel: str, download: bool = False):
    try:
        p = comparisons.safe_file(_comparison_dir(cid), rel)
    except KeyError:
        _not_found("File")
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/comparisons/{cid}/figspec/{rel:path}")
def comparison_figspec(cid: str, rel: str, request: Request) -> Response:
    d = _comparison_dir(cid)
    try:
        comparisons.safe_file(d, rel)
    except KeyError:
        _not_found("Figure")
    return _figspec(request, comparisons.run_dir_of(d), rel)


@app.get("/api/comparisons/{cid}/download")
def comparison_download(cid: str):
    try:
        z = comparisons.results_zip(_comparison_dir(cid))
    except KeyError:
        raise HTTPException(status_code=409, detail="No results yet.")
    return FileResponse(z, filename=z.name, media_type="application/zip")


@app.get("/api/comparisons/{cid}/code")
def comparison_code(cid: str):
    try:
        z = comparisons.code_zip(_comparison_dir(cid))
    except KeyError:
        raise HTTPException(status_code=409, detail="No results yet.")
    return FileResponse(z, filename=z.name, media_type="application/zip")


@app.get("/api/comparisons/{cid}/report/html")
def comparison_report_html(cid: str, download: bool = False):
    try:
        p = comparisons.report_html(_comparison_dir(cid))
    except KeyError:
        raise HTTPException(status_code=409, detail="No results yet.")
    return FileResponse(p, filename=f"comparison_{cid}.html" if download else None, media_type="text/html",
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/comparisons/{cid}/report/pdf")
def comparison_report_pdf(cid: str):
    try:
        p = comparisons.report_pdf(_comparison_dir(cid))
    except KeyError:
        raise HTTPException(status_code=409, detail="No results yet.")
    except report.ReportError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return FileResponse(p, filename=f"comparison_{cid}.pdf", media_type="application/pdf")


# ---- Data types (the home page) ---------------------------------------------------------------------
@app.get("/api/data-types")
def data_types() -> list[dict]:
    """The kinds of data the site analyses, for the home page."""
    sc = singlecell.status()
    ms = msi.status()
    rs = rare.status()
    ws = wgbs.status()
    return [
        {"id": "bulk", "title": "Bulk RNA-seq", "status": "ready", "path": "/bulk",
         "description": "Counts tables, GEO datasets or raw FASTQ files: QC, PCA, DESeq2, pathways, splicing and isoforms, comparisons of studies.",
         "runs": len(jobs.all_jobs())},
        {"id": "scrna", "title": "Single-cell RNA-seq", "status": "ready" if sc["available"] else "not_installed", "path": "/sc",
         "description": "10x count matrices per sample: cell QC, doublets, clusters, cell types, composition and differential expression per cell type.",
         "why": sc["why"], "runs": len(singlecell.sc_jobs.all())},
        {"id": "msi", "title": "Spatial lipidomics (MALDI-MSI)", "status": "ready" if ms["available"] else "not_installed", "path": "/msi",
         "description": "Imaging mass spectrometry (imzML) of tissue sections: sections, lipid names, tissue regions (Allen atlas for mouse brain) and group comparisons.",
         "why": ms["why"], "runs": len(msi.msi_jobs.all())},
        {"id": "rare", "title": "Rare disease (RNA)", "status": "ready" if rs["available"] else "not_installed", "path": "/rare",
         "description": "One patient's RNA against a reference cohort: genes expressed abnormally, abnormal splicing, one-copy expression, ranked candidate genes with nearby variants.",
         "why": rs["why"], "runs": len(rare.rare_jobs.all())},
        {"id": "wgbs", "title": "DNA methylation (WGBS)", "status": "ready" if ws["available"] else "not_installed", "path": "/wgbs",
         "description": "Whole-genome bisulfite sequencing, from reads or methylation calls: mCG and mCA levels, line plots across genes, sample PCA and differentially methylated regions.",
         "why": ws["why"], "runs": len(wgbs.wgbs_jobs.all())},
        {"id": "cutrun", "title": "CUT&RUN / CUT&Tag", "status": "coming", "path": None,
         "description": "Chromatin profiling: alignment, peaks, differential binding. Comes with its own code bank."},
        {"id": "atac", "title": "ATAC-seq", "status": "coming", "path": None,
         "description": "Chromatin accessibility: alignment, peaks, differential accessibility, motifs. Comes with its own code bank."},
    ]


# ---- Single-cell RNA-seq ---------------------------------------------------------------------------
def _sc(fn, *a, **k):
    try:
        return fn(*a, **k)
    except singlecell.ScError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        _not_found("Single-cell analysis")


@app.get("/api/sc/status")
def sc_status() -> dict:
    return singlecell.status()


@app.post("/api/sc/uploads")
def sc_upload(file: UploadFile = File(...)) -> dict:
    return _sc(singlecell.save_upload, file.filename or "upload", file.file)


@app.post("/api/sc/inspect")
def sc_inspect(spec: dict) -> dict:
    return _sc(singlecell.inspect, spec)


class ScAssist(BaseModel):
    samples: list[dict]
    messages: list[dict] = []
    current: dict = {}
    model: str | None = None


@app.post("/api/sc/assist")
def sc_assist(body: ScAssist) -> dict:
    return singlecell.assist(body.samples, body.messages, body.current,
                             llm=copilot.llm_for(body.model) if body.model == "claude" else None)


@app.post("/api/sc/check")
def sc_check(spec: dict) -> dict:
    return _sc(singlecell.check, spec)


@app.post("/api/sc/jobs")
def sc_start(spec: dict) -> dict:
    return _sc(singlecell.sc_jobs.start, spec)


@app.get("/api/sc/jobs")
def sc_list() -> list[dict]:
    return [{k: j.get(k) for k in ("id", "title", "status", "created", "finished", "samples", "config")} for j in singlecell.sc_jobs.all()]


@app.get("/api/sc/jobs/{jid}")
def sc_get(jid: str) -> dict:
    return _sc(singlecell.overview, jid)


@app.post("/api/sc/jobs/{jid}/cancel")
def sc_cancel(jid: str) -> dict:
    return _sc(singlecell.sc_jobs.cancel, jid)


@app.get("/api/sc/jobs/{jid}/de")
def sc_de(jid: str, cell_type: str, q: str = "", significant: bool = False, limit: int = 200) -> dict:
    return _sc(singlecell.de_table, jid, cell_type, q, significant, min(max(limit, 1), 2000))


@app.get("/api/sc/jobs/{jid}/plot/umap")
def sc_plot_umap(jid: str, request: Request) -> Response:
    return _plot_json(request, _sc(plots.sc_umap, jid))


@app.get("/api/sc/jobs/{jid}/plot/de")
def sc_plot_de(jid: str, cell_type: str, request: Request) -> Response:
    return _plot_json(request, _sc(plots.sc_de, jid, cell_type))


@app.get("/api/sc/jobs/{jid}/viz/{name}")
def sc_viz(jid: str, name: str, request: Request) -> Response:
    rd = _sc(lambda j: singlecell.run_dir(singlecell._job_dir(j)) or (_ for _ in ()).throw(KeyError(j)), jid)
    return _plot_json(request, figspecs.viz("sc", rd, name, dict(request.query_params)))


@app.get("/api/sc/jobs/{jid}/figspec/{rel:path}")
def sc_figspec(jid: str, rel: str, request: Request) -> Response:
    _sc(singlecell.safe_file, jid, rel)
    return _figspec(request, singlecell.run_dir(singlecell._job_dir(jid)), rel)


@app.get("/api/sc/jobs/{jid}/files/{rel:path}")
def sc_file(jid: str, rel: str, download: bool = False):
    p = _sc(singlecell.safe_file, jid, rel)
    return FileResponse(p, filename=p.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/sc/jobs/{jid}/download")
def sc_download(jid: str):
    z = _sc(singlecell.bundle, jid)
    return FileResponse(z, filename=z.name, media_type="application/zip")


@app.get("/api/sc/jobs/{jid}/object")
def sc_object(jid: str):
    p = _sc(singlecell.seurat_object, jid)
    return FileResponse(p, filename=f"seurat_{jid}.rds", media_type="application/octet-stream")


class ScQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    model: str | None = None


@app.get("/api/sc/jobs/{jid}/chat")
def sc_chat_get(jid: str) -> dict:
    return {"transcript": _sc(singlecell.transcript, jid)}


@app.delete("/api/sc/jobs/{jid}/chat")
def sc_chat_reset(jid: str) -> dict:
    p = _sc(singlecell._job_dir, jid) / "chat.json"
    p.unlink(missing_ok=True)
    return {"transcript": []}


@app.post("/api/sc/jobs/{jid}/chat")
def sc_chat(jid: str, body: ScQuestion) -> dict:
    return _sc(singlecell.chat, jid, body.question, copilot.llm_for(body.model) if body.model == "claude" else None)


# ---- Chat panel (docked on every page) --------------------------------------------------------------
@app.get("/api/copilot/status")
def copilot_status() -> dict:
    return copilot.status()


class GuideMessage(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    page: str = Field(default="/", max_length=300)
    history: list[dict] = []
    model: str | None = None


@app.post("/api/copilot/guide")
def copilot_guide(body: GuideMessage) -> dict:
    return copilot.guide(body.message, body.history[-8:], body.page, body.model)


@app.post("/api/copilot/compare")
def copilot_compare(body: GuideMessage) -> dict:
    """A request to compare studies, from the chat on any page: an answer and a button that starts the comparison."""
    return copilot.compare_offer(body.message, body.history[-6:], body.page, body.model)


class ExplainFigure(BaseModel):
    title: str = Field(default="", max_length=300)
    caption: str = Field(default="", max_length=3000)
    summary: str = Field(min_length=1, max_length=6000)
    page: str = Field(default="/", max_length=300)
    model: str | None = None


@app.post("/api/copilot/explain")
def copilot_explain(body: ExplainFigure) -> dict:
    """The "Explain" button on a figure: a plain-language explanation from what the figure shows."""
    return copilot.explain_figure(body.title, body.caption, body.summary, body.page, body.model)


class ChatCompare(BaseModel):
    runs: list[str] = Field(min_length=2, max_length=8)
    title: str | None = None


@app.post("/api/copilot/compare/start")
def copilot_compare_start(body: ChatCompare) -> dict:
    """Start a comparison of finished analyses chosen in the chat (labels and cutoffs: the code bank's defaults)."""
    known = {j["id"]: j for j in jobs.all_jobs() if j.get("status") in ("success", "success_with_errors")}
    missing = [r for r in body.runs if r not in known]
    if missing:
        raise HTTPException(status_code=422, detail=f"Not a finished analysis: {', '.join(missing)}")
    studies = [{"kind": "run", "job_id": r, "label": comparisons.default_label(known[r])} for r in dict.fromkeys(body.runs)]
    try:
        return comparisons.comparisons.start({"title": body.title, "studies": studies}, [])
    except comparisons.CompareError as e:
        raise HTTPException(status_code=422, detail=str(e))


class RunQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    model: str | None = None


@app.get("/api/runs/{job_id}/copilot")
def run_copilot_get(job_id: str) -> dict:
    _run_dir_or_404(job_id)
    return {"transcript": copilot.bulk_transcript(job_id)}


@app.post("/api/runs/{job_id}/copilot")
def run_copilot(job_id: str, body: RunQuestion) -> dict:
    _run_dir_or_404(job_id)
    return copilot.bulk_chat(job_id, body.question.strip(), body.model)


@app.delete("/api/runs/{job_id}/copilot")
def run_copilot_reset(job_id: str) -> dict:
    _run_dir_or_404(job_id)
    return copilot.reset_bulk(job_id)


# ---- Spatial lipidomics (MALDI-MSI) --------------------------------------------------------------------------
def _ms(fn, *a, **k):
    try:
        return fn(*a, **k)
    except msi.MsiError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except server_files.PickError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        _not_found("Spatial lipidomics analysis")


@app.get("/api/msi/status")
def msi_status() -> dict:
    return msi.status()


class MsiFolder(BaseModel):
    server: str = Field(min_length=1, max_length=2000)


@app.post("/api/msi/inspect")
def msi_inspect(body: MsiFolder) -> dict:
    """A folder on the server (server_files choice '<root>:<path>'): its imzML files, modes and slides."""
    def run():
        path = server_files.resolve(body.server)
        return {"folder": str(path), "folder_label": body.server, **msi.inspect_folder(path)}
    return _ms(run)


@app.post("/api/msi/example")
def msi_example() -> dict:
    return _ms(msi.example_spec)


class MsiAssist(BaseModel):
    spec: dict
    messages: list[dict] = []
    model: str | None = None


@app.post("/api/msi/assist")
def msi_assist(body: MsiAssist) -> dict:
    return msi.assist(body.spec, body.messages, copilot.llm_for(body.model))


@app.post("/api/msi/check")
def msi_check(spec: dict) -> dict:
    return msi.check(spec)


@app.post("/api/msi/design-review")
def msi_design_review(body: MsiAssist) -> dict:
    """Facts and recommendations from code, the summary and extra-analysis ideas from the model (nothing is applied)."""
    from . import design_review
    return design_review.review("msi", body.spec, body.messages, copilot.llm_for(body.model))


@app.get("/api/msi/jobs/{jid}/ai")
def msi_ai(jid: str) -> dict:
    return _ms(msi.ai_results, jid)


@app.post("/api/msi/jobs/{jid}/ai/{aid}/run")
def msi_ai_run(jid: str, aid: str) -> dict:
    _ms(msi.start_ai, jid, aid)
    return _ms(msi.ai_results, jid)


@app.get("/api/msi/jobs/{jid}/ai/{aid}/files/{rel:path}")
def msi_ai_file(jid: str, aid: str, rel: str, download: bool = False):
    from . import ai_analyses
    _ms(msi.msi_jobs.load, jid)
    p = _ms(ai_analyses.safe_file, msi.root() / "jobs" / jid, aid, rel)
    return FileResponse(p, filename=p.name if download else None, content_disposition_type="attachment" if download else "inline")


def _msi_folder_ok(spec: dict) -> dict:
    """The folder must be the example or one the server allows (resolved again here, never trusted from the browser)."""
    if spec.get("folder") == str(msi.example_dir()):
        return spec
    token = spec.get("server")
    if not token:
        raise msi.MsiError("Choose the folder with your imzML files first.")
    spec = dict(spec, folder=str(server_files.resolve(token)))
    info = msi.inspect_folder(Path(spec["folder"]))
    known = {f["rel"]: f for f in info["files"]}
    spec["files"] = [dict(known[f["rel"]], mode=f.get("mode") or known[f["rel"]]["mode"], slide=f.get("slide") or known[f["rel"]]["slide"])
                     for f in spec.get("files") or [] if f.get("rel") in known]
    return spec


@app.post("/api/msi/jobs")
def msi_start(spec: dict) -> dict:
    return _ms(lambda: msi.msi_jobs.start(_msi_folder_ok(spec)))


@app.get("/api/msi/jobs")
def msi_list() -> list[dict]:
    return [{k: j.get(k) for k in ("id", "title", "status", "created", "finished", "modes", "rows", "species", "tissue")} for j in msi.msi_jobs.all()]


@app.get("/api/msi/jobs/{jid}")
def msi_get(jid: str) -> dict:
    return _ms(msi.overview, jid)


@app.post("/api/msi/jobs/{jid}/cancel")
def msi_cancel(jid: str) -> dict:
    return _ms(msi.msi_jobs.cancel, jid)


@app.get("/api/msi/jobs/{jid}/peaks")
def msi_peaks(jid: str, mode: str, region: str = "whole", q: str = "", only_significant: bool = False, limit: int = 500) -> dict:
    return _ms(msi.peaks_table, jid, mode, region, q, only_significant, min(max(limit, 1), 5000))


@app.get("/api/msi/jobs/{jid}/chart/{name}")
def msi_chart(jid: str, name: str, mode: str, region: str = "whole", request: Request = None):
    return _plot_json(request, {"spec": _ms(msi.chart, jid, name, mode, region)})


@app.get("/api/msi/jobs/{jid}/ions")
def msi_ions(jid: str, mode: str) -> dict:
    return _ms(msi.ion_image_index, jid, mode)


@app.get("/api/msi/jobs/{jid}/ions/{i}")
def msi_ion(jid: str, i: int, mode: str, request: Request = None):
    return _plot_json(request, _ms(msi.ion_image, jid, mode, i))


@app.get("/api/msi/jobs/{jid}/map/{kind}")
def msi_map(jid: str, kind: str, mode: str, request: Request = None):
    if kind not in ("territory", "atlas"):
        _not_found("Map")
    return _plot_json(request, _ms(msi.region_map, jid, mode, kind))


@app.get("/api/msi/jobs/{jid}/files/{rel:path}")
def msi_file(jid: str, rel: str, download: bool = False):
    p = _ms(msi.safe_file, jid, rel)
    return FileResponse(p, filename=p.name if download else None, content_disposition_type="attachment" if download else "inline")


@app.get("/api/msi/jobs/{jid}/download")
def msi_download(jid: str):
    p = _ms(msi.bundle, jid)
    return FileResponse(p, filename=f"spatial_lipidomics_{jid}.zip")


class MsiQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    model: str | None = None


@app.get("/api/msi/jobs/{jid}/chat")
def msi_chat_get(jid: str) -> dict:
    _ms(msi.msi_jobs.load, jid)
    return {"transcript": msi.transcript(jid)}


@app.post("/api/msi/jobs/{jid}/chat")
def msi_chat(jid: str, body: MsiQuestion) -> dict:
    _ms(msi.msi_jobs.load, jid)
    return msi.chat(jid, body.question.strip(), copilot.llm_for(body.model))


@app.delete("/api/msi/jobs/{jid}/chat")
def msi_chat_reset(jid: str) -> dict:
    _ms(msi.msi_jobs.load, jid)
    return msi.reset_chat(jid)


# ---- Rare disease (RNA) ------------------------------------------------------------------------------
def _rr(fn, *a, **k):
    try:
        return fn(*a, **k)
    except rare.RareError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except server_files.PickError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        _not_found("Rare-disease analysis")


@app.get("/api/rare/status")
def rare_status() -> dict:
    return rare.status()


@app.post("/api/rare/inspect")
def rare_inspect(body: MsiFolder) -> dict:
    """A folder on the server (server_files choice '<root>:<path>'): its counts, junction counts, GTF, sample sheet and per-sample files."""
    def run():
        path = server_files.resolve(body.server)
        return {"folder": str(path), "folder_label": body.server, **rare.inspect_folder(path)}
    return _rr(run)


@app.post("/api/rare/example")
def rare_example() -> dict:
    return _rr(rare.example_spec)


@app.post("/api/rare/assist")
def rare_assist(body: MsiAssist) -> dict:
    return rare.assist(body.spec, body.messages, copilot.llm_for(body.model))


@app.post("/api/rare/check")
def rare_check(spec: dict) -> dict:
    """Checked against the folder the server resolves from the picked token (the browser sends the token, not the path)."""
    try:
        spec = _rare_folder_ok(spec)
    except (rare.RareError, server_files.PickError):
        pass
    return rare.check(spec)


def _rare_folder_ok(spec: dict) -> dict:
    """The folder must be the example or one the server allows (resolved again here, never trusted from the browser)."""
    if spec.get("folder") == str(rare.example_dir()):
        return spec
    token = spec.get("server")
    if not token:
        raise rare.RareError("Choose the folder with your files first.")
    spec = dict(spec)
    spec["folder"] = str(server_files.resolve(token))
    return spec


@app.post("/api/rare/jobs")
def rare_start(spec: dict) -> dict:
    return _rr(lambda: rare.rare_jobs.start(_rare_folder_ok(spec)))


@app.get("/api/rare/jobs")
def rare_list() -> list[dict]:
    return [{k: j.get(k) for k in ("id", "title", "status", "created", "finished", "probands", "n_samples")} for j in rare.rare_jobs.all()]


@app.get("/api/rare/jobs/{jid}")
def rare_get(jid: str) -> dict:
    return _rr(rare.overview, jid)


@app.post("/api/rare/jobs/{jid}/cancel")
def rare_cancel(jid: str) -> dict:
    return _rr(rare.rare_jobs.cancel, jid)


@app.get("/api/rare/jobs/{jid}/candidates")
def rare_candidates(jid: str, proband: str) -> dict:
    return _rr(rare.candidates, jid, proband)


@app.get("/api/rare/jobs/{jid}/qc")
def rare_qc(jid: str) -> dict:
    return _rr(rare.qc_table, jid)


@app.get("/api/rare/jobs/{jid}/chart/{name}")
def rare_chart(jid: str, name: str, proband: str, request: Request = None):
    return _plot_json(request, {"spec": _rr(rare.chart, jid, name, proband)})


@app.get("/api/rare/jobs/{jid}/files/{rel:path}")
def rare_file(jid: str, rel: str, download: bool = False):
    p = _rr(rare.safe_file, jid, rel)
    return FileResponse(p, filename=p.name if download else None, content_disposition_type="attachment" if download else "inline")


@app.get("/api/rare/jobs/{jid}/download")
def rare_download(jid: str):
    p = _rr(rare.bundle, jid)
    return FileResponse(p, filename=p.name, media_type="application/zip")


@app.get("/api/rare/jobs/{jid}/chat")
def rare_chat_get(jid: str) -> dict:
    _rr(rare.rare_jobs.load, jid)
    return {"transcript": rare.transcript(jid)}


@app.post("/api/rare/jobs/{jid}/chat")
def rare_chat(jid: str, body: MsiQuestion) -> dict:
    _rr(rare.rare_jobs.load, jid)
    return rare.chat(jid, body.question.strip(), copilot.llm_for(body.model))


@app.delete("/api/rare/jobs/{jid}/chat")
def rare_chat_reset(jid: str) -> dict:
    _rr(rare.rare_jobs.load, jid)
    return rare.reset_chat(jid)


# ---- DNA methylation (WGBS) ---------------------------------------------------------------------------
def _wr(fn, *a, **k):
    try:
        return fn(*a, **k)
    except wgbs.WgbsError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except server_files.PickError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        _not_found("WGBS analysis")


@app.get("/api/wgbs/status")
def wgbs_status() -> dict:
    return wgbs.status()


@app.post("/api/wgbs/inspect")
def wgbs_inspect(body: MsiFolder) -> dict:
    """A folder on the server: its FASTQ pairs or methylation-call files, genome FASTA, GTF and sample sheet."""
    def run():
        path = server_files.resolve(body.server)
        return {"folder": str(path), "folder_label": body.server, **wgbs.inspect_folder(path)}
    return _wr(run)


@app.post("/api/wgbs/example")
def wgbs_example() -> dict:
    return _wr(wgbs.example_spec)


@app.post("/api/wgbs/assist")
def wgbs_assist(body: MsiAssist) -> dict:
    return wgbs.assist(body.spec, body.messages, copilot.llm_for(body.model))


@app.post("/api/wgbs/check")
def wgbs_check(spec: dict) -> dict:
    """Checked against the folder the server resolves from the picked token (the browser sends the token, not the path)."""
    try:
        spec = _wgbs_folder_ok(spec)
    except (wgbs.WgbsError, server_files.PickError):
        pass
    return wgbs.check(spec)


def _wgbs_folder_ok(spec: dict) -> dict:
    """The folder must be the example or one the server allows (resolved again here, never trusted from the browser)."""
    if spec.get("folder") == str(wgbs.example_dir()):
        return spec
    token = spec.get("server")
    if not token:
        raise wgbs.WgbsError("Choose the folder with your files first.")
    spec = dict(spec)
    spec["folder"] = str(server_files.resolve(token))
    return spec


@app.post("/api/wgbs/jobs")
def wgbs_start(spec: dict) -> dict:
    return _wr(lambda: wgbs.wgbs_jobs.start(_wgbs_folder_ok(spec)))


@app.get("/api/wgbs/jobs")
def wgbs_list() -> list[dict]:
    return [{k: j.get(k) for k in ("id", "title", "status", "created", "finished", "n_samples", "groups", "input_kind")} for j in wgbs.wgbs_jobs.all()]


@app.get("/api/wgbs/jobs/{jid}")
def wgbs_get(jid: str) -> dict:
    return _wr(wgbs.overview, jid)


@app.post("/api/wgbs/jobs/{jid}/cancel")
def wgbs_cancel(jid: str) -> dict:
    return _wr(wgbs.wgbs_jobs.cancel, jid)


@app.get("/api/wgbs/jobs/{jid}/qc")
def wgbs_qc(jid: str) -> dict:
    return _wr(wgbs.qc_table, jid)


@app.get("/api/wgbs/jobs/{jid}/dmrs")
def wgbs_dmrs(jid: str) -> dict:
    return _wr(wgbs.dmrs, jid)


@app.get("/api/wgbs/jobs/{jid}/genes")
def wgbs_genes(jid: str, q: str = "") -> dict:
    return _wr(wgbs.genes, jid, q.strip()[:40])


@app.get("/api/wgbs/jobs/{jid}/chart/{name}")
def wgbs_chart(jid: str, name: str, context: str = "CG", request: Request = None):
    return _plot_json(request, {"spec": _wr(wgbs.chart, jid, name, context)})


@app.get("/api/wgbs/jobs/{jid}/files/{rel:path}")
def wgbs_file(jid: str, rel: str, download: bool = False):
    p = _wr(wgbs.safe_file, jid, rel)
    return FileResponse(p, filename=p.name if download else None, content_disposition_type="attachment" if download else "inline")


@app.get("/api/wgbs/jobs/{jid}/download")
def wgbs_download(jid: str):
    p = _wr(wgbs.bundle, jid)
    return FileResponse(p, filename=p.name, media_type="application/zip")


@app.get("/api/wgbs/jobs/{jid}/chat")
def wgbs_chat_get(jid: str) -> dict:
    _wr(wgbs.wgbs_jobs.load, jid)
    return {"transcript": wgbs.transcript(jid)}


@app.post("/api/wgbs/jobs/{jid}/chat")
def wgbs_chat(jid: str, body: MsiQuestion) -> dict:
    _wr(wgbs.wgbs_jobs.load, jid)
    return wgbs.chat(jid, body.question.strip(), copilot.llm_for(body.model))


@app.delete("/api/wgbs/jobs/{jid}/chat")
def wgbs_chat_reset(jid: str) -> dict:
    _wr(wgbs.wgbs_jobs.load, jid)
    return wgbs.reset_chat(jid)


# ---- Frontend (built React app) ---------------------------------------------------------------
if settings.frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            _not_found("Endpoint")
        candidate = (settings.frontend_dist / full_path).resolve()
        if full_path and settings.frontend_dist in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(settings.frontend_dist / "index.html")
