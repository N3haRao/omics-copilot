"""Single-cell RNA-seq on the site: inputs, the setup assistant, checks, runs of the scrna module, results and the chat.

The end-to-end test runs the code bank's scrna module for real; it needs the module's R
(SCRNA_RSCRIPT=<.../envs/scrna/bin/Rscript>) and is skipped without it.
"""

import csv
import gzip
import io
import json
import os
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import singlecell as sc
from app.config import settings
from app.llm.base import LLMUnavailable
from app.llm.scripted import ScriptedLLM

REAL_R = os.environ.get("SCRNA_RSCRIPT")


def write_10x(folder: Path, counts: np.ndarray, genes: list[str], gz: bool, nested: bool = False):
    d = folder / "outs" / "filtered_feature_bc_matrix" if nested else folder
    d.mkdir(parents=True)
    rows, cols = np.nonzero(counts)
    body = "%%MatrixMarket matrix coordinate integer general\n%\n" + f"{counts.shape[0]} {counts.shape[1]} {len(rows)}\n" + \
        "".join(f"{r + 1} {c + 1} {counts[r, c]}\n" for r, c in zip(rows, cols))
    feats = "".join(f"ENSG{i:011d}\t{g}\tGene Expression\n" for i, g in enumerate(genes))
    bcs = "".join(f"CELL{i:05d}-1\n" for i in range(counts.shape[1]))
    for name, text in (("matrix.mtx", body), ("features.tsv", feats), ("barcodes.tsv", bcs)):
        if gz:
            with gzip.open(d / (name + ".gz"), "wt") as f:
                f.write(text)
        else:
            (d / name).write_text(text)


def simulate(root: Path, n_cells=(300, 260), seed=3) -> dict:
    """4 samples (2 donors x ctrl / stim), 2 cell types with markers, 30 genes up in stim, mitochondrial genes."""
    rng = np.random.default_rng(seed)
    mt = [f"MT-G{i}" for i in range(13)]
    genes = mt + [f"AMARK{i}" for i in range(40)] + [f"BMARK{i}" for i in range(40)] + [f"ISG{i}" for i in range(30)] + \
        [f"GENE{i}" for i in range(900)]
    base = rng.gamma(0.6, 1 / 0.6, len(genes))
    idx = {g: i for i, g in enumerate(genes)}
    out = {}
    for donor in (1, 2):
        for stim in (False, True):
            s = f"d{donor}_{'stim' if stim else 'ctrl'}"
            cells = []
            for t, n in zip("AB", n_cells):
                p = base.copy()
                for i in range(40):
                    p[idx[f"{t}MARK{i}"]] *= 10
                if stim:
                    for i in range(30):
                        p[idx[f"ISG{i}"]] *= 4
                p[:13] = 0
                p = p / p.sum() * 0.97
                p[:13] = 0.03 / 13
                lib = rng.lognormal(np.log(2500), 0.3, n)
                cells.append(rng.poisson(np.outer(p, lib)))
            out[s] = (np.hstack(cells), genes)
    for i, (s, (m, g)) in enumerate(out.items()):
        write_10x(root / s, m, g, gz=i % 2 == 0, nested=i == 1)
    return out


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setenv("FASTQ_INCOMING_DIR", str(tmp_path / "incoming"))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    if not REAL_R:
        monkeypatch.delenv("SCRNA_RSCRIPT", raising=False)
    sc._r_ok.clear()
    folder = tmp_path / "incoming" / "pbmc_10x"
    simulate(folder)
    return {"tmp": tmp_path, "folder": folder, "token": "incoming:pbmc_10x"}


SAMPLES = ["d1_ctrl", "d1_stim", "d2_ctrl", "d2_stim"]
GROUPS = {s: s.split("_")[1] for s in SAMPLES}
DONORS = {s: s.split("_")[0] for s in SAMPLES}


def spec(**kw):
    return {"server": "incoming:pbmc_10x", "groups": GROUPS, "reference_level": "ctrl", "test_level": "stim",
            "annotation_reference": "auto", **kw}


def test_inspect_finds_every_10x_layout(env):
    info = sc.inspect({"server": env["token"]})
    assert [s["sample"] for s in info["samples"]] == SAMPLES
    assert {s["cells"] for s in info["samples"]} == {560} and info["kind"] == "tenx"
    (env["folder"] / "notes").mkdir()
    assert sc.inspect({"server": env["token"]})["skipped"] == ["notes"]
    with pytest.raises(sc.ScError, match="No 10x sample"):
        sc.inspect_folder(env["folder"] / "notes")


