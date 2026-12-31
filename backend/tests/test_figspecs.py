"""Interactive figures: each builder reads the table a code bank figure is drawn from and returns the same numbers."""
from __future__ import annotations

import gzip
import json
import math
from pathlib import Path

import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient

from app import codebank, figspecs as F, results, singlecell
from app.config import settings
from tests.test_singlecell import env, fake_finished  # noqa: F401  (fixture)

# Figures drawn from R objects, with no table to redraw them from: these stay images
# since code bank v0.9.0 every figure has its table; the velocity streamlines are drawn by scVelo (no points to hover),
# their interactive companion is the velocity pseudotime map
PNG_ONLY: set[str] = {"SC11_velocity/velocity_stream_cell_types.png"}


def test_every_code_bank_figure_is_interactive_or_listed_as_image_only():
    paths = [p for group in results.FIGURES.values() for p, *_ in group] + [p for p, *_ in singlecell.FIGURES]
    man = codebank.manifest()
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "figures" and isinstance(v, list):
                    paths.extend(f["path"] for f in v if isinstance(f, dict) and str(f.get("path", "")).endswith(".png"))
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(man)
    assert len(paths) > 30
    missing = [p for p in paths if p not in PNG_ONLY and F.builder_for(p) is None]
    assert not missing, f"no interactive version and not listed as image-only: {missing}"
    for p in ["06_enrichment/HALLMARK/gsea_barplot.png", "06_enrichment/GO_BP/ora_up_dotplot.png",
              "C02_compare_genes/a_vs_b/fc_scatter.png", "C03_rrho/a_vs_b/rrho_map.png",
              "C04_compare_pathways/H/a_vs_b/nes_scatter.png", "S03_splicing_enrichment/H/ora_SE_dotplot.png"]:
        assert F.builder_for(p) is not None, p


# ---- a small bulk run -------------------------------------------------------------------------------------------
@pytest.fixture()
def run(tmp_path):
    rd = tmp_path / "run"
    rng = np.random.default_rng(0)
    samples = [f"S{i}" for i in range(1, 7)]
    group = ["ctrl", "trt"] * 3
    for d in ("01_validate_inputs", "02_qc", "03_exploratory", "04_differential_expression", "05_de_plots", "06_enrichment/H"):
        (rd / d).mkdir(parents=True)
    (rd / "01_validate_inputs" / "resolved_params.yaml").write_text(yaml.safe_dump({
        "condition": "treatment", "reference_level": "ctrl", "test_level": "trt", "covariates": ["batch"], "min_count": 10,
        "min_samples": 3, "n_heatmap_genes": 5, "padj_cutoff": 0.05, "log2fc_cutoff": 1, "enrichment_padj_cutoff": 0.05}))
    (rd / "01_validate_inputs" / "metadata_validated.csv").write_text(
        "sample_id,treatment,batch\n" + "".join(f"{s},{g},b{i % 2}\n" for i, (s, g) in enumerate(zip(samples, group))))
    genes = [f"G{i}" for i in range(200)]
    counts = rng.poisson(50, size=(200, 6))
    counts[:20] = 0                                            # removed by the low-count filter
    (rd / "01_validate_inputs" / "counts_validated.csv").write_text(
        "gene_id," + ",".join(samples) + "\n" + "".join(f"{g}," + ",".join(map(str, r)) + "\n" for g, r in zip(genes, counts)))
    lib = counts.sum(axis=0)
    (rd / "02_qc" / "qc_metrics.csv").write_text("sample_id,group,library_size,library_size_millions,detected_genes,pct_zero_genes,flags\n" +
                                                 "".join(f"{s},{g},{l},{l / 1e6:.4f},{180},{10},\n" for s, g, l in zip(samples, group, lib)))
    vst = rng.normal(8, 1, size=(200, 6))
    with gzip.open(rd / "03_exploratory" / "vst_counts.csv.gz", "wt") as f:
        f.write("gene_id," + ",".join(samples) + "\n" + "".join(f"{g}," + ",".join(f"{v:.3f}" for v in r) + "\n" for g, r in zip(genes, vst)))
    (rd / "03_exploratory" / "pca_coordinates.csv").write_text("sample_id,treatment,batch,PC1,PC2\n" +
                                                               "".join(f"{s},{g},b{i % 2},{i - 2.5},{(-1) ** i}\n" for i, (s, g) in enumerate(zip(samples, group))))
    (rd / "03_exploratory" / "pca_variance.csv").write_text("PC,percent_variance,cumulative_percent\nPC1,50,50\nPC2,20,70\n")
    rows = []
    for i, g in enumerate(genes[20:]):
        p = 10 ** -(i % 30) if i < 40 else 0.5
        lfc = (2.5 if i % 2 else -2.5) if i < 40 else 0.1
        d = ("up" if lfc > 0 else "down") if i < 40 else ""
        rows.append(f"{g},SYM{i},,100,{lfc},{p / 10},{p},{'TRUE' if d else 'FALSE'},{d or 'not significant'}\n")
    (rd / "04_differential_expression" / "de_results_all.csv").write_text(
        "gene_id,gene_symbol,gene_name,baseMean,log2FoldChange,pvalue,padj,significant,direction\n" + "".join(rows))
    (rd / "04_differential_expression" / "de_summary.json").write_text(json.dumps({"padj_cutoff": 0.05, "log2fc_cutoff": 1}))
    (rd / "06_enrichment" / "H" / "gsea.csv").write_text(
        "pathway,pvalue,padj,ES,NES,set_size,direction,leading_edge_genes\nHALLMARK_INTERFERON_ALPHA_RESPONSE,1e-6,1e-5,0.7,2.1,90,up,ISG15;IFIT1\n"
        "HALLMARK_E2F_TARGETS,1e-4,1e-3,-0.5,-1.8,200,down,MCM2\nHALLMARK_NOT_SIG,0.4,0.6,0.1,0.3,50,up,X\n")
    (rd / "06_enrichment" / "H" / "ora_up.csv").write_text(
        "pathway,pvalue,padj,n_overlap,set_size,fold_enrichment,overlap_genes\nHALLMARK_A,1e-8,1e-7,12,90,4.2,ISG15;IFIT1\nHALLMARK_B,0.3,0.5,2,50,1.1,X\n")
    return rd


