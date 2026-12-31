"""Single-cell setup for code bank v0.11.0: raw reads (FASTQ) with a genome, single nuclei, other omics (extra layers,
bulk RNA-seq), the config handed to the code bank, the interactive figures of steps 11-15 and the chat's summaries."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
import yaml

from app import figspecs as F
from app import singlecell as sc
from app.config import settings

SAMPLES = ["d1_ctrl", "d1_stim", "d2_ctrl", "d2_stim", "d3_ctrl", "d3_stim"]
GROUPS = {s: s.split("_")[1] for s in SAMPLES}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    inc = tmp_path / "incoming"
    monkeypatch.setenv("FASTQ_INCOMING_DIR", str(inc))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    fq = inc / "reads"
    fq.mkdir(parents=True)
    for s in SAMPLES:
        for lane in ("L001", "L002"):
            for r in ("R1", "R2"):
                with gzip.open(fq / f"{s}_S1_{lane}_{r}_001.fastq.gz", "wt") as f:
                    f.write("@r\nACGT\n+\nFFFF\n")
    (fq / "notes.txt").write_text("not reads")
    # other omics: a lipid layer named by sample, one with wrong columns, a bulk table and its sample table
    (inc / "lipids.csv").write_text("feature," + ",".join(SAMPLES) + "\nPC 34:1," + ",".join("1" for _ in SAMPLES) + "\n")
    (inc / "wrong.csv").write_text("feature,a,b\nx,1,2\n")
    (inc / "bulk.csv").write_text("gene_id,b1,b2,b3\nENSG1,1,2,3\n")
    (inc / "bulk_samples.csv").write_text("sample,genotype\nb1,WT\nb2,KO\nb3,KO\n")
    # the code bank v0.11.0 pieces the site looks for, a genome ready, STAR and the Python present
    monkeypatch.setattr(sc, "_codebank_has_reads", lambda: True)
    monkeypatch.setattr(sc, "star_path", lambda: "/usr/bin/STAR")
    py = tmp_path / "home" / "envs" / "scpy" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    ref = tmp_path / "refs" / "mouse"
    ref.mkdir(parents=True)
    monkeypatch.setattr(sc, "genomes", lambda: [{"species": "mouse", "label": "Mouse · GRCm39", "ready": True, "downloading": False},
                                                {"species": "human", "label": "Human · GRCh38", "ready": False, "downloading": False}])
    monkeypatch.setattr(sc, "genome_files", lambda sp: {"genome_fasta": ref / "genome.fa", "gtf": ref / "genes.gtf", "star_index": None})
    monkeypatch.setattr(sc, "status", lambda: {"available": True, "why": None})
    return {"tmp": tmp_path, "py": str(py)}


def spec(**kw):
    return {"server": "incoming:reads", "groups": GROUPS, "reference_level": "ctrl", "test_level": "stim",
            "annotation_reference": "auto", **kw}


def texts(chk):
    return " | ".join(l["text"] for l in chk["lines"])


def test_fastq_folder_is_recognised(env):
    info = sc.inspect({"server": "incoming:reads"})
    assert info["kind"] == "fastq" and [s["sample"] for s in info["samples"]] == SAMPLES
    assert all(s["lanes"] == 2 for s in info["samples"])


def test_fastq_needs_a_species_and_a_ready_genome(env):
    chk = sc.check(spec())
    assert not chk["ok"] and "Choose the species" in texts(chk)
    chk = sc.check(spec(organism="human"))
    assert not chk["ok"] and "not on this server yet" in texts(chk)
    chk = sc.check(spec(organism="mouse", assay="nuclei"))
    assert chk["ok"], texts(chk)
    t = texts(chk)
    assert "STARsolo" in t and "intronic reads are counted" in t and "RNA velocity, splicing and poly(A)" in t and "MOFA2" in t


def test_other_omics_checked(env):
    chk = sc.check(spec(organism="mouse", extra_layers_server=["incoming:lipids.csv"], bulk_server="incoming:bulk.csv",
                        bulk_samples_server="incoming:bulk_samples.csv"))
    t = texts(chk)
    assert chk["ok"], t
    assert "extra layer lipids.csv: 6 of 6 samples" in t and "bulk RNA-seq: 3 samples" in t and "column 'genotype'" in t
    bad = sc.check(spec(organism="mouse", extra_layers_server=["incoming:wrong.csv"]))
    assert not bad["ok"] and "no column is named like a sample" in texts(bad)
    bad = sc.check(spec(organism="mouse", bulk_server="incoming:bulk.csv", bulk_samples_server="incoming:bulk_samples.csv", bulk_condition="nope"))
    assert not bad["ok"] and "no column 'nope'" in texts(bad)


def test_start_writes_the_reads_and_omics_config(env, monkeypatch):
    monkeypatch.setattr(sc.sc_jobs._pool, "submit", lambda *a, **k: None)
    job = sc.sc_jobs.start(spec(organism="mouse", assay="nuclei", extra_layers_server=["incoming:lipids.csv"],
                                bulk_server="incoming:bulk.csv", bulk_samples_server="incoming:bulk_samples.csv"))
    cfg = job["config"]
    written = list(settings.data_dir.rglob(f"{job['id']}/config.yaml"))
    assert written and yaml.safe_load(written[0].read_text()) == cfg
    assert cfg["fastq_dir"].endswith("reads") and "input_dir" not in cfg
    assert cfg["genome_fasta"].endswith("genome.fa") and cfg["gtf"].endswith("genes.gtf") and cfg["assay"] == "nuclei"
    assert cfg["extra_layers"][0].endswith("lipids.csv") and cfg["bulk_counts_file"].endswith("bulk.csv")
    assert cfg["bulk_condition"] == "genotype" and cfg["scrna_python"] == env["py"] and cfg["organism"] == "mouse"
    assert job["other_omics"]["extra_layers"] and job["assay"] == "nuclei"


def test_without_the_python_the_skips_are_said(env, monkeypatch):
    monkeypatch.setattr(sc, "scrna_python", lambda: None)
    chk = sc.check(spec(organism="mouse"))
    assert chk["ok"] and "velocity, cell-cell communication and multi-omics factors will be skipped" in texts(chk)


# ---- results: figures and the chat's summaries ---------------------------------------------------------------
def write_run(rd: Path):
    (rd / "SC05_clusters").mkdir(parents=True)
    with gzip.open(rd / "SC05_clusters" / "cells.csv.gz", "wt") as f:
        f.write("cell,sample,group,cluster,UMAP_1,UMAP_2\n")
        for i in range(30):
            s = SAMPLES[i % 6]
            f.write(f"c{i},{s},{GROUPS[s]},{i % 3},{i * 0.1},{-i * 0.2}\n")
    (rd / "params.yaml").write_text("test_level: stim\nreference_level: ctrl\n")
    (rd / "SC11_velocity").mkdir()
    with gzip.open(rd / "SC11_velocity" / "cells_velocity.csv.gz", "wt") as f:
        f.write("cell,sample,group,cell_type,velocity_pseudotime,velocity_length,velocity_confidence\n")
        for i in range(30):
            f.write(f"c{i},{SAMPLES[i % 6]},x,{'AB'[i % 2]},{i / 30},1,0.8\n")
    (rd / "SC11_velocity" / "velocity_summary.json").write_text(json.dumps({"run": True, "method": "scVelo", "unspliced_fraction": 0.2,
                                                                             "mean_confidence": 0.8, "flags": []}))
    (rd / "SC12_communication").mkdir()
    with gzip.open(rd / "SC12_communication" / "interactions_per_group.csv.gz", "wt") as f:
        f.write("group,source,target,ligand_complex,receptor_complex,lr_means,magnitude_rank\n")
        f.write("ctrl,A,B,CXCL12,CXCR4,2.0,0.01\nstim,A,B,CXCL12,CXCR4,3.0,0.001\nctrl,B,A,CCL5,CCR5,1.0,0.2\n")
    (rd / "SC12_communication" / "interactions_differential.csv").write_text(
        "source,target,ligand_complex,receptor_complex,log2fc,p,fdr,significant\nA,B,CXCL12,CXCR4,1.5,0.001,0.01,True\nB,A,CCL5,CCR5,-0.2,0.6,0.7,False\n")
    (rd / "SC12_communication" / "communication_summary.json").write_text(json.dumps({"run": True, "method": "LIANA", "interactions_tested": 2,
                                                                                       "significant": 1, "up": 1, "down": 0}))
    (rd / "SC13_splicing").mkdir()
    (rd / "SC13_splicing" / "splicing_summary.json").write_text(json.dumps({"run": False, "reason": "no per-cell junction counts: start from FASTQ."}))
    (rd / "SC14_polya_sites").mkdir()
    (rd / "SC14_polya_sites" / "apa_genes_all.csv").write_text(
        "cell_type,gene,p,FDR,proximal_share_ref,proximal_share_test,proximal_shift,significant,direction\n"
        "B,APA1,1e-9,1e-8,0.2,0.7,0.5,TRUE,shorter 3' end in stim\nB,APA5,0.5,0.8,0.4,0.41,0.01,FALSE,\nA,APA1,0.4,0.9,0.2,0.2,0,FALSE,\n")
    (rd / "SC15_integration").mkdir()
    (rd / "SC15_integration" / "deconvolution_proportions.csv").write_text(
        "sample,cell_type,mrna_share,cell_share\nb1,A,0.6,0.6\nb1,B,0.4,0.4\nb2,A,0.3,0.3\nb2,B,0.7,0.7\n")
    (rd / "SC15_integration" / "deconvolution_fit.csv").write_text("sample,r,rmse,genes\nb1,0.99,1,50\nb2,0.98,1,50\n")
    (rd / "SC15_integration" / "mofa_variance_explained.csv").write_text("factor,RNA A,lipids\nFactor1,40,60\nFactor2,10,5\n")
    (rd / "SC15_integration" / "mofa_factors.csv").write_text("sample,Factor1,Factor2\n" + "".join(f"{s},{i},{-i}\n" for i, s in enumerate(SAMPLES)))
    (rd / "SC15_integration" / "integration_summary.json").write_text(json.dumps({
        "deconvolution": {"run": True, "bulk_samples": 2, "median_fit_r": 0.985, "group_test": None, "flags": []},
        "mofa": {"run": True, "layers": {"RNA A": {}, "lipids": {}}, "factor_most_related_to_groups": {"factor": "Factor1", "r": 0.95, "p": 0.01}}}))


def test_figures_of_steps_11_to_15(tmp_path):
    rd = tmp_path / "run"
    write_run(rd)
    got = {rel: F.spec(rd, rel) for rel in [
        "SC11_velocity/velocity_pseudotime.png", "SC12_communication/top_interactions.png", "SC12_communication/interaction_changes.png",
        "SC14_polya_sites/apa_proximal_shift.png", "SC15_integration/deconvolution.png", "SC15_integration/mofa_variance.png",
        "SC15_integration/mofa_factors.png"]}
    for rel, r in got.items():
        assert r["spec"], (rel, r)
    v = got["SC11_velocity/velocity_pseudotime.png"]["spec"]
    assert v["type"] == "scatter" and len(v["x"]) == 30 and len(v["colorValues"]) == 30 and v["equalAspect"]
    hm = got["SC12_communication/top_interactions.png"]["spec"]
    assert hm["cols"] == ["ctrl", "stim"] and "A -> B: CXCL12 - CXCR4" in hm["rows"]
    ch = got["SC12_communication/interaction_changes.png"]["spec"]
    assert ch["series"][0]["values"][0] == 1.5 and "(significant)" in ch["tooltips"][0][0]
    apa = got["SC14_polya_sites/apa_proximal_shift.png"]["spec"]
    assert apa["type"] == "panels" and [p["name"] for p in apa["panels"]] == ["B", "A"]
    mf = got["SC15_integration/mofa_factors.png"]["spec"]
    assert [g["name"] for g in mf["groups"]] == ["ctrl", "stim"] and mf["label"] == SAMPLES
    # a step that did not run: no figure, a reason
    assert F.spec(rd, "SC13_splicing/junctions_per_cell_type.png")["spec"] is None


def test_chat_summaries_say_what_ran_and_why_not(tmp_path):
    rd = tmp_path / "run"
    write_run(rd)
    m = sc.extra_results(rd)["more_analyses"]
    assert m["velocity"]["ran"] and m["communication"]["top"][0].startswith("A -> B: CXCL12-CXCR4 log2FC 1.5")
    assert m["splicing"] == {"ran": False, "why": "no per-cell junction counts: start from FASTQ."}
    assert m["integration"]["mofa"]["factor_most_related_to_groups"]["factor"] == "Factor1"
    assert sc.extra_results(tmp_path / "empty") == {}
