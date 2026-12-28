"""Spatial lipidomics on the site: folder inspection, the setup assistant and checks, and (when the msi code bank and its
Python are installed) a real run read back through every results endpoint."""
from __future__ import annotations

import json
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


def test_matrix_per_mode_and_internal_standards(tmp_path, monkeypatch):
    spec = spec_for(tmp_path, [])
    llm = ScriptedLLM([{"answer": "Norharmane for negative, DHB for positive; MSI SPLASH sprayed.", "rows": [
        {"sample_id": "WT_1", "group": "WT", "slide": "slide_e", "section": 1},
        {"sample_id": "KO_1", "group": "KO", "slide": "slide_f", "section": 1}],
        "control": "WT", "case": "KO", "species": "mouse", "tissue": "brain", "matrix": "norharmane",
        "matrix_by_mode": [{"mode": "negative", "matrix": "norharmane"}, {"mode": "positive", "matrix": "DHB"},
                           {"mode": "metabolite_negative", "matrix": "DAN"}],
        "internal_standards": "splash_msi"}])
    r = msi.assist(spec, [{"role": "user", "text": "norharmane neg, DHB pos, SPLASH"}], llm)
    s = r["setup"]
    assert s["matrix_by_mode"] == {"negative": "norharmane", "positive": "DHB"} and s["internal_standards"] == "splash_msi"
    assert {"matrix_by_mode", "internal_standards"} <= set(r["changes"])
    # the same matrix in every mode collapses to the shared one
    same = msi.assist(spec, [], ScriptedLLM([{"answer": "", "rows": [], "control": "", "case": "", "species": "", "tissue": "",
                                              "matrix": "unknown", "matrix_by_mode": [{"mode": "negative", "matrix": "DHB"},
                                                                                      {"mode": "positive", "matrix": "DHB"}]}]))
    assert same["setup"]["matrix"] == "DHB" and same["setup"]["matrix_by_mode"] == {}

    full = {**spec, **s}
    text = " ".join(l["text"] for l in msi.check(full)["lines"])
    assert "negative norharmane; positive DHB" in text and "MSI SPLASH" in text

    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(msi, "codebank_version", lambda: "0.3.0")
    monkeypatch.setattr(msi.msi_jobs._pool, "submit", lambda *a, **k: None)
    job = msi.msi_jobs.start(full)
    import yaml
    params = yaml.safe_load((tmp_path / "home" / "msi" / "jobs" / job["id"] / "params.yaml").read_text())
    assert params["acquisition"]["matrix_formula"] == "C11H8N2"            # norharmane, the shared one
    assert "matrix" not in params["modes"]["negative"] and params["modes"]["positive"]["matrix"] == "C7H6O4"
    assert params["internal_standards"] == "splash_msi"
    assert job["matrix_by_mode"] == {"negative": "norharmane", "positive": "DHB"}

    # no standards, one matrix: nothing extra in the params
    job2 = msi.msi_jobs.start({**full, "matrix_by_mode": {}, "internal_standards": "none"})
    p2 = yaml.safe_load((tmp_path / "home" / "msi" / "jobs" / job2["id"] / "params.yaml").read_text())
    assert "internal_standards" not in p2 and all("matrix" not in m for m in p2["modes"].values())


def test_chat_answers_progress_while_running(tmp_path, monkeypatch):
    """'How long will it take?' while the analysis runs: the chat gets where the run is and an estimate."""
    rows = [{"sample_id": f"{g}_{s}", "group": g, "slide": s, "section": i + 1}
            for s in ("slide_e", "slide_f") for i, g in enumerate(("WT", "KO"))]
    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(msi.msi_jobs._pool, "submit", lambda *a, **k: None)
    job = msi.msi_jobs.start(spec_for(tmp_path, rows))
    msi.msi_jobs._update(job["id"], status="running", started=msi._now())
    rd = tmp_path / "home" / "msi" / "jobs" / job["id"] / "runs" / "r1"
    rd.mkdir(parents=True)
    (rd / "run_status.json").write_text(json.dumps({"done": ["MS01_validate_inputs", "MS02_tissue_qc"], "current_step": "MS03_peaks",
                                                    "seconds_MS01_validate_inputs": 6, "seconds_MS02_tissue_qc": 300}))
    info = msi.run_info(job["id"])
    assert info["now"].startswith("Finding the peaks") and "estimated_time_left" in info and "what_you_get" in info
    assert info["steps"][1]["took"] == "about 5 minutes"
    llm = ScriptedLLM([{"answer": "About 15 minutes left.", "files": []}])
    t = msi.chat(job["id"], "How long will it take?", llm)["transcript"]
    assert t[-1]["text"] == "About 15 minutes left."
    sent = json.loads(llm.calls[0]["user"])
    assert sent["results"]["run"]["status"] == "running" and "estimated_time_left" in sent["results"]["run"]