def test_qc_bars_and_distributions(run):
    s = F.library_sizes(run, "02_qc/library_sizes.png")
    assert s["type"] == "bar" and s["categories"] == [f"S{i}" for i in range(1, 7)] and s["categoryGroups"][:2] == ["ctrl", "trt"]
    box = F.logcpm_boxplot(run, "02_qc/logcpm_boxplot.png")
    assert len(box["stats"]) == 6 and box["stats"][0]["n"] == 180          # 20 empty genes filtered out, as step 02
    st = box["stats"][0]
    assert st["min"] <= st["q1"] <= st["median"] <= st["q3"] <= st["max"]
    dens = F.logcpm_density(run, "02_qc/logcpm_density.png")
    s0 = dens["series"][0]
    area = sum(y * (s0["x"][1] - s0["x"][0]) for y in s0["y"])
    assert abs(area - 1) < 0.05 and dens["series"][1]["group"] == "trt"


def test_samples_pca_scree_and_distances(run):
    p = F.pca_plot(run, "03_exploratory/pca_plot.png")
    assert p["type"] == "scatter" and [g["name"] for g in p["groups"]] == ["ctrl", "trt"] and len(p["labelled"]) == 6
    b = F.pca_plot(run, "03_exploratory/pca_by_batch.png")
    assert [g["name"] for g in b["groups"]] == ["b0", "b1"]
    d = F.sample_distance_heatmap(run, "03_exploratory/sample_distance_heatmap.png")
    m = np.array(d["values"], dtype=float)
    assert m.shape == (6, 6) and np.allclose(np.diag(m), 0) and np.allclose(m, m.T)
    assert d["colAnnotations"][0]["name"] == "treatment" and sorted(d["rows"]) == sorted(d["cols"])


def test_de_volcano_histogram_and_heatmap(run):
    v = F.de_volcano(run, "05_de_plots/volcano_plot.png")
    assert v["type"] == "scatter" and len(v["labelled"]) == 10 and v["hLines"] == [-math.log10(0.05)] and v["vLines"] == [-1.0, 1.0]
    assert [g["name"] for g in v["groups"]] == ["higher in trt", "lower in trt", "not significant"]
    h = F.pvalue_histogram(run, "05_de_plots/pvalue_histogram.png")
    assert sum(h["series"][0]["values"]) == 180 and len(h["categories"]) == 40
    hm = F.heatmap_top_degs(run, "05_de_plots/heatmap_top_degs.png")
    z = np.array(hm["values"], dtype=float)
    assert z.shape == (5, 6) and np.allclose(z.mean(axis=1), 0, atol=0.01)          # row z-scores, as step 05
    assert hm["cols"] == ["S1", "S3", "S5", "S2", "S4", "S6"]                          # columns by group


