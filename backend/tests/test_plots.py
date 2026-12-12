"""Data for the interactive plots: read from the code bank's tables, nothing recomputed."""
from __future__ import annotations

import csv
import gzip
import json
import random

import pytest
from fastapi.testclient import TestClient

from app import plots
from app import singlecell as sc
from app.config import settings
from tests.test_singlecell import env, fake_finished  # noqa: F401  (fixture)


def test_cutoffs_from_rule():
    assert plots.cutoffs("padj < 0.05 and |shrunken log2FC| > 1") == {"padj_cutoff": 0.05, "log2fc_cutoff": 1.0}
    assert plots.cutoffs("padj < 0.1 and |log2FC| > 0.58") == {"padj_cutoff": 0.1, "log2fc_cutoff": 0.58}
    assert plots.cutoffs("padj < 0.01") == {"padj_cutoff": 0.01, "log2fc_cutoff": 0.0}
    assert plots.cutoffs(None) == {"padj_cutoff": 0.05, "log2fc_cutoff": 0.0}


def _bulk_run(tmp_path):
    rd = tmp_path / "run"
    (rd / "04_differential_expression").mkdir(parents=True)
    (rd / "03_exploratory").mkdir()
    with open(rd / "04_differential_expression" / "de_results_all.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["gene_id", "gene_symbol", "gene_name", "baseMean", "log2FoldChange", "pvalue", "padj", "significant", "direction"])
        w.writerows([["ENSG1", "FKBP5", "FK506 binding protein 5", 812.3, 3.2, 1e-40, 0, "TRUE", "up"],
                     ["ENSG2", "", "", 10.0, -1.5, 0.001, 0.02, "TRUE", "down"],
                     ["ENSG3", "ACTB", "actin beta", 50000, 0.01, 0.9, "NA", "FALSE", ""],
                     ["ENSG4", "ZERO", "", 0, "NA", "NA", "NA", "FALSE", ""]])
    (rd / "04_differential_expression" / "de_summary.json").write_text(json.dumps(
        {"significance_rule": "padj < 0.1 and |shrunken log2FC| > 0.5", "padj_cutoff": 0.1, "log2fc_cutoff": 0.5}))
    (rd / "03_exploratory" / "pca_coordinates.csv").write_text(
        "sample_id,dex,cell,PC1,PC2,PC3\nS1,trt,N61311,-12.5,3.1,0.2\nS2,untrt,N61311,11.9,-2.8,0.1\nS3,trt,N052611,-10.1,-4.0,1.5\n")
    (rd / "03_exploratory" / "pca_variance.csv").write_text("PC,percent_variance,cumulative_percent\nPC1,61.2,61.2\nPC2,18.4,79.6\nPC3,6.1,85.7\n")
    return rd


def test_bulk_de_points(tmp_path):
    d = plots.bulk_de(_bulk_run(tmp_path))
    assert d["n"] == 3                                              # the untested gene (no fold change) is left out
    assert d["label"] == ["FKBP5", "ENSG2", "ACTB"]                 # symbol, or the ID when there is none
    assert d["padj"] == [0.0, 0.02, None] and d["direction"] == ["up", "down", ""]
    assert d["name"][0] == "FK506 binding protein 5"
    assert (d["padj_cutoff"], d["log2fc_cutoff"]) == (0.1, 0.5)
    json.dumps(d, allow_nan=False)                                  # valid JSON: no NaN


def test_bulk_pca_points(tmp_path):
    d = plots.bulk_pca(_bulk_run(tmp_path))
    assert d["samples"] == ["S1", "S2", "S3"] and list(d["pcs"]) == ["PC1", "PC2", "PC3"]
    assert d["pcs"]["PC1"] == [-12.5, 11.9, -10.1]
    assert d["metadata"] == {"dex": ["trt", "untrt", "trt"], "cell": ["N61311", "N61311", "N052611"]}
    assert d["percent_variance"]["PC2"] == 18.4


def _cells(env, jid, n=50):
    rd = sc.run_dir(sc._job_dir(jid))
    (rd / "SC05_clusters").mkdir(exist_ok=True)
    rng = random.Random(0)
    with gzip.open(rd / "SC05_clusters" / "cells.csv.gz", "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cell", "sample", "group", "cluster", "UMAP_1", "UMAP_2"])
        for i in range(n):
            s = sc_samples[i % 4]
            w.writerow([f"c{i}", s, s.split("_")[1], "1" if i % 3 else "2", round(rng.gauss(0, 3), 4), round(rng.gauss(0, 3), 4)])
    return rd


