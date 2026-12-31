"""AI analyses: extra analyses the scientist approved in the design review, written and run by a model after the
standard code bank run, shown in their own tab and labelled as not from the tested code bank.

For each approved analysis (title, why, plan), an agent works in a sandbox (chat.sandbox.Workspace):
  * run/      a COPY of the run's tables (per-section values, results, design, sample sheet, registration ...);
              large binary files (pixel matrices) are left out, the original run is never touched
  * outputs/  what it makes (tables, figures)
  * cells/    every script it ran, numbered, kept as the record
It acts one JSON step at a time (works with local models without native tool calls): list_files, read_file,
run_python, finish. Code runs as a separate process with a time limit, memory and file-size limits and no API keys
in its environment. The result (summary, findings, caveats, files, every step with its code) is written to
<job>/ai/<id>/result.json.

Model: the local coding model (AI_ANALYSIS_MODEL, default qwen3-coder:30b, on the site's Ollama) unless the study
chose Claude, in which case result tables and summaries are sent to Anthropic.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

LEAVE_OUT = {".h5ad", ".npz", ".rds", ".bam", ".bai", ".imzml", ".ibd", ".zip"}
MAX_COPY = 150e6        # bytes per file
MAX_STEPS = int(os.environ.get("AI_ANALYSIS_MAX_STEPS", "24"))

PROMPT = """You are a careful data scientist doing ONE extra analysis of a finished study, for a biologist. The study was
already analysed by the lab's tested code bank; your analysis is IN ADDITION to it, exploratory, and will be shown
separately, labelled as written by AI. You work in a sandbox:
  run/      a read-only copy of the run's tables (look at run/ first: list_files and read_file)
  outputs/  write every table (.csv) and figure (.png) you make here
Rules:
- One JSON action per turn: list_files {path}, read_file {path, start_line}, run_python {code, description}, finish.
- Python with pandas, numpy, scipy and matplotlib. Read from run/..., write to outputs/.... Each run_python starts
  fresh (no variables are kept between runs): re-read what you need.
- Statistics on the biological unit (one value per animal/section/sample, as in the per-unit tables), never on
  pixels. Say which test you used and why, the number of units, effect sizes and p-values (and FDR when you test
  many things). Small n means low power: say so.
- Do not change or re-label groups. Do not claim more than the numbers show.
- When done: finish with summary (3-6 plain sentences: what you did and what it shows), findings (short bullet
  strings with the key numbers), caveats (what limits the result), and files (the outputs/ files to show, figures
  first)."""

SCHEMA = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "action": {"type": "string", "enum": ["list_files", "read_file", "run_python", "finish"]},
        "path": {"type": "string"}, "start_line": {"type": "integer"},
        "code": {"type": "string"}, "description": {"type": "string"},
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
        "caveats": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
        "files": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
    },
    "required": ["thought", "action"],
}

KIND_NOTES = {
    "msi": ("Spatial lipidomics (MALDI-MSI). Key tables: run/MS01_validate_inputs/sample_sheet.csv and design.json (groups, "
            "pairs, sex); run/MS08_differential/<mode>/unit_values.csv.gz (columns unit, feature, value, region, kind, group: "
            "one TIC-normalised mean per section, peak or lipid class, and region; 'feature' is a peak id or 'class:<name>'); "
            "results_peaks.csv / results_classes.csv (the code bank's tests: log2fc, p, q, label, lipid_class, region); "
            "run/MS04_annotate/<mode>/annotations.csv (peak id -> label, lipid_class); run/MS07_regions/<mode>/registration.csv."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n // 2] + f"\n... ({len(s) - n} characters left out) ...\n" + s[-n // 2:]


_override = None


def set_llm(llm) -> None:
    """A stand-in model for previews and tests (None: the real ones)."""
    global _override
    _override = llm


def llm_for(choice: str):
    if _override is not None:
        return _override
    if choice == "claude":
        from .llm.claude_json import ClaudeJSON
        return ClaudeJSON()
    from .llm.ollama import OllamaClient
    return OllamaClient(model=os.environ.get("AI_ANALYSIS_MODEL", "qwen3-coder:30b"),
                        url=os.environ.get("OLLAMA_URL", "http://localhost:11434"),
                        timeout=float(os.environ.get("AI_ANALYSIS_TIMEOUT", "1200")),
                        num_ctx=int(os.environ.get("AI_ANALYSIS_CONTEXT", "32768")))


def lean_copy(run_dir: Path, dest: Path) -> Path:
    """The run's tables and small files (pixel matrices and other large binaries left out)."""
    if dest.exists():
        return dest
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    for p in run_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() not in LEAVE_OUT and p.stat().st_size <= MAX_COPY and "figures" not in p.parts:
            q = tmp / p.relative_to(run_dir)
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, q)
    tmp.rename(dest)
    return dest