def test_pathways_only_significant_sets(run):
    g = F.gsea_barplot(run, "06_enrichment/H/gsea_barplot.png")
    assert g["categories"] == ["Interferon alpha response", "E2f targets"] and g["series"][0]["values"] == [2.1, -1.8]
    o = F.ora_dotplot(run, "06_enrichment/H/ora_up_dotplot.png")
    assert o["rows"] == ["A"] and o["x"] == [4.2] and o["size"] == [12]


def test_spec_never_raises(run, tmp_path):
    assert F.spec(run, "../x.png")["spec"] is None
    assert "no interactive version" in F.spec(run, "99_other/some_figure.png")["reason"]
    assert "not in the results" in F.spec(run, "04_differential_expression/dispersion_plot.png")["reason"]   # older code bank
    assert "not in the results" in F.spec(tmp_path, "02_qc/library_sizes.png")["reason"]
    (run / "02_qc" / "qc_metrics.csv").write_text("nonsense\n1\n")
    assert "Could not read" in F.spec(run, "02_qc/library_sizes.png")["reason"]
    for rel in ["02_qc/logcpm_density.png", "05_de_plots/volcano_plot.png", "03_exploratory/sample_distance_heatmap.png"]:
        json.dumps(F.spec(run, rel), allow_nan=False)


def test_run_route(run, tmp_path, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "_run_dir_or_404", lambda job_id: run)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    (run / "05_de_plots" / "volcano_plot.png").write_bytes(b"\x89PNG")
    with TestClient(m.app) as c:
        r = c.get("/api/runs/x/figspec/05_de_plots/volcano_plot.png")
        assert r.status_code == 200 and r.json()["spec"]["type"] == "scatter"
        assert c.get("/api/runs/x/figspec/05_de_plots/missing.png").status_code == 404     # only existing figures


# ---- splicing (rMATS) -------------------------------------------------------------------------------------------
def test_rmats_figures(tmp_path):
    rd = tmp_path / "splice"
    (rd / "S02_splicing_results").mkdir(parents=True)
    (rd / "S01_validate_rmats").mkdir()
    (rd / "params.yaml").write_text("group_1_name: null\nfdr_cutoff: 0.05\ndelta_psi_cutoff: 0.1\n")
    (rd / "S01_validate_rmats" / "resolved_params.yaml").write_text(yaml.safe_dump(
        {"group_1_name": "KO", "group_2_name": "WT", "group_1_samples": ["k1", "k2"], "group_2_samples": ["w1", "w2"]}))
    rows = []
    for i in range(30):
        t = "SE" if i % 3 else "RI"
        sig = i < 6
        d = ("up" if i % 2 else "down") if sig else "not significant"
        dp = (0.3 if i % 2 else -0.3) if sig else 0.01
        rows.append(f"{t},{t}_{i},E{i},GENE{i},chr1,+,{i * 100},{i * 100 + 50},0.5,{0.5 - dp},{dp},1e-6,{1e-5 if sig else 0.8},"
                    f"\"0.5,0.6\",\"0.2,0.3\",TRUE,{'TRUE' if sig else 'FALSE'},{d},GENE{i} chr1:{i}\n")
    (rd / "S02_splicing_results" / "splicing_events_all.csv").write_text(
        "event_type,event_id,gene_id,gene_symbol,chr,strand,event_start,event_end,psi_1,psi_2,delta_psi,pvalue,fdr,psi_values_1,psi_values_2,"
        "passes_coverage,significant,direction,label\n" + "".join(rows))
    (rd / "S02_splicing_results" / "splicing_summary.json").write_text(json.dumps({"comparison": "KO vs WT"}))
    c = F.rmats_event_counts(rd, "S02_splicing_results/event_counts.png")
    assert c["series"][0]["name"] == "more inclusion in KO"
    assert dict(zip(c["categories"], zip(c["series"][0]["values"], c["series"][1]["values"]))) == {"RI": (1, 1), "SE": (2, 2)}
    v = F.rmats_volcano(rd, "S02_splicing_results/dpsi_volcano.png")
    assert v["type"] == "panels" and [p["name"] for p in v["panels"]] == ["All event types", "RI", "SE"]
    assert v["panels"][0]["spec"]["vLines"] == [-0.1, 0.1] and v["panels"][0]["spec"]["xLabel"] == "dPSI (KO − WT)"
    h = F.rmats_top_events_heatmap(rd, "S02_splicing_results/top_events_heatmap.png")
    assert h["cols"] == ["k1", "k2", "w1", "w2"] and len(h["rows"]) == 6 and h["colAnnotations"][0]["values"] == ["KO", "KO", "WT", "WT"]
    box = F.rmats_dpsi_distribution(rd, "S02_splicing_results/dpsi_distribution.png")
    assert box["categories"] == ["RI", "SE"] and len(box["points"]) == 6


