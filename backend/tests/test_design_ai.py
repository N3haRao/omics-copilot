"""Design review (facts and recommendations from code, the model only explains, ticks and proposes) and AI analyses
(approved extra analyses run by an agent in a sandbox, after the standard run), on a CLN3-like layout."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from app import ai_analyses, design_review, msi
from app.config import settings
from app.llm.scripted import ScriptedLLM

from test_msi import fake_folder

SLIDES = ("slide_e", "slide_f", "slide_g", "slide_i", "slide_j", "slide_k")


def cln3_spec(tmp_path: Path) -> dict:
    d = fake_folder(tmp_path / "cln3", slides=SLIDES)
    info = msi.inspect_folder(d)
    rows = []
    for s in ("slide_e", "slide_f", "slide_g"):
        rows += [{"sample_id": f"{s[-1].upper()}_top", "group": "Control", "slide": s, "section": 1, "sex": "F"},
                 {"sample_id": f"{s[-1].upper()}_bottom", "group": "Knockout", "slide": s, "section": 2, "sex": "F"}]
    rows += [{"sample_id": "cKO-421", "group": "Control", "slide": "slide_i", "section": 1, "sex": "M"},
             {"sample_id": "cKO-422", "group": "Control", "slide": "slide_i", "section": 2, "sex": "M"},
             {"sample_id": "cKO-423", "group": "Knockout", "slide": "slide_j", "section": 1, "sex": "M"},
             {"sample_id": "cKO-424", "group": "Control", "slide": "slide_j", "section": 2, "sex": "M"},
             {"sample_id": "cKO-418", "group": "Knockout", "slide": "slide_k", "section": 1, "sex": "M"},
             {"sample_id": "cKO-420", "group": "Knockout", "slide": "slide_k", "section": 2, "sex": "M"}]
    return {"folder": str(d), "files": info["files"], "rows": rows, "control": "Control", "case": "Knockout",
            "species": "mouse", "tissue": "brain", "matrix": "DAN", "plane": "coronal",
            "description": "CLN3 knockout mouse brains, coronal sections around Bregma -1.6 to -2.2."}


def test_design_review_cln3(tmp_path):
    spec = cln3_spec(tmp_path)
    llm = ScriptedLLM([{"summary": "12 sections, 6 vs 6; slides I and K hold two of one group.",
                        "recommend": ["pair_cross_slide", "made_up_id"], "bregma": [-1.6, -2.2],
                        "extra_analyses": [{"title": "Sex by genotype", "why": "Sex is the same as run.",
                                            "plan": "Compare female and male pair differences per lipid class."}]}])
    r = design_review.review("msi", spec, [], llm)
    recs = {x["id"]: x for x in r["recommendations"]}
    # facts by code
    assert any("Slide slide_i: Control, Control" in f for f in r["facts"]) and any("Sex: F, M" in f for f in r["facts"])
    # cross-slide pairs: E/F/G/J within slide; I and K by position (I top with K top, I bottom with K bottom)
    rows = recs["pair_cross_slide"]["changes"]["rows"]
    pair = {x["sample_id"]: x["pair"] for x in rows}
    assert pair["cKO-421"] == pair["cKO-418"] and pair["cKO-422"] == pair["cKO-420"] and pair["cKO-423"] == pair["cKO-424"]
    assert pair["E_top"] == pair["E_bottom"] and len(set(pair.values())) == 6
    assert recs["pair_cross_slide"]["default"] and recs["sex_strata"]["kind"] == "info"
    # the bregma range from the description, validated; the neutral guide ticked because the study is CLN3
    assert recs["bregma"]["changes"] == {"bregma": [-1.6, -2.2]} and recs["bregma"]["default"]
    assert recs["guide_neutral"]["default"] and recs["guide_neutral"]["changes"] == {"guide": "neutral"}
    assert "made_up_id" not in recs
    assert r["extra_analyses"] == [{"id": "extra_1", "title": "Sex by genotype", "why": "Sex is the same as run.",
                                    "plan": "Compare female and male pair differences per lipid class.", "approved": False}]
    # applying the pairs makes the setup pass, and paired
    spec2 = {**spec, "rows": rows, "bregma": [-1.6, -2.2], "guide": "neutral"}
    text = " ".join(x["text"] for x in msi.check(spec2)["lines"])
    assert "Compared in 6 pairs (2 across slides)" in text and "within each sex" in text and "-1.6" in text   # 3 pairs per sex
    few = {**spec2, "rows": [r for r in spec2["rows"] if r["sample_id"] not in ("E_top", "E_bottom")]}
    assert "within M (exploratory)" in " ".join(x["text"] for x in msi.check(few)["lines"])                # females: 2 pairs
    bad = {**spec, "rows": [dict(x, pair="P1") if x["sample_id"] == "cKO-421" else x for x in spec["rows"]]}
    assert not msi.check(bad)["ok"]
    # without a model: facts and rules still there
    r0 = design_review.review("msi", spec, [], ScriptedLLM([RuntimeError("down")]))
    assert r0["recommendations"] and "not available" in r0["note"]


def test_job_writes_pairs_sex_bregma_guide(tmp_path, monkeypatch):
    spec = cln3_spec(tmp_path)
    rows = design_review._cross_slide_pairs(spec, design_review.msi_facts(spec))
    spec.update(rows=rows, bregma=[-1.6, -2.2], guide="neutral",
                extra_analyses=[{"id": "extra_1", "title": "Sex by genotype", "why": "w", "plan": "p", "approved": True},
                                {"id": "extra_2", "title": "not approved", "why": "w", "plan": "p", "approved": False}])
    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(msi.msi_jobs._pool, "submit", lambda *a, **k: None)
    job = msi.msi_jobs.start(spec)
    d = tmp_path / "home" / "msi" / "jobs" / job["id"]
    import csv
    import yaml
    sheet = list(csv.DictReader(open(d / "sample_sheet.csv")))
    assert {"pair", "sex"} <= set(sheet[0]) and sheet[0]["sex"] == "F"
    p = yaml.safe_load((d / "params.yaml").read_text())
    assert p["regions"] == {"atlas_plane": "coronal", "ap_search_bregma_mm": [-1.6, -2.2], "guide": "neutral"}
    assert [x["id"] for x in job["extra_analyses"]] == ["extra_1"] and job["ai_model"] == "local"


def fake_run(d: Path) -> Path:
    rd = d / "runs" / "r1"
    (rd / "MS08_differential" / "negative").mkdir(parents=True)
    (rd / "MS01_validate_inputs").mkdir(parents=True)
    (rd / "MS01_validate_inputs" / "design.json").write_text(json.dumps({"control": "Control", "case": "Knockout"}))
    with gzip.open(rd / "MS08_differential" / "negative" / "unit_values.csv.gz", "wt") as f:
        f.write("unit,feature,value,region,kind,group\n")
        for i, g in enumerate(["Control"] * 3 + ["Knockout"] * 3):
            f.write(f"u{i},class:Sulfatide,{10 - 3 * (g == 'Knockout') + i * 0.1},whole,class,{g}\n")
    (rd / "MS05_normalize" / "negative").mkdir(parents=True)
    (rd / "MS05_normalize" / "negative" / "matrix_norm.h5ad").write_bytes(b"big")    # left out of the copy
    return rd


def test_ai_agent_runs_in_a_sandbox(tmp_path):
    rd = fake_run(tmp_path)
    code = ("import pandas as pd\nv = pd.read_csv('run/MS08_differential/negative/unit_values.csv.gz')\n"
            "m = v.groupby('group')['value'].mean()\nm.to_csv('outputs/means.csv')\nprint(m.round(2).to_dict())\n")
    answers = [{"thought": "look", "action": "list_files", "path": "run"},
               {"thought": "compute", "action": "run_python", "code": code, "description": "group means"},
               {"thought": "done", "action": "finish", "summary": "Sulfatide is lower in Knockout.",
                "findings": ["Control 10.1, Knockout 7.4"], "caveats": ["n = 3 per group"], "files": ["outputs/means.csv", "outputs/nope.csv"]}]
    x = {"id": "extra_1", "title": "Sulfatide by group", "why": "w", "plan": "p"}
    (tmp_path / "ai" / "extra_1").mkdir(parents=True)
    (tmp_path / "ai" / "extra_1" / "result.json").write_text(json.dumps({**x, "status": "queued"}))
    res = ai_analyses.Runner()._one("msi", tmp_path, rd, x, "local", "CLN3 study", llm=ScriptedLLM(answers))
    assert res["status"] == "done", res
    assert res["files"] == ["outputs/means.csv"] and res["findings"] == ["Control 10.1, Knockout 7.4"]
    run_step = next(s for s in res["steps"] if s["action"] == "run_python")
    assert run_step["ok"] and "Knockout" in run_step["result"] and run_step["code"] == code
    listed = next(s for s in res["steps"] if s["action"] == "list_files")["result"]
    assert "unit_values.csv.gz" in listed and "matrix_norm.h5ad" not in listed        # big binaries are not copied
    assert (rd / "MS05_normalize" / "negative" / "matrix_norm.h5ad").exists()        # the original run untouched
    assert ai_analyses.safe_file(tmp_path, "extra_1", "outputs/means.csv").exists()
    with pytest.raises(KeyError):
        ai_analyses.safe_file(tmp_path, "extra_1", "run/MS01_validate_inputs/design.json")
    with pytest.raises(KeyError):
        ai_analyses.safe_file(tmp_path, "extra_1", "../result.json")
    # a model that stops: the analysis is marked failed, not stuck
    (tmp_path / "ai" / "extra_2").mkdir(parents=True)
    (tmp_path / "ai" / "extra_2" / "result.json").write_text(json.dumps({**x, "id": "extra_2", "status": "queued"}))
    bad = ai_analyses.Runner()._one("msi", tmp_path, rd, {**x, "id": "extra_2"}, "local", "", llm=ScriptedLLM([RuntimeError("gone")]))
    assert bad["status"] == "failed" and "stopped answering" in bad["error"]