class Agent:
    def __init__(self, llm, ws, notes: str, max_steps: int = MAX_STEPS) -> None:
        self.llm, self.ws, self.notes, self.max_steps = llm, ws, notes, max_steps

    def run(self, task: dict, on_step=None) -> dict:
        steps: list[dict] = []
        for i in range(self.max_steps):
            try:
                a = self.llm.chat_json(PROMPT, self._user(task, steps, i), SCHEMA, max_tokens=4000)
            except Exception as e:  # noqa: BLE001
                return {"status": "failed", "error": f"The model stopped answering: {e}", "steps": steps}
            act = a.get("action")
            t0 = time.time()
            step = {"n": i + 1, "action": act, "thought": str(a.get("thought") or "")[:800]}
            try:
                if act == "list_files":
                    base = self.ws.resolve(a.get("path") or "run")
                    items = sorted(str(p.relative_to(self.ws.root)) + ("/" if p.is_dir() else f"  ({p.stat().st_size // 1024} KB)")
                                   for p in (base.rglob("*") if base.is_dir() else [base]) if ".mpl" not in p.parts)
                    result = "\n".join(items[:300]) + ("\n..." if len(items) > 300 else "")
                elif act == "read_file":
                    p = self.ws.resolve(a.get("path") or "")
                    if p.suffix == ".gz":
                        import gzip
                        lines = gzip.open(p, "rt", errors="replace").read(400_000).splitlines()
                    else:
                        lines = p.read_text(errors="replace").splitlines()
                    s0 = max(1, int(a.get("start_line") or 1))
                    result = "\n".join(lines[s0 - 1: s0 + 79]) + (f"\n... ({len(lines)} lines)" if len(lines) > s0 + 79 else "")
                elif act == "run_python":
                    code = str(a.get("code") or "")
                    step.update(description=str(a.get("description") or "")[:300], code=code)
                    r = self.ws.run("python", code)
                    step.update(ok=r.ok, new_files=r.new_files, script=r.script)
                    result = (("OK" if r.ok else "FAILED") + f" ({r.seconds} s)\n--- stdout\n{r.stdout}\n--- stderr\n{r.stderr}"
                              + (f"\nNew files: {', '.join(r.new_files)}" if r.new_files else ""))
                elif act == "finish":
                    files = [f for f in (a.get("files") or []) if (self.ws.root / f).is_file() and f.startswith("outputs/")]
                    step["result"] = "Finished."
                    steps.append(step)
                    return {"status": "done", "summary": str(a.get("summary") or "").strip(),
                            "findings": [str(x) for x in a.get("findings") or []][:12],
                            "caveats": [str(x) for x in a.get("caveats") or []][:8],
                            "files": files or [str(p.relative_to(self.ws.root)) for p in sorted(self.ws.outputs.rglob("*")) if p.is_file()][:12],
                            "steps": steps}
                else:
                    result = f"ERROR: unknown action {act!r}"
            except Exception as e:  # noqa: BLE001 - the agent sees the error and can correct itself
                result = f"ERROR: {type(e).__name__}: {e}"
            step.update(result=_clip(str(result), 6000), seconds=round(time.time() - t0, 1))
            steps.append(step)
            if on_step:
                on_step(steps)
        return {"status": "failed", "error": f"Stopped after {self.max_steps} steps without finishing.", "steps": steps}

    def _user(self, task: dict, steps: list[dict], i: int) -> str:
        hist, budget = [], 50_000
        for s in reversed(steps):
            e = (f"### Step {s['n']}: {s['action']}" + (f" ({s.get('description')})" if s.get("description") else "")
                 + f"\nThought: {s['thought']}\n" + (f"Code:\n```python\n{_clip(s['code'], 3000)}\n```\n" if s.get("code") else "")
                 + "Result:\n" + _clip(str(s.get("result", "")), 6000 if s is steps[-1] else 1500))
            if len(e) > budget:
                hist.append(f"### Steps 1-{s['n']}: (left out to save space)")
                break
            hist.append(e)
            budget -= len(e)
        return (f"# The analysis to do\nTitle: {task['title']}\nWhy: {task.get('why', '')}\nPlan: {task.get('plan', '')}\n\n"
                f"# The study\n{task.get('context', '')}\n\n# The run's files\n{self.notes}\n\n"
                f"# Your actions so far ({i} of at most {self.max_steps})\n\n"
                + ("\n\n".join(reversed(hist)) if hist else "(none yet: start by listing run/)") + "\n\nYour next action (JSON):")