def test_plane_from_the_conversation_reaches_the_code_bank(tmp_path, monkeypatch):
    rows = [{"sample_id": f"{g}_{s}", "group": g, "slide": s, "section": i + 1}
            for s in ("slide_e", "slide_f") for i, g in enumerate(("WT", "KO"))]
    spec = spec_for(tmp_path, rows)
    llm = ScriptedLLM([{"answer": "Sagittal sections noted.", "rows": [], "control": "WT", "case": "KO", "species": "mouse",
                        "tissue": "brain", "matrix": "DHB", "plane": "sagittal"}])
    r = msi.assist(spec, [{"role": "user", "text": "these are sagittal mouse brain sections"}], llm)
    assert r["setup"]["plane"] == "sagittal" and "plane" in r["changes"]
    full = {**spec, **r["setup"]}
    assert any("sagittal sections" in l["text"] for l in msi.check(full)["lines"])
    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(msi.msi_jobs._pool, "submit", lambda *a, **k: None)
    import yaml
    job = msi.msi_jobs.start(full)
    params = yaml.safe_load((tmp_path / "home" / "msi" / "jobs" / job["id"] / "params.yaml").read_text())
    assert params["regions"] == {"atlas_plane": "sagittal"} and job["plane"] == "sagittal"
    job2 = msi.msi_jobs.start({**full, "plane": "auto"})
    assert "regions" not in yaml.safe_load((tmp_path / "home" / "msi" / "jobs" / job2["id"] / "params.yaml").read_text())


def test_old_codebank_warns_about_internal_standards(tmp_path, monkeypatch):
    monkeypatch.setattr(msi, "codebank_version", lambda: "0.2.0")
    c = msi.check({**spec_for(tmp_path, []), "internal_standards": "splash_msi"})
    assert any("older than 0.3.0" in l["text"] and l["status"] == "warn" for l in c["lines"])


def test_example_is_the_labs_folder_on_the_server(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.delenv("MSI_EXAMPLE_DIR", raising=False)
    st = msi.example_status()
    assert not st["ready"] and "examples/msi" in st["why"]
    with pytest.raises(msi.MsiError, match="No example data"):
        msi.example_spec()
    study = fake_folder(tmp_path / "data" / "incoming" / "cln3", slides=("slide_i", "slide_j"))
    (study / "sample_sheet.csv").write_text(
        "sample_id,group,slide,section,species,tissue,imzml_negative,imzml_positive\n"
        "cKO-421,Control,I,1,mouse,brain,slide_i_lip_neg.imzML,slide_i_lip_pos.imzML\n"
        "cKO-422,Control,I,2,mouse,brain,slide_i_lip_neg.imzML,slide_i_lip_pos.imzML\n"
        "cKO-423,Knockout,J,1,mouse,brain,slide_j_lip_neg.imzML,slide_j_lip_pos.imzML\n"
        "cKO-424,Control,J,2,mouse,brain,slide_j_lip_neg.imzML,slide_j_lip_pos.imzML\n")
    (study / "example.yaml").write_text("title: CLN3 mouse brain\nmatrix: DAN\npixel_size_um: 50\nplane: coronal\n"
                                        "description: Coronal sections of CLN3 knockout and control mice.\n")
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "msi").symlink_to(study)          # the study's folder, linked as the example
    st = msi.example_status()
    assert st["ready"] and st["title"] == "CLN3 mouse brain"
    ex = msi.example_spec()
    assert ex["control"] == "Control" and ex["case"] == "Knockout" and ex["species"] == "mouse" and ex["tissue"] == "brain"
    assert ex["matrix"] == "DAN" and ex["pixel_size_um"] == 50.0 and ex["plane"] == "coronal"
    assert [(r["sample_id"], r["slide"], r["section"]) for r in ex["rows"]] == [
        ("cKO-421", "slide_i", 1), ("cKO-422", "slide_i", 2), ("cKO-423", "slide_j", 1), ("cKO-424", "slide_j", 2)]
    assert len(ex["files"]) == 4 and msi.check(ex)["lines"]