# ---- single-cell -----------------------------------------------------------------------------------------------
def test_single_cell_figures(env):  # noqa: F811
    jid = fake_finished(env)
    rd = singlecell.run_dir(singlecell._job_dir(jid))
    (rd / "SC08_composition").mkdir()
    (rd / "SC08_composition" / "proportions.csv").write_text("sample_id,group,Monocytes,B cells\nd1_ctrl,ctrl,0.6,0.4\nd1_stim,stim,0.7,0.3\n")
    comp = F.sc_composition(rd, "SC08_composition/composition.png")
    assert comp["stacked"] and [round(a + b) for a, b in zip(*(s["values"] for s in comp["series"]))] == [100, 100]
    de = F.sc_de_genes(rd, "SC09_pseudobulk_de/de_genes_per_cell_type.png")
    assert de["categories"] == ["Monocytes"] and de["series"][0]["values"] == [3] and de["series"][1]["values"] == [0]
    from app.main import app
    (rd / "SC08_composition" / "composition.png").write_bytes(b"\x89PNG")
    with TestClient(app) as c:
        r = c.get(f"/api/sc/jobs/{jid}/figspec/SC08_composition/composition.png")
        assert r.status_code == 200 and r.json()["spec"]["type"] == "bar"


# ---- the code bank's own test outputs, when they are there (run its module tests to make them) -------------------
CB = settings.codebank_dir


@pytest.mark.parametrize("module", ["splicing", "suppa", "isoforms", "majiq", "compare"])
def test_real_module_outputs(module):
    base = CB / module / "tests" / "output"
    runs = [d for d in base.rglob("run_summary.json")] if base.exists() else []
    if not runs:
        pytest.skip(f"no {module} test output (run {module}/tests/run_*_tests.R)")
    checked = 0
    for rs in runs[:4]:
        rd = rs.parent
        for png in rd.rglob("*.png"):
            rel = str(png.relative_to(rd))
            if "/inputs/" in f"/{rel}" or F.builder_for(rel) is None:
                continue
            r = F.spec(rd, rel)
            json.dumps(r, allow_nan=False)
            assert r["spec"] is not None, (rel, r.get("reason"))
            checked += 1
    assert checked


# ---- code bank v0.9.0 tables: the former images and the new figures ---------------------------------------------
def _v09_bulk(run):
    import pandas as pd
    de = pd.read_csv(run / "04_differential_expression" / "de_results_all.csv", dtype={"gene_id": str})
    (run / "04_differential_expression" / "dispersions.csv").write_text(
        "gene_id,baseMean,dispersion_gene,dispersion_fit,dispersion_final,outlier\n" +
        "".join(f"{g},{100 + i},{0.05 + i / 1000},{0.06},{0.055},{'TRUE' if i == 3 else 'FALSE'}\n" for i, g in enumerate(de["gene_id"])))
    samples = [f"S{i}" for i in range(1, 7)]
    (run / "04_differential_expression" / "normalized_counts.csv").write_text(
        "gene_id,gene_symbol," + ",".join(samples) + "\n" + "".join(
            f"{g},{s},{','.join(str(10 + i + (50 if j % 2 else 0)) for j in range(6))}\n" for i, (g, s) in enumerate(zip(de["gene_id"], de["gene_symbol"].fillna("")))))
    cm = np.corrcoef(np.random.default_rng(1).normal(size=(6, 50)))
    (run / "03_exploratory" / "sample_correlation.csv").write_text(
        "sample_id," + ",".join(samples) + "\n" + "".join(f"{s}," + ",".join(f"{v:.4f}" for v in r) + "\n" for s, r in zip(samples, cm)))
    (run / "03_exploratory" / "pca_loadings.csv").write_text("PC,rank,gene_id,loading\n" + "".join(
        f"PC{k},{i + 1},{de['gene_id'].iloc[i]},{(-1) ** i * (1 - i / 40):.3f}\n" for k in (1, 2) for i in range(30)))
    (run / "06_enrichment" / "gsea_ranks.csv").write_text("gene,stat\n" + "".join(f"SYM{i},{20 - i * 0.2:.2f}\n" for i in range(180)))
    (run / "06_enrichment" / "H" / "gene_sets_significant.json").write_text(json.dumps(
        {"HALLMARK_INTERFERON_ALPHA_RESPONSE": [f"SYM{i}" for i in range(0, 20)], "HALLMARK_E2F_TARGETS": "SYM170"}))


