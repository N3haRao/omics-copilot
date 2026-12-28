"""DNA methylation (WGBS) workspace: folder inspection (FASTQ pairs, call files of each format, shorter sample IDs), the
setup assistant and checks, the job's sample sheet and config, and (when the WGBS code bank and its tools are available)
a run from simulated reads read back through every results endpoint, and the site's example on real data."""
from __future__ import annotations

import gzip
import json
import os
import time
from pathlib import Path

import pytest

from app import wgbs
from app.config import settings
from app.llm.scripted import ScriptedLLM

LISTER = ["GSM1173786_allC.MethylC-Seq_mm_fc_male_7wk_neun_pos.chr19.txt.gz", "GSM1173787_allC.MethylC-Seq_mm_fc_male_7wk_neun_neg.chr19.txt.gz",
          "GSM1173788_allC.MethylC-Seq_mm_fc_female_6wk_neun_pos.chr19.txt.gz", "GSM1173789_allC.MethylC-Seq_mm_fc_female_6wk_neun_neg.chr19.txt.gz"]


def _gz(p: Path, text: str) -> None:
    with gzip.open(p, "wt") as fh:
        fh.write(text)


def calls_folder(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for n in LISTER:
        _gz(d / n, "19\t3078556\t-\tCHH\t0\t1\n19\t3078557\t-\tCHH\t0\t1\n")
    (d / "genes.gtf").write_text('chr19\tt\tgene\t1\t5000\t.\t+\t.\tgene_id "G1"; gene_name "G1"; gene_type "protein_coding";\n')
    return d


def test_call_formats_are_recognised(tmp_path):
    assert wgbs._call_format(["chr1\t10\t+\t3\t1\tCG\tCGA"]) == "bismark_cx"
    assert wgbs._call_format(["chr1\t10\t10\t75\t3\t1"]) == "bismark_cov"
    assert wgbs._call_format(["19\t3078556\t-\tCHH\t0\t1"]) == "allc"
    assert wgbs._call_format(["chr1\t10\t+\tCAG\t2\t9\t1"]) == "allc"
    assert wgbs._call_format(["gene\tS1\tS2", "G1\t3\t4"]) is None


def test_inspect_calls_folder_with_short_ids(tmp_path):
    info = wgbs.inspect_folder(calls_folder(tmp_path / "lister"))
    assert info["input_kind"] == "calls" and info["pick"] == {"gtf_file": "genes.gtf"}
    ids = [r["sample_id"] for r in info["rows"]]
    assert ids == ["male_7wk_pos", "male_7wk_neg", "female_6wk_pos", "female_6wk_neg"]
    assert all(r["format"] == "allc" and r["calls"] in LISTER for r in info["rows"])


def test_inspect_fastq_pairs_and_sheet(tmp_path):
    d = tmp_path / "fq"
    (d / "fastq").mkdir(parents=True)
    for s in ("wt_1", "wt_2", "ko_1", "ko_2"):
        for r in (1, 2):
            _gz(d / "fastq" / f"{s}_R{r}_001.fastq.gz", "@r\nACGT\n+\nIIII\n")
    (d / "genome.fa").write_text(">chr1\nACGTACGT\n")
    (d / "samples.tsv").write_text("sample_id\tgenotype\nwt_1\tWT\nwt_2\tWT\nko_1\tKO\nko_2\tKO\n")
    info = wgbs.inspect_folder(d)
    assert info["input_kind"] == "fastq" and info["pick"]["genome_fasta"] == "genome.fa"
    rows = {r["sample_id"]: r for r in info["rows"]}
    assert rows["wt_1"]["fastq_1"] == "fastq/wt_1_R1_001.fastq.gz" and rows["wt_1"]["fastq_2"] == "fastq/wt_1_R2_001.fastq.gz"
    assert rows["ko_2"]["group"] == "KO" and rows["wt_2"]["group"] == "WT"
    (tmp_path / "empty").mkdir()
    with pytest.raises(wgbs.WgbsError):
        wgbs.inspect_folder(tmp_path / "empty")


def spec_for(tmp_path) -> dict:
    d = calls_folder(tmp_path / "lister")
    return {"folder": str(d), **wgbs.inspect_folder(d)}


def test_assistant_sets_groups_and_invents_nothing(tmp_path):
    spec = spec_for(tmp_path)
    llm = ScriptedLLM([{"answer": "pos are neurons, neg are glia.", "title": "Neurons vs glia",
                        "groups": [{"sample_id": "male_7wk_pos", "group": "neuron"}, {"sample_id": "female_6wk_pos", "group": "neuron"},
                                   {"sample_id": "male_7wk_neg", "group": "glia"}, {"sample_id": "female_6wk_neg", "group": "glia"},
                                   {"sample_id": "GHOST", "group": "neuron"}],
                        "control": "glia", "case": "neuron", "genome": "hg99",
                        "options": {"chromosomes": ["chr19", "bad chrom!"], "deduplicate": True}}])
    r = wgbs.assist(spec, [{"role": "user", "text": "NeuN+ (pos) are neurons, NeuN- (neg) glia; compare neurons with glia"}], llm)
    s = r["setup"]
    assert {x["sample_id"]: x["group"] for x in s["rows"]} == {"male_7wk_pos": "neuron", "female_6wk_pos": "neuron",
                                                               "male_7wk_neg": "glia", "female_6wk_neg": "glia"}
    assert s["control"] == "glia" and s["case"] == "neuron" and s["genome"] == ""     # no such genome on the server
    assert s["options"] == {"chromosomes": ["chr19"]} and s["title"] == "Neurons vs glia"
    assert set(r["changes"]) == {"groups", "control", "case", "options", "title"}


def test_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(wgbs, "has_aligner", lambda: False)
    spec = spec_for(tmp_path)
    c = wgbs.check(spec)
    assert not c["ok"] and any("which group" in l["text"] for l in c["lines"] if l["status"] == "fail")
    for r in spec["rows"]:
        r["group"] = "neuron" if r["sample_id"].endswith("pos") else "glia"
    assert not wgbs.check(spec)["ok"]                         # reference group not chosen
    spec.update(control="glia", case="neuron")
    c = wgbs.check(spec)
    assert c["ok"], c
    text = " ".join(l["text"] for l in c["lines"])
    assert "neuron vs glia" in text and "No genome needed" in text and "genes.gtf" in text
    # reads without a genome or an aligner
    d = tmp_path / "fq"
    d.mkdir()
    _gz(d / "a_R1.fq.gz", "@r\nACGT\n+\nIIII\n")
    fq = {"folder": str(d), **wgbs.inspect_folder(d)}
    fq["rows"][0]["group"] = "x"
    fails = [l["text"] for l in wgbs.check(fq)["lines"] if l["status"] == "fail"]
    assert any("genome" in t for t in fails) and any("Bismark" in t for t in fails)


def test_job_writes_sheet_and_config(tmp_path, monkeypatch):
    spec = spec_for(tmp_path)
    for r in spec["rows"]:
        r["group"] = "neuron" if r["sample_id"].endswith("pos") else "glia"
    spec.update(control="glia", case="neuron", options={"chromosomes": ["chr19"]}, title="Neurons vs glia")
    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(wgbs.wgbs_jobs._pool, "submit", lambda *a, **k: None)
    job = wgbs.wgbs_jobs.start(spec)
    d = tmp_path / "home" / "wgbs" / "jobs" / job["id"]
    import yaml
    cfg = yaml.safe_load((d / "wgbs.yaml").read_text())
    assert cfg["control"] == "glia" and cfg["case"] == "neuron" and cfg["chromosomes"] == ["chr19"] and cfg["gtf_file"].endswith("genes.gtf")
    assert "genome_fasta" not in cfg and cfg["run_name"] == "Neurons_vs_glia"
    sheet = (d / "samples.tsv").read_text().splitlines()
    assert sheet[0] == "sample_id\tgroup\tcalls" and sheet[1].startswith("male_7wk_pos\tneuron\t/") and sheet[1].endswith(LISTER[0])
    assert job["groups"] == {"neuron": 2, "glia": 2} and job["input_kind"] == "calls"
    prog = wgbs.progress(d, job)
    assert [p["status"] for p in prog][:4] == ["waiting", "skipped", "skipped", "skipped"]


def test_shared_genomes(tmp_path, monkeypatch):
    g = tmp_path / "refs" / "mm10"
    g.mkdir(parents=True)
    (g / "mm10.fa").write_text(">chr1\nACGT\n")
    (g / "genes.gtf").write_text("")
    monkeypatch.setenv("WGBS_GENOMES", str(tmp_path / "refs"))
    assert wgbs.genomes() == [{"name": "mm10", "fasta": str(g / "mm10.fa"), "gtf": str(g / "genes.gtf")}]
    spec = spec_for(tmp_path)
    spec["genome"] = "mm10"
    fa, gtf, src = wgbs._genome_files(spec, Path(spec["folder"]))
    assert fa == g / "mm10.fa" and gtf == g / "genes.gtf" and src == "shared genome mm10"


# ---- a run from reads, for real (WGBS code bank + its tools): simulated reads with known answers --------------------
def _run_to_end(spec: dict, seconds: int = 1800) -> dict:
    job = wgbs.wgbs_jobs.start(spec)
    for _ in range(seconds):
        j = wgbs.wgbs_jobs.load(job["id"])
        if j["status"] in wgbs.FINAL:
            return j
        time.sleep(1)
    return wgbs.wgbs_jobs.load(job["id"])


@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    cb = Path(os.environ.get("WGBS_CODEBANK") or "/home/user/wgbs-codebank")
    r = os.environ.get("WGBS_RSCRIPT")
    if not (cb / "scripts" / "run_wgbs.R").exists() or not r or not Path(r).is_file():
        pytest.skip("set WGBS_CODEBANK and WGBS_RSCRIPT to run the WGBS integration test")
    home = tmp_path_factory.mktemp("wgbshome")
    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "data_dir", home / "data")
    mp.setenv("WGBS_CODEBANK", str(cb))
    mp.setenv("COPILOT_HOME", str(home))
    syn = home / "synthetic"
    import subprocess
    subprocess.run([r, str(cb / "scripts" / "make_synthetic.R"), "--out", str(syn)], check=True, capture_output=True, cwd=cb)
    spec = {"folder": str(syn), **wgbs.inspect_folder(syn), "control": "control", "case": "case", "options": {"min_gene_length": 2000}}
    assert spec["input_kind"] == "fastq" and len(spec["rows"]) == 6 and all(r["group"] for r in spec["rows"])
    assert wgbs.check(spec)["ok"]
    j = _run_to_end(spec)
    j["truth"] = json.loads((syn / "truth.json").read_text())
    yield j
    mp.undo()