class Runner:
    """One analysis at a time in the background; results in <job>/ai/<id>/result.json."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai-analyses")
        self._lock = threading.Lock()

    @staticmethod
    def results(job_dir: Path) -> list[dict]:
        base = job_dir / "ai"
        out = []
        for d in sorted(base.iterdir()) if base.exists() else []:
            p = d / "result.json"
            if p.exists():
                try:
                    out.append(json.loads(p.read_text()))
                except ValueError:
                    pass
        return out

    def start(self, kind: str, job_dir: Path, run_dir: Path, analyses: list[dict], model: str, context: str) -> None:
        for x in analyses:
            d = job_dir / "ai" / x["id"]
            d.mkdir(parents=True, exist_ok=True)
            res = {**{k: x.get(k) for k in ("id", "title", "why", "plan")}, "status": "queued", "model_choice": model,
                   "created": _now()}
            (d / "result.json").write_text(json.dumps(res, indent=1))
            self._pool.submit(self._one, kind, job_dir, run_dir, x, model, context)

    def _one(self, kind: str, job_dir: Path, run_dir: Path, x: dict, model: str, context: str, llm=None) -> dict:
        from .chat.sandbox import Workspace
        d = job_dir / "ai" / x["id"]
        res = json.loads((d / "result.json").read_text())

        def save(**kw):
            res.update(kw)
            with self._lock:
                (d / "result.json").write_text(json.dumps(res, indent=1, default=str))
        save(status="running", started=_now())
        try:
            view = lean_copy(run_dir, job_dir / "ai" / "_run_tables")
            ws = Workspace(d / "ws", view)
            llm = llm or llm_for(model)
            save(model=getattr(llm, "name", model))
            out = Agent(llm, ws, KIND_NOTES.get(kind, ""),).run({**x, "context": context}, on_step=lambda st: save(steps=st))
        except Exception as e:  # noqa: BLE001
            out = {"status": "failed", "error": f"{type(e).__name__}: {e}"}
        save(**out, finished=_now())
        return res


runner = Runner()


def safe_file(job_dir: Path, aid: str, rel: str) -> Path:
    base = (job_dir / "ai" / aid / "ws").resolve()
    p = (base / rel).resolve()
    if base not in p.parents or not p.is_file() or not (rel.startswith("outputs/") or rel.startswith("cells/")):
        raise KeyError(rel)
    return p