def test_bulk_former_images_and_new_figures(run):
    _v09_bulk(run)
    d = F.spec(run, "04_differential_expression/dispersion_plot.png")["spec"]
    assert d["type"] == "scatter" and [g["name"] for g in d["groups"]][:2] == ["final (shrunken)", "outlier (gene-wise kept)"]
    g = F.viz("bulk", run, "gene_counts", {"gene": "sym3"})["spec"]
    assert g["type"] == "box" and g["categories"] == ["ctrl", "trt"] and len(g["points"]) == 6
    assert {p["label"] for p in g["points"] if p["category"] == 1} == {"S2", "S4", "S6"}
    assert F.viz("bulk", run, "gene_counts", {"gene": "nope"})["spec"]["type"] == "message"
    c = F.viz("bulk", run, "sample_correlation", {})["spec"]
    assert c["type"] == "heatmap" and sorted(c["rows"]) == sorted(c["cols"]) and all(abs(c["values"][i][i] - 1) < 1e-6 for i in range(6))
    lo = F.viz("bulk", run, "pca_loadings", {})["spec"]
    assert lo["type"] == "panels" and len(lo["panels"]) == 2 and lo["panels"][0]["spec"]["categories"][0] == "SYM0"
    r = F.viz("bulk", run, "gsea_running", {"folder": "H", "pathway": "HALLMARK_INTERFERON_ALPHA_RESPONSE"})["spec"]
    assert r["type"] == "line" and r["rug"] == list(range(1, 21)) and abs(max(r["series"][0]["y"]) - 1) < 0.01   # all hits first: ES = 1
    assert F.viz("bulk", run, "gsea_running", {"folder": "../H", "pathway": "X"})["spec"]["type"] == "message"   # path refused
    ph = F.viz("bulk", run, "pathway_genes", {"folder": "H", "kind": "gsea"})["spec"]
    assert ph["type"] == "heatmap" and len(ph["rows"]) == 2
    h = F.viz("bulk", run, "custom_heatmap", {"genes": "SYM1, SYM2 sym3 NOPE"})["spec"]
    assert h["rows"] and sorted(h["rows"]) == ["SYM1", "SYM2", "SYM3"] and "NOPE" in h["note"]
    assert F.viz("bulk", run, "no_such", {})["reason"] == "Unknown figure."