def test_reads_run_and_read_back(finished):
    assert finished["status"] == "success", finished.get("error")
    truth = finished["truth"]
    ov = wgbs.overview(finished["id"])
    assert ov["done"] and all(s["status"] == "done" for s in ov["progress"])
    assert any("mCA" in h and "higher in case" in h for h in ov["headline"]), ov["headline"]
    assert any(f"{len(truth['dmrs'])} differentially methylated regions" in h for h in ov["headline"]), ov["headline"]
    assert ov["alignment"] and ov["report"] and ov["methods"]
    lv = wgbs.chart(finished["id"], "levels")
    assert lv["type"] == "panels" and [p["name"] for p in lv["panels"]][:2] == ["mCG", "mCA"]
    pr = wgbs.chart(finished["id"], "profile", "CA")
    assert pr["type"] == "line" and pr["yLabel"] == "mCA (%)" and len(pr["series"]) == 6 + 2 and "CG" in pr["contexts"]
    assert wgbs.chart(finished["id"], "pca")["type"] == "scatter"
    assert wgbs.chart(finished["id"], "correlation")["type"] == "heatmap"
    dm = wgbs.chart(finished["id"], "dmrs")
    assert dm["type"] == "scatter" and len(dm["x"]) == len(truth["dmrs"])
    assert wgbs.dmrs(finished["id"])["total"] == len(truth["dmrs"])
    g = wgbs.genes(finished["id"])
    assert g["rows"] and "body_CA_mean_case" in g["rows"][0]
    assert len(wgbs.qc_table(finished["id"])["rows"]) == 6
    z = wgbs.bundle(finished["id"])
    assert z.stat().st_size > 1000
    import zipfile
    assert not any(n.endswith(".bam") for n in zipfile.ZipFile(z).namelist())
    ctx = wgbs.chat_context(finished["id"], "Is G05 near a DMR?")
    assert ctx["samples_table"] and ctx["differential"]["n_dmrs"] == len(truth["dmrs"]) and ctx.get("asked_genes_levels")
    with pytest.raises(KeyError):
        wgbs.safe_file(finished["id"], "../../job.json")