def test_uploaded_zip_of_sample_folders(env):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in env["folder"].rglob("*"):
            if p.is_file():
                z.write(p, "myexp/" + str(p.relative_to(env["folder"])))
    buf.seek(0)
    up = sc.save_upload("myexp.zip", buf)
    info = sc.inspect({"upload_id": up["upload_id"]})
    assert [s["sample"] for s in info["samples"]] == SAMPLES          # the one top folder is stepped into
    with pytest.raises(sc.ScError, match=r"\.zip with one folder per sample"):
        sc.save_upload("counts.csv", io.BytesIO(b"x"))


def test_checks(env):
    c = sc.check(spec())
    assert not c["ok"] and "single-cell R is not installed" in c["lines"][0]["text"]      # no R on this machine
    lines = {l["text"] for l in c["lines"] if l["status"] != "fail"}
    assert any("stim (2 samples) vs ctrl (2 samples)" in t for t in lines)
    c = sc.check(spec(donors=DONORS))
    assert any("paired design" in l["text"] for l in c["lines"])
    c = sc.check(spec(donors={s: ("a" if GROUPS[s] == "ctrl" else "b") for s in SAMPLES}))
    assert any("cannot be told apart" in l["text"] and l["status"] == "fail" for l in c["lines"])
    one = {**GROUPS, "d2_ctrl": "other", "d2_stim": "other2"}
    c = sc.check(spec(groups=one))
    assert any(l["status"] == "note" and "at least 2 samples per group" in l["text"] for l in c["lines"])
    c = sc.check(spec(groups={**GROUPS, "d1_ctrl": ""}, settings={"cluster_resolution": 9, "methods": "edgeR"}))
    fails = " ".join(l["text"] for l in c["lines"] if l["status"] == "fail")
    assert "No group for: d1_ctrl" in fails and "cluster_resolution" in fails and "methods" in fails


def test_assistant_proposal_is_checked(env):
    samples = [{"sample": s} for s in SAMPLES]
    llm = ScriptedLLM([{"reply": "Paired PBMC samples; Monaco reference.", "groups": GROUPS, "donors": DONORS,
                        "reference_level": "ctrl", "test_level": "stim", "organism": "human", "annotation_reference": "monaco_immune",
                        "settings": {"cluster_resolution": 0.8, "exclude_samples": ["d1_ctrl"]}}])
    a = sc.assist(samples, [{"role": "user", "text": "PBMCs from 2 donors, ctrl vs IFN; cluster resolution 0.8"}], llm=llm)
    assert a["groups"] == GROUPS and a["donors"] == DONORS and a["annotation_reference"] == "monaco_immune"
    assert a["settings"] == {"cluster_resolution": 0.8} and "exclude_samples" in a["notes"][0]       # cannot leave samples out
    assert "d1_ctrl" in llm.calls[0]["user"] and "IFN" in llm.calls[0]["user"]
    bad = ScriptedLLM([{"reply": "?", "groups": GROUPS, "reference_level": "treated", "test_level": "stim", "annotation_reference": "made_up"}])
    a = sc.assist(samples, [], llm=bad)
    assert a["reference_level"] is None and a["annotation_reference"] == "auto" and a["notes"]
    a = sc.assist(samples, [], llm=ScriptedLLM([LLMUnavailable("offline")]))
    assert a["origin"] == "rules" and a["groups"] == GROUPS and a["donors"] == DONORS and "not available" in a["reply"]
    assert a["reference_level"] == "ctrl" and a["test_level"] == "stim"


@pytest.mark.parametrize("names,groups,control,donors", [
    (["donor101_ctrl", "donor101_stim", "donor1015_ctrl", "donor1015_stim"], ["ctrl", "stim", "ctrl", "stim"], "ctrl", None),
    (["KO-1", "KO-2", "WT-1", "WT-2"], ["KO", "KO", "WT", "WT"], "WT", None),
    (["p1.pre.lung", "p1.post.lung", "p2.pre.lung", "p2.post.lung"], ["pre", "post", "pre", "post"], "pre", None),
])
def test_group_rules_from_sample_names(names, groups, control, donors):
    r = sc._rules(names, {})
    assert [r["groups"][n] for n in names] == groups and r["control"] == control
    if "donor101_ctrl" in names:
        assert r["donors"] == {n: n.split("_")[0] for n in names}
    if "p1.pre.lung" in names:
        assert r["donors"] == {n: n.split(".")[0] for n in names}