sc_samples = ["d1_ctrl", "d1_stim", "d2_ctrl", "d2_stim"]


def test_sc_umap_points(env):  # noqa: F811
    jid = fake_finished(env)
    _cells(env, jid)
    plots._umap.cache_clear()
    d = plots.sc_umap(jid)
    assert d["n_cells"] == d["n_total"] == 50 and len(d["x"]) == 50
    ct = d["colour_by"]["cell_type"]
    assert set(ct["levels"]) == {"Monocytes", "B cells"} and ct["levels"][0] == "Monocytes"   # biggest first
    cl = d["colour_by"]["cluster"]
    for i in range(50):                                             # each cell takes its cluster's label
        assert ct["levels"][ct["codes"][i]] == {"1": "Monocytes", "2": "B cells"}[cl["levels"][cl["codes"][i]]]
    assert d["colour_by"]["group"]["levels"] == ["ctrl", "stim"]
    assert len(d["colour_by"]["sample"]["levels"]) == 4


def test_sc_umap_subsamples_large_runs(env, monkeypatch):  # noqa: F811
    jid = fake_finished(env)
    _cells(env, jid, n=300)
    plots._umap.cache_clear()
    monkeypatch.setattr(plots, "MAX_CELLS", 100)
    d = plots.sc_umap(jid)
    assert d["n_cells"] == 100 and d["n_total"] == 300 and len(d["colour_by"]["cluster"]["codes"]) == 100
    plots._umap.cache_clear()


def test_sc_de_points_and_routes(env):  # noqa: F811
    jid = fake_finished(env)
    _cells(env, jid, n=400)
    plots._umap.cache_clear()
    d = plots.sc_de(jid, "Monocytes")
    assert d["label"] == ["ISG15", "ACTB"] and d["direction"] == ["up", ""] and d["cell_type"] == "Monocytes"
    assert d["padj_cutoff"] == 0.05
    with pytest.raises(KeyError):
        plots.sc_de(jid, "Platelets")
    from app.main import app
    with TestClient(app) as c:
        r = c.get(f"/api/sc/jobs/{jid}/plot/de", params={"cell_type": "B cells"})
        assert r.status_code == 200 and r.json()["label"] == ["ISG15"]
        assert c.get(f"/api/sc/jobs/{jid}/plot/de", params={"cell_type": "Platelets"}).status_code == 404
        r = c.get(f"/api/sc/jobs/{jid}/plot/umap", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip" and r.json()["n_cells"] == 400
        assert c.get("/api/sc/jobs/nope/plot/umap").status_code == 404


def test_bulk_routes(tmp_path, monkeypatch):
    rd = _bulk_run(tmp_path)
    import app.main as m
    monkeypatch.setattr(m, "_run_dir_or_404", lambda job_id: rd)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    with TestClient(m.app) as c:
        assert c.get("/api/runs/x/plot/de").json()["n"] == 3
        assert c.get("/api/runs/x/plot/pca").json()["samples"] == ["S1", "S2", "S3"]
    (rd / "03_exploratory" / "pca_coordinates.csv").unlink()
    with TestClient(m.app) as c:
        assert c.get("/api/runs/x/plot/pca").status_code == 404
