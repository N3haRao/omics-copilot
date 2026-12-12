"""The chat panel: model choice, the site guide (only allowed buttons), the bulk results chat and its guardrail."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import copilot
from app.config import settings
from app.llm.scripted import ScriptedLLM
from tests.test_figspecs import run  # noqa: F401  (fixture: a small bulk run)


def test_llm_for_choice(monkeypatch):
    from app.llm.claude_json import ClaudeJSON
    assert isinstance(copilot.llm_for("claude"), ClaudeJSON)
    assert not isinstance(copilot.llm_for("ollama"), ClaudeJSON)


def test_claude_without_key_is_unavailable(monkeypatch):
    from app import secrets_store
    from app.llm.base import LLMUnavailable
    from app.llm.claude_json import ClaudeJSON
    monkeypatch.setattr(secrets_store, "get_key", lambda: (None, None))
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(LLMUnavailable, match="Settings"):
        ClaudeJSON().chat_json("s", "u", {"type": "object"})


def test_guide_only_offers_allowed_actions(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    llm = ScriptedLLM([{"answer": "Open Bulk RNA-seq and upload your counts.", "actions": [
        {"label": "Go to bulk", "action": "open:/bulk"}, {"label": "Hack", "action": "open:https://evil.example"},
        {"label": "Airway", "action": "example:airway"}]}])
    r = copilot.guide("how do I start?", [], "/", "ollama", llm=llm)
    assert r["text"].startswith("Open Bulk") and {a["action"] for a in r["actions"]} <= set(copilot.allowed_actions())
    assert {"label": "Go to bulk", "action": "open:/bulk"} in r["actions"]
    assert all("evil" not in a["action"] for a in r["actions"])
    schema = llm.calls[0]["schema"]
    assert "open:/sc" in schema["properties"]["actions"]["items"]["properties"]["action"]["enum"]


def test_guide_when_model_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    r = copilot.guide("hi", [], "/", "ollama", llm=ScriptedLLM([]))
    assert "not available" in r["text"] and r["actions"] == []


@pytest.fixture()
def bulk(run, tmp_path, monkeypatch):  # noqa: F811
    (run / "run_summary.json").write_text(json.dumps({
        "comparison": "trt vs ctrl", "significance_rule": "padj < 0.05 and |shrunken log2FC| > 1", "n_samples": 6,
        "n_significant": 40, "n_up": 20, "n_down": 20,
        "top_up": [{"gene_id": "G21", "gene_symbol": "SYM1", "log2FoldChange": 2.5, "padj": 1e-30}], "top_down": []}))
    monkeypatch.setattr(copilot, "_run_dir", lambda job_id: run)
    jd = tmp_path / "job"
    monkeypatch.setattr(copilot.jobs, "job_dir", lambda job_id: jd)
    return run


def test_bulk_context_has_lookup_and_flags(bulk):
    ctx = copilot.bulk_context("j", "Is SYM3 up? and sym5?")
    assert ctx["significant"] == 40 and ctx["top_up"][0]["gene_symbol"] == "SYM1"
    assert set(ctx["gene_lookup"]) == {"SYM3", "SYM5"}
    assert "flagged no sample" in ctx["sample_flags"]


def test_bulk_chat_labels_sample_claims(bulk):
    llm = ScriptedLLM([{"answer": "SYM1 is up (log2FC 2.5). Sample S3 is an outlier and should be removed.", "files": ["run_summary.json"]}])
    t = copilot.bulk_chat("j", "anything odd?", "ollama", llm=llm)["transcript"]
    assert [m["role"] for m in t] == ["user", "assistant", "guardrail"]
    assert "S3" in t[2]["text"] and "flagged no sample" in t[2]["text"]
    assert copilot.bulk_transcript("j")[1]["files"] == ["run_summary.json"]
    assert copilot.reset_bulk("j") == {"transcript": []} and copilot.bulk_transcript("j") == []


def test_routes(bulk, tmp_path, monkeypatch):
    import app.main as m
    from app.llm.factory import set_executor_llm
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(m, "_run_dir_or_404", lambda job_id: bulk)
    set_executor_llm(ScriptedLLM([{"answer": "Hello!", "actions": [{"label": "Single-cell", "action": "open:/sc"}]},
                                  {"answer": "40 genes are significant.", "files": []}]))
    try:
        with TestClient(m.app) as c:
            st = c.get("/api/copilot/status").json()
            assert set(st) == {"ollama", "claude"} and st["ollama"]["available"]
            g = c.post("/api/copilot/guide", json={"message": "hi", "page": "/", "model": "ollama"}).json()
            assert g["actions"] == [{"label": "Single-cell", "action": "open:/sc"}]
            r = c.post("/api/runs/x/copilot", json={"question": "how many?", "model": "ollama"}).json()
            assert r["transcript"][-1]["text"] == "40 genes are significant."
            assert len(c.get("/api/runs/x/copilot").json()["transcript"]) == 2
    finally:
        set_executor_llm(None)