def test_files_without_ion_mode(tmp_path):
    """Exporters that leave out the polarity: the mode is 'unknown' until the user (or the assistant) says it."""
    d = fake_folder(tmp_path / "data", slides=("M1_S3_MALDI-2_Recal", "M2_S3_MALDI-2_Recal", "M1_S4_MALDI"),
                    modes=(("x", "0000000"),))
    (d / "M1_S4_MALDI_x.ibd").unlink()          # an unused file without its .ibd
    info = msi.inspect_folder(d)
    assert {f["mode"] for f in info["files"]} == {"unknown"}
    m2 = [f for f in info["files"] if "MALDI-2" in f["name"]]
    rows = [{"sample_id": "WT_1", "group": "WT", "slide": m2[0]["slide"], "section": 1},
            {"sample_id": "KO_1", "group": "KO", "slide": m2[1]["slide"], "section": 1}]
    spec = {"folder": str(d), "files": info["files"], "rows": rows, "control": "WT", "case": "KO", "matrix": "DHB"}
    c = msi.check(spec)
    assert not c["ok"] and any("ion mode" in l["text"] for l in c["lines"] if l["status"] == "fail")
    assert not any(".ibd" in l["text"] for l in c["lines"] if l["status"] == "fail")       # unused file: only noted
    assert any("not in the sample table" in l["text"] for l in c["lines"])
    llm = ScriptedLLM([{"answer": "MALDI-2 files set to positive.", "rows": [], "control": "WT", "case": "KO", "species": "",
                        "tissue": "", "matrix": "DHB",
                        "file_modes": [{"file": f["name"], "mode": "positive"} for f in m2]}])
    r = msi.assist(spec, [{"role": "user", "text": "the MALDI-2 files are positive"}], llm)
    assert {f["name"]: f["mode"] for f in r["files"]} == {**{f["name"]: "positive" for f in m2}, "M1_S4_MALDI_x.imzML": "unknown"}
    assert "file_modes" in r["changes"]
    c2 = msi.check({**spec, "files": r["files"]})
    assert c2["ok"], c2


# ---- a real run (msi code bank + its Python) --------------------------------------------------------------
def _codebank():
    cb = Path(os.environ.get("MSI_CODEBANK") or "/home/user/msi-codebank")
    py = os.environ.get("MSI_PYTHON") or str(Path(os.environ.get("MSI_TEST_VENV", "")) / "bin" / "python")
    if not (cb / "scripts" / "run_msi.py").exists() or not Path(py).is_file():
        pytest.skip("set MSI_CODEBANK and MSI_PYTHON to run the spatial lipidomics integration test")
    return cb, py


def _supports_splash(cb: Path) -> bool:
    return "--splash" in (cb / "scripts" / "make_synthetic.py").read_text()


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
    subprocess.run([py, str(cb / "scripts" / "make_synthetic.py"), "--out", str(data), "--modes", "negative", "--n_per_group", "3"]
                   + (["--splash"] if _supports_splash(cb) else []),
                   check=True, capture_output=True, cwd=cb)
    info = msi.inspect_folder(data)
    import pandas as pd
    sheet = pd.read_csv(data / "sample_sheet.csv", dtype=str)
    rows = [{"sample_id": r.sample_id, "group": r.group, "slide": msi.slide_key(Path(r.imzml_negative).name),
             "section": int(r.section)} for r in sheet.itertuples()]
    spec = {"folder": str(data), "files": info["files"], "rows": rows, "control": "control", "case": "case",
            "matrix": "DAN", "title": "test run", "internal_standards": "splash_msi" if _supports_splash(cb) else "none"}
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
