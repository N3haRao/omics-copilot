"""Spatial lipidomics on the site: folder inspection, the setup assistant and checks, and (when the msi code bank and its
Python are installed) a real run read back through every results endpoint."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import msi
from app.config import settings
from app.llm.scripted import ScriptedLLM

HEAD = ('<?xml version="1.0"?><mzML><cvParam accession="MS:{pol}" name="x"/><cvParam accession="IMS:1000046" '
        'name="pixel size x" value="50"/><run><spectrumList count="1200">')


def fake_folder(d: Path, slides=("slide_e", "slide_f"), modes=(("lip_neg", "1000129"), ("lip_pos", "1000130"))) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for s in slides:
        for tag, pol in modes:
            (d / f"{s}_{tag}.imzML").write_text(HEAD.format(pol=pol))
            (d / f"{s}_{tag}.ibd").write_bytes(b"\0" * 10)
    return d


def test_slide_key_groups_modes():
    assert msi.slide_key("slide_e_lip_neg.imzML") == msi.slide_key("slide_e_lip_pos.imzML") == "slide_e"
    assert msi.slide_key("S1-negative.imzML") == "S1"
    assert msi.slide_key("brain3_met_neg.imzML") == "brain3"


def test_inspect_folder(tmp_path):
    info = msi.inspect_folder(fake_folder(tmp_path / "data"))
    assert info["slides"] == ["slide_e", "slide_f"] and info["modes"] == ["negative", "positive"]
    f = info["files"][0]
    assert f["polarity"] == "negative" and f["n_spectra"] == 1200 and f["pixel_size_um"] == 50 and f["ibd"]
    (tmp_path / "empty").mkdir()
    with pytest.raises(msi.MsiError, match="No .imzML"):
        msi.inspect_folder(tmp_path / "empty")


def spec_for(tmp_path, rows):
    info = msi.inspect_folder(fake_folder(tmp_path / "data"))
    return {"folder": str(tmp_path / "data"), "files": info["files"], "rows": rows, "control": "WT", "case": "KO",
            "species": "mouse", "tissue": "brain", "matrix": "DAN"}


def test_assistant_fills_the_table_and_drops_unknown_slides(tmp_path):
    spec = spec_for(tmp_path, [])
    llm = ScriptedLLM([{"answer": "Each slide: WT on top, KO below.", "rows": [
        {"sample_id": "WT 1", "group": "WT", "slide": "slide_e", "section": 1},
        {"sample_id": "KO_1", "group": "KO", "slide": "slide_e", "section": 2},
        {"sample_id": "ghost", "group": "KO", "slide": "slide_z", "section": 1}],
        "control": "WT", "case": "KO", "species": "Mouse", "tissue": "Brain", "matrix": "DAN"}])
    r = msi.assist(spec, [{"role": "user", "text": "WT on top, KO below"}], llm)
    assert [x["sample_id"] for x in r["setup"]["rows"]] == ["WT_1", "KO_1"]
    assert r["setup"]["species"] == "mouse" and "rows" in r["changes"]
    assert "slide_e" in llm.calls[0]["user"]


def test_assistant_unavailable_keeps_the_setup(tmp_path):
    spec = spec_for(tmp_path, [{"sample_id": "a", "group": "WT", "slide": "slide_e", "section": 1}])
    r = msi.assist(spec, [], ScriptedLLM([]))
    assert "not available" in r["answer"] and r["setup"]["rows"] == spec["rows"]


def test_checks(tmp_path):
    rows = [{"sample_id": f"{g}_{s}", "group": g, "slide": s, "section": i + 1}
            for s in ("slide_e", "slide_f") for i, g in enumerate(("WT", "KO"))]
    c = msi.check(spec_for(tmp_path, rows))
    assert c["ok"]
    text = " ".join(l["text"] for l in c["lines"])
    assert "paired" in text and "Allen" in text and "below 3" in text
    bad = msi.check(spec_for(tmp_path, rows[:1] + [dict(rows[1], section=3)]))
    assert not bad["ok"] and any("numbered" in l["text"] for l in bad["lines"])


# ---- a real run (msi code bank + its Python) --------------------------------------------------------------
def _codebank():
    cb = Path(os.environ.get("MSI_CODEBANK") or "/home/user/msi-codebank")
    py = os.environ.get("MSI_PYTHON") or str(Path(os.environ.get("MSI_TEST_VENV", "")) / "bin" / "python")
    if not (cb / "scripts" / "run_msi.py").exists() or not Path(py).is_file():
        pytest.skip("set MSI_CODEBANK and MSI_PYTHON to run the spatial lipidomics integration test")
    return cb, py


@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    cb, py = _codebank()
    data = tmp_path_factory.mktemp("msi_data")
    home = tmp_path_factory.mktemp("home")
    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "data_dir", home / "data")
    mp.setenv("MSI_CODEBANK", str(cb))
    mp.setenv("MSI_PYTHON", py)
    mp.setenv("MSI_CACHE", str(home / "cache"))
    subprocess.run([py, str(cb / "scripts" / "make_synthetic.py"), "--out", str(data), "--modes", "negative", "--n_per_group", "3"],
                   check=True, capture_output=True, cwd=cb)
    info = msi.inspect_folder(data)
    import pandas as pd
    sheet = pd.read_csv(data / "sample_sheet.csv", dtype=str)
    rows = [{"sample_id": r.sample_id, "group": r.group, "slide": msi.slide_key(Path(r.imzml_negative).name),
             "section": int(r.section)} for r in sheet.itertuples()]
    spec = {"folder": str(data), "files": info["files"], "rows": rows, "control": "control", "case": "case",
            "matrix": "DAN", "title": "test run"}
    job = msi.msi_jobs.start(spec)
    for _ in range(600):
        j = msi.msi_jobs.load(job["id"])
        if j["status"] in msi.FINAL:
            break
        time.sleep(1)
    yield j
    mp.undo()


def test_run_finishes_and_reads_back(finished, monkeypatch):
    from app.main import app
    assert finished["status"] == "success", finished.get("error")
    c = TestClient(app)
    jid = finished["id"]
    ov = c.get(f"/api/msi/jobs/{jid}").json()
    assert ov["done"] and all(p["status"] == "done" for p in ov["progress"])
    m = ov["modes"][0]
    assert m["mode"] == "negative" and len(m["sections"]) == 6 and {r["name"] for r in m["regions"]} >= {"whole"}
    assert any(f["file"].endswith("volcano_whole.png") for f in m["figures"]) and m["excel"].endswith(".xlsx")
    assert ov["headline"] and "Methods" in ov["methods_md"]
    t = c.get(f"/api/msi/jobs/{jid}/peaks", params={"mode": "negative"}).json()
    assert t["total"] > 5 and t["rows"][0]["q"] is not None
    assert any("Cer 42:2;O2" in r["label"] for r in t["rows"][:6])
    v = c.get(f"/api/msi/jobs/{jid}/chart/volcano", params={"mode": "negative"}).json()["spec"]
    assert v["type"] == "scatter" and len(v["x"]) == len(v["label"])
    for name in ("classes", "region_heatmap", "sections_pca"):
        assert c.get(f"/api/msi/jobs/{jid}/chart/{name}", params={"mode": "negative"}).status_code == 200
    idx = c.get(f"/api/msi/jobs/{jid}/ions", params={"mode": "negative"}).json()
    assert idx["peaks"] and len(idx["sections"]) == 6
    img = c.get(f"/api/msi/jobs/{jid}/ions/0", params={"mode": "negative"}).json()
    s0 = img["sections"][0]
    import base64
    assert len(base64.b64decode(s0["data"])) == s0["width"] * s0["height"]
    tm = c.get(f"/api/msi/jobs/{jid}/map/territory", params={"mode": "negative"}).json()
    assert tm["categories"] and len(tm["sections"]) == 6
    f = c.get(f"/api/msi/jobs/{jid}/files/{m['figures'][0]['pdf']}")
    assert f.status_code == 200 and f.content[:4] == b"%PDF"
    assert c.get(f"/api/msi/jobs/{jid}/files/../job.json").status_code == 404
    z = c.get(f"/api/msi/jobs/{jid}/download")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    ctx = msi.chat_context(jid, "is Cer 42:2;O2 higher?")
    assert ctx["modes"]["negative"]["whole"]["significant"] >= 1 and ctx["modes"]["negative"]["asked_about"]
    r = msi.chat(jid, "what changed?", ScriptedLLM([{"answer": "Cer 42:2;O2 is higher in case.", "files": ["results"]}]))
    assert r["transcript"][-1]["text"].startswith("Cer")
    types = {t["id"]: t for t in c.get("/api/data-types").json()}
    assert types["msi"]["status"] == "ready" and types["msi"]["path"] == "/msi"
    shutil.rmtree(Path(settings.data_dir) / "msi" / "jobs" / jid / "runs", ignore_errors=True)