def test_cell_type_claims():
    per = [{"cluster": "1", "cell_type": "Monocytes"}, {"cluster": "2", "cell_type": "B cells"}]
    assert sc.celltype_problems("Cluster 1 looks like dendritic cells.", per) == ["cluster 1: the code bank labelled it Monocytes, not dendritic cells"]
    assert sc.celltype_problems("Cluster 2 is B cells, with MS4A1 high.", per) == []
    assert sc.celltype_problems("Cluster 1 has 500 cells.", per) == []


def fake_finished(env, job_id="20260101-000000-aaaaaa"):
    d = sc.root() / job_id
    rd = d / "runs" / "20260101-000000_stim_vs_ctrl"
    for s in ("SC02_cell_qc", "SC07_cell_types", "SC09_pseudobulk_de"):
        (rd / s).mkdir(parents=True)
    (rd / "run_summary.json").write_text(json.dumps({"status": "success", "cells": {"input": 1000, "after_qc": 950, "doublets": 20, "final": 930},
                                                     "n_clusters": 2, "cell_types": {"Monocytes": 600, "B cells": 330}, "cell_type_reference": "Monaco",
                                                     "composition": {"tested": True, "significant": []},
                                                     "pseudobulk_de": {"tested": True, "significance_rule": "padj < 0.05",
                                                                       "cell_types": {"Monocytes": {"n_significant": 3, "n_up": 3, "n_down": 0}}}}))
    (rd / "SC02_cell_qc" / "qc_summary.json").write_text(json.dumps({"flags": [{"sample_id": "d2_ctrl", "flag": "few_cells", "message": "d2_ctrl keeps 90 cells."}]}))
    with open(rd / "SC07_cell_types" / "cell_types_per_cluster.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cluster", "cell_type", "fraction", "n_cells", "second"])
        w.writerows([["1", "Monocytes", 0.9, 600, ""], ["2", "B cells", 0.95, 330, ""]])
    with open(rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cell_type", "gene", "gene_id", "baseMean", "log2FoldChange", "padj", "pvalue", "significant", "direction"])
        w.writerows([["Monocytes", "ISG15", "E1", 100, 4.1, 1e-9, 1e-11, "TRUE", "up"], ["Monocytes", "ACTB", "E2", 900, 0.01, 0.9, 0.8, "FALSE", "not significant"],
                     ["B cells", "ISG15", "E1", 50, 3.0, 1e-5, 1e-7, "TRUE", "up"]])
    (rd / "SC09_pseudobulk_de" / "pseudobulk_de_significant.csv").write_text("cell_type,gene,log2FoldChange,padj\nMonocytes,ISG15,4.1,1e-9\n")
    (rd / "SC07_cell_types" / "sc.rds").write_bytes(b"RDS")
    (d / "job.json").write_text(json.dumps({"id": job_id, "kind": "scrna", "status": "success", "created": "2026", "samples": SAMPLES,
                                            "groups": GROUPS, "donors": {}, "config": {"reference_level": "ctrl", "test_level": "stim"}}))
    return job_id


def test_results_and_downloads(env):
    jid = fake_finished(env)
    ov = sc.overview(jid)
    assert ov["headline"][0].startswith("**930** of 1,000 cells") and "2 cell types" in ov["headline"][1]
    assert "Monocytes** 3 up / 0 down" in ov["headline"][3]
    t = sc.de_table(jid, "Monocytes", only_significant=True)
    assert [r["gene"] for r in t["rows"]] == ["ISG15"] and t["total"] == 1
    assert sc.de_table(jid, "Monocytes", q="act")["rows"][0]["gene"] == "ACTB"
    with pytest.raises(KeyError):
        sc.safe_file(jid, "../job.json")
    z = zipfile.ZipFile(sc.bundle(jid))
    assert not any(n.endswith("sc.rds") for n in z.namelist())                    # the object downloads on its own
    from app.main import app
    with TestClient(app) as c:
        assert c.get(f"/api/sc/jobs/{jid}/object").content == b"RDS"
        assert c.get("/api/sc/jobs/nope").status_code == 404
        types = {t["id"]: t for t in c.get("/api/data-types").json()}
        assert types["bulk"]["status"] == "ready" and types["scrna"]["status"] == "not_installed" and types["cutrun"]["status"] == "coming"
        r = c.post("/api/sc/jobs", json=spec())
        assert r.status_code == 422 and "not installed" in r.json()["detail"]


def test_chat_answers_from_results_and_labels_its_own_findings(env):
    jid = fake_finished(env)
    llm = ScriptedLLM([{"answer": "ISG15 is up in monocytes (log2FC 4.1). Cluster 2 looks like plasma cells. Sample d1_ctrl is an outlier.",
                        "files": ["SC09_pseudobulk_de/pseudobulk_de_all.csv"]},
                       {"answer": "Cluster 1 is Monocytes; d2_ctrl kept few cells.", "files": []}])
    t = sc.chat(jid, "what changes in monocytes?", llm=llm)["transcript"]
    assert [m["role"] for m in t] == ["user", "assistant", "guardrail"]
    assert "cluster 2: the code bank labelled it B cells, not plasma cells" in t[2]["text"] and "d1_ctrl: not flagged" in t[2]["text"]
    ctx = json.loads(llm.calls[0]["user"])
    assert list(ctx["results"]["cell_type_lookup"]) == ["Monocytes"] and ctx["results"]["cell_type_lookup"]["Monocytes"]["up"] == ["ISG15 (4.1)"]
    assert llm.calls[0]["max_tokens"] == 700
    t = sc.chat(jid, "and cluster 1?", llm=llm)["transcript"]
    assert t[-1]["role"] == "assistant"                                            # agrees with the code bank: no label


@pytest.mark.skipif(not REAL_R, reason="set SCRNA_RSCRIPT to the scrna module's Rscript (codebank/scrna/install/install_scrna.sh)")
def test_end_to_end_run(env):
    import time
    sc._r_ok.clear()
    assert sc.status()["available"]
    job = sc.sc_jobs.start(spec(donors=DONORS, annotation_reference="none"))
    for _ in range(900):
        j = sc.sc_jobs.load(job["id"])
        if j["status"] in sc.FINAL:
            break
        time.sleep(1)
    ov = sc.overview(job["id"])
    assert j["status"] == "success", (j.get("error"), ov.get("log_tail"))
    assert ov["progress"] == 100 and all(s["status"] == "success" for s in ov["steps"])
    assert ov["config"]["covariates"] == ["donor"] and ov["summary"]["cells"]["input"] == 2240
    isg = [r for r in sc.de_table(job["id"], ov["cell_types_per_cluster"][0]["cell_type"], q="ISG", only_significant=True)["rows"]]
    assert len(isg) >= 20                                                          # the planted response
    assert any(f["path"].endswith("umap_cell_types.png") for f in ov["figures"])


def test_chat_context_fits_the_model_window_and_looks_up_what_is_asked(env):
    """Qwen's window is 8k tokens: a big run's context once overflowed it, and the model lost the data and looped."""
    jid = fake_finished(env)
    rd = sc.run_dir(sc.root() / jid)
    types = ["CD4+ T cells", "Monocytes", "B cells", "NK cells", "CD8+ T cells", "mixed (CD4+ T cells)"]
    with open(rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cell_type", "gene", "gene_id", "baseMean", "log2FoldChange", "padj", "pvalue", "significant", "direction"])
        for ct in types:
            for i in range(3000):
                g = "ISG15" if i == 0 else f"GENE{i}-ENSG{i:011d}"
                w.writerow([ct, g, "E", 100, 3.0 if i < 400 else 0.1, 1e-6 * (i + 1) if i < 400 else 0.5, 1e-8, "TRUE" if i < 400 else "FALSE",
                            "up" if i < 400 else "not significant"])
    summ = json.loads((rd / "run_summary.json").read_text())
    (rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json").write_text(json.dumps({"tested": True, "significance_rule": "padj < 0.05", "cell_types": {
        ct: {"n_significant": 400 - 10 * i, "n_up": 400 - 10 * i, "n_down": 0, "n_cells": 1000, "top_up": [f"GENE{j}-ENSG{j:011d}" for j in range(10)],
             "top_down": [], "covariates_used": "donor"} for i, ct in enumerate(types)}}))
    (rd / "run_summary.json").write_text(json.dumps(summ))
    for q in ("Which cell types respond most to interferon?", "Is ISG15 up in B cells?", "What changes in monocytes and in NK cells?"):
        ctx = sc.chat_context(jid, q)
        assert len(json.dumps(ctx, default=str)) <= sc.CHAT_BUDGET_CHARS
        assert ctx["de_ranking"][0]["cell_type"] == "CD4+ T cells" and len(ctx["de_ranking"]) == 6
    ctx = sc.chat_context(jid, "Is ISG15 up in B cells?")
    assert {r["cell_type"] for r in ctx["gene_lookup"]["ISG15"]} == set(types)
    assert list(ctx["cell_type_lookup"]) == ["B cells"]
    assert "gene_lookup" not in sc.chat_context(jid, "Is it up in B cells?")      # "it", "up", "in" are not genes