# ---- the site's example: real data (Lister et al. 2013), from WGBS_EXAMPLE_FROM (the files already downloaded) ------
def test_real_example(tmp_path, monkeypatch):
    cb = Path(os.environ.get("WGBS_CODEBANK") or "/home/user/wgbs-codebank")
    r, src = os.environ.get("WGBS_RSCRIPT"), os.environ.get("WGBS_EXAMPLE_FROM")
    if not r or not src or not (cb / "scripts" / "make_example_data.R").exists():
        pytest.skip("set WGBS_RSCRIPT and WGBS_EXAMPLE_FROM (a folder with the Lister 2013 files) to run the real example (~10 min)")
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setenv("WGBS_CODEBANK", str(cb))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    spec = wgbs.example_spec()
    assert spec["input_kind"] == "calls" and len(spec["rows"]) == 6 and spec["control"] == "glia" and spec["case"] == "neuron"
    assert {r["group"] for r in spec["rows"]} == {"neuron", "glia"} and spec["options"] == {"chromosomes": ["chr19"]}
    assert all(r["sample_id"].startswith(r["group"]) for r in spec["rows"])          # names from the example's sheet
    assert wgbs.check(spec)["ok"], wgbs.check(spec)
    j = _run_to_end(spec, 3600)
    assert j["status"] == "success", j.get("error")
    gm = wgbs.overview(j["id"])["summaries"]["levels"]["group_means"]
    assert gm["neuron"]["mCA"] > 2.5 * gm["glia"]["mCA"], gm