def test_single_cell_v09(env):  # noqa: F811
    import gzip as gz
    import numpy as np
    from app import plots
    jid = fake_finished(env)
    rd = singlecell.run_dir(singlecell._job_dir(jid))
    for s in ("SC05_clusters", "SC06_markers", "SC08_composition", "SC04_normalise_integrate"):
        (rd / s).mkdir(exist_ok=True)
    cells = [f"c{i}" for i in range(40)]
    with gz.open(rd / "SC05_clusters" / "cells.csv.gz", "wt") as f:
        f.write("cell,sample,group,cluster,UMAP_1,UMAP_2\n" + "".join(
            f"{c},d{i % 2 + 1}_{'ctrl' if i % 4 < 2 else 'stim'},{'ctrl' if i % 4 < 2 else 'stim'},{1 if i < 20 else 2},{i},{-i}\n" for i, c in enumerate(cells)))
    with gz.open(rd / "SC02_cell_qc" / "cells_qc.csv.gz", "wt") as f:
        f.write("cell,sample,n_counts,n_genes,percent_mt,kept,removed_for\n" + "".join(
            f"x{i},d1_ctrl,{1000 + i},{500 + i},{i % 7},{'TRUE' if i % 5 else 'FALSE'},{'' if i % 5 else 'few genes'}\n" for i in range(50)))
    (rd / "SC06_markers" / "markers_dotplot.csv").write_text("gene,cluster,avg_exp,avg_exp_scaled,pct_exp\nISG15,1,3,1.2,80\nISG15,2,0.1,-1.2,5\nMS4A1,1,0.1,-1,2\nMS4A1,2,2,1,70\n")
    ed = rd / "SC06_markers" / "expression"; ed.mkdir()
    (ed / "genes.txt").write_text("ISG15\nMS4A1\n"); (ed / "cells.txt").write_text("\n".join(cells) + "\n")
    # ISG15 in the first 10 cells (value = index), MS4A1 in cells 20-29
    ip = np.array([0, 10, 20], dtype="<i4"); ind = np.array(list(range(10)) + list(range(20, 30)), dtype="<i4")
    dat = np.array([float(i) for i in range(10)] + [2.0] * 10, dtype="<f4")
    ip.tofile(ed / "indptr.bin"); ind.tofile(ed / "indices.bin"); dat.tofile(ed / "data.bin")
    plots._cells.cache_clear(); plots._expression.cache_clear()
    ex = plots.expression(rd)
    assert ex.find("isg15") == "ISG15" and list(ex.values("ISG15")[:10]) == list(range(10)) and ex.values("ISG15")[10:].sum() == 0
    u = F.viz("sc", rd, "gene_umap", {"gene": "isg15"})["spec"]
    assert u["type"] == "scatter" and u["colorValues"][:3] == [0.0, 1.0, 2.0] and "22% of cells" in u["groups"][0]["name"]   # cell 0 has value 0
    v = F.viz("sc", rd, "gene_violin", {"gene": "MS4A1"})["spec"]
    assert v["type"] == "box" and v["categories"][0].startswith("B cells") and v["notes"][0].startswith("60% of 10 cells")   # B cells, ctrl: 6 of 10 express it
    assert F.viz("sc", rd, "gene_umap", {"gene": "NOPE"})["spec"]["type"] == "message"
    dp = F.spec(rd, "SC06_markers/markers_dotplot.png")["spec"]
    assert dp["type"] == "dotgrid" and dp["rows"] == ["1 · Monocytes", "2 · B cells"] and dp["size"][0] == [80.0, 2.0]
    qv = F.spec(rd, "SC02_cell_qc/qc_violins.png")["spec"]
    assert qv["type"] == "panels" and len(qv["panels"][1]["spec"]["points"]) == 10
    qs = F.spec(rd, "SC02_cell_qc/qc_scatter.png")["spec"]
    assert qs["group"].count(1) == 10 and len(qs["colorValues"]) == 50
    (rd / "SC08_composition" / "proportions.csv").write_text("sample_id,group,Monocytes,B cells\nd1_ctrl,ctrl,0.6,0.4\nd1_stim,stim,0.7,0.3\nd2_ctrl,ctrl,0.5,0.5\nd2_stim,stim,0.8,0.2\n")
    pbx = F.viz("sc", rd, "proportions_box", {})["spec"]
    assert pbx["categories"][0] == "Monocytes · ctrl" and len(pbx["points"]) == 8
    (rd / "SC09_pseudobulk_de" / "pseudobulk_pca.csv").write_text("cell_type,sample_id,group,PC1,PC2,pct_PC1,pct_PC2\n" + "".join(
        f"Monocytes,{s},{s.split('_')[1]},{i},{-i},60,20\n" for i, s in enumerate(["d1_ctrl", "d1_stim", "d2_ctrl", "d2_stim"])))
    pp = F.viz("sc", rd, "pseudobulk_pca", {})["spec"]
    assert pp["type"] == "scatter" and len(pp["labelled"]) == 4
    vg = F.viz("sc", rd, "volcano_grid", {})["spec"]
    assert vg["type"] == "grid" and [i["name"] for i in vg["items"]] == ["Monocytes", "B cells"]
    from app.main import app
    with TestClient(app) as cl:
        r = cl.get(f"/api/sc/jobs/{jid}/viz/gene_umap", params={"gene": "ISG15"})
        assert r.status_code == 200 and r.json()["spec"]["type"] == "scatter"
        assert cl.get("/api/sc/jobs/nope/viz/gene_umap").status_code == 404