def test_a_looping_answer_is_shortened():
    loop = "ISG15 is up. " + "Wait, the data has no B cells section. Let me check again. " * 6
    out = sc.dedupe_answer(loop)
    assert out.count("Let me check again") == 1 and out.endswith("was shortened.)")
    assert sc.dedupe_answer("A is up. B is down.") == "A is up. B is down."


def test_a_wrong_ranking_claim_is_labelled(env):
    jid = fake_finished(env)
    rd = sc.run_dir(sc.root() / jid)
    (rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json").write_text(json.dumps({"tested": True, "cell_types": {
        "Monocytes": {"n_significant": 1103, "n_up": 731, "n_down": 372}, "CD4+ T cells": {"n_significant": 274, "n_up": 247, "n_down": 27},
        "mixed (CD4+ T cells)": {"n_significant": 22, "n_up": 21, "n_down": 1}}}))
    ctx = sc.chat_context(jid, "Which cell types respond most?")
    assert ctx["which_respond_most"].startswith("Ranked by number of significant genes (most first): 1. Monocytes: 1,103")
    wrong = "CD4+ T cells respond most to interferon, with 274 significant genes, the highest number among all cell types."
    llm = ScriptedLLM([{"answer": wrong}, {"answer": "Monocytes respond most (1,103 significant genes), then CD4+ T cells (274)."}])
    t = sc.chat(jid, "Which cell types respond most to interferon?", llm=llm)["transcript"]
    assert t[-1]["role"] == "guardrail" and "puts Monocytes first (1,103)" in t[-1]["text"] and "CD4+ T cells has 274" in t[-1]["text"]
    t = sc.chat(jid, "and again?", llm=llm)["transcript"]
    assert t[-1]["role"] == "assistant"                                               # right: no label
    assert sc.ranking_problems("CD4+ T cells do not respond most.", list(json.loads(
        (rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json").read_text())["cell_types"].items())) == []


def test_assistant_fills_donors_from_names_and_changes_only_asked_settings():
    names = [f"donor{d}_{g}" for d in (101, 1015, 1016) for g in ("ctrl", "stim")]
    every = {"cluster_resolution": 0.5, "padj_cutoff": 0.05, "log2fc_cutoff": 1, "max_mito_pct": 10, "annotation_label": "main",
             "doublet_method": "scdblfinder", "normalisation": "lognormalize"}
    answer = lambda: ScriptedLLM([{"reply": "Paired design.", "groups": {n: n.split("_")[1] for n in names}, "donors": {},  # noqa: E731
                                   "reference_level": "ctrl", "test_level": "stim", "annotation_reference": "monaco", "settings": dict(every)}])
    samples = [{"sample": n} for n in names]
    r = sc.assist(samples, [{"role": "user", "text": "PBMCs before and after interferon"}], {}, llm=answer())
    assert r["donors"] == {n: n.split("_")[0] for n in names}                       # paired by donor, from the names
    assert r["settings"] == {}                                                       # defaults are not changes; mito was not asked for
    assert any("not asked for" in n for n in r["notes"]) and any("paired design" in n for n in r["notes"])
    r = sc.assist(samples, [{"role": "user", "text": "Use a mitochondrial limit of 10%."}], {"settings": {"padj_cutoff": 0.05}}, llm=answer())
    assert r["settings"] == {"max_mito_pct": 10.0}                                   # asked for; the stale default is dropped
    unpaired = [f"mouse{i}_{g}" for i, g in enumerate(["ko", "ko", "wt", "wt"])]
    llm = ScriptedLLM([{"reply": "", "groups": {n: n.split("_")[1] for n in unpaired}, "donors": {}, "reference_level": "wt",
                        "test_level": "ko", "annotation_reference": "auto", "settings": {}}])
    assert sc.assist([{"sample": n} for n in unpaired], [{"role": "user", "text": "KO vs WT"}], {}, llm=llm)["donors"] == {}   # no pairs: none