def test_linked_files_count_but_paths_cannot_leave_the_folder(tmp_path):
    real = calls_folder(tmp_path / "geo_downloads")
    d = tmp_path / "data" / "study"
    d.mkdir(parents=True)
    for n in LISTER:
        (d / n).symlink_to(real / n)           # data linked into the chosen folder
    (tmp_path / "data" / "secret.txt").write_text("x")
    spec = {"folder": str(d), **wgbs.inspect_folder(d)}
    for r in spec["rows"]:
        r["group"] = "neuron" if r["sample_id"].endswith("pos") else "glia"
    spec.update(control="glia", case="neuron")
    assert wgbs.check(spec)["ok"]
    assert wgbs._within(d, LISTER[0]) == d / LISTER[0]
    assert wgbs._within(d, "../secret.txt") is None and wgbs._within(d, "/etc/passwd") is None


def test_check_endpoint_resolves_the_picked_folder(tmp_path, monkeypatch):
    """The browser sends the picked token, not the path: the check must look at the resolved folder."""
    from fastapi.testclient import TestClient
    from app.main import app
    root = tmp_path / "lab"
    calls_folder(root / "brain")
    monkeypatch.setenv("SERVER_FILE_ROOTS", f"Lab={root}")
    c = TestClient(app)
    info = c.post("/api/wgbs/inspect", json={"server": "lab:brain"}).json()
    for r in info["rows"]:
        r["group"] = "neuron" if r["sample_id"].endswith("pos") else "glia"
    spec = {"server": "lab:brain", "files": info["files"], "pick": info["pick"], "rows": info["rows"], "control": "glia", "case": "neuron"}
    chk = c.post("/api/wgbs/check", json=spec).json()
    assert chk["ok"], chk
