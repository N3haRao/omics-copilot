"""Rare-disease workspace: folder inspection, the setup assistant and checks, and (when the RNA-seq code bank with the
rare module and its R are available) the example, real patients from Kremer et al. 2017, run and read back through
every results endpoint."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from app import rare
from app.config import settings
from app.llm.scripted import ScriptedLLM


def fake_folder(d: Path, n: int = 40) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    ids = [f"S{i:02d}" for i in range(1, n + 1)]
    with open(d / "counts.tsv", "w") as fh:
        fh.write("gene_id\t" + "\t".join(ids) + "\n")
        for g in range(30):
            fh.write(f"G{g}\t" + "\t".join(str(10 + g + i) for i in range(n)) + "\n")
    (d / "genes.gtf").write_text('chr1\tt\texon\t1\t100\t.\t+\t.\tgene_id "G1"; gene_name "G1"; transcript_id "T1";\n')
    (d / "junctions.tsv").write_text("seqnames\tstart\tend\tstrand\t" + "\t".join(ids) + "\nchr1\t10\t50\t*\t" + "\t".join("3" for _ in ids) + "\n")
    (d / "sites.tsv").write_text("seqnames\tstart\tend\tstrand\tspliceSiteID\ttype\t" + "\t".join(ids) + "\nchr1\t9\t10\t*\t1\tDonor\t" + "\t".join("1" for _ in ids) + "\n")
    (d / "S01_alleles.tsv").write_text("contig\tposition\trefAllele\taltAllele\trefCount\taltCount\ttotalCount\nchr1\t5\tA\tG\t10\t10\t20\n")
    (d / "S01.vcf").write_text("##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS01\nchr1\t5\t.\tA\tG\t50\tPASS\t.\tGT\t0/1\n")
    return d


def test_inspect_finds_every_kind_of_file(tmp_path):
    info = rare.inspect_folder(fake_folder(tmp_path / "data"))
    assert info["pick"] == {"counts_file": "counts.tsv", "gtf_file": "genes.gtf", "junction_counts_file": "junctions.tsv",
                            "site_counts_file": "sites.tsv"}
    assert len(info["rows"]) == 40 and all(r["role"] == "control" for r in info["rows"])
    s01 = info["rows"][0]
    assert s01["allele_counts"] == "S01_alleles.tsv" and s01["vcf"] == "S01.vcf"
    (tmp_path / "empty").mkdir()
    with pytest.raises(rare.RareError):
        rare.inspect_folder(tmp_path / "empty")


def test_sample_sheet_is_used_when_present(tmp_path):
    d = fake_folder(tmp_path / "data", n=6)
    (d / "samples.csv").write_text("sample_id,role,family_id\nS01,patient,F1\nS02,mother,F1\nS03,control,\nS04,control,\nS05,control,\nS06,control,\n")
    info = rare.inspect_folder(d)
    assert info["pick"]["sample_sheet"] == "samples.csv"
    assert [(r["sample_id"], r["role"]) for r in info["rows"][:2]] == [("S01", "proband"), ("S02", "parent")]


def spec_for(tmp_path, n=40):
    d = fake_folder(tmp_path / "data", n=n)
    info = rare.inspect_folder(d)
    return {"folder": str(d), **info}


def test_assistant_sets_roles_and_genes_but_invents_nothing(tmp_path):
    spec = spec_for(tmp_path)
    llm = ScriptedLLM([{"answer": "S01 is the patient, S02 the mother.", "title": "Family 1",
                        "roles": [{"sample_id": "S01", "role": "proband", "family_id": "F1", "sex": "female"},
                                  {"sample_id": "S02", "role": "parent", "family_id": "F1"},
                                  {"sample_id": "GHOST", "role": "proband"}],
                        "candidate_genes": ["timmdc1", "NDUFS4", "not a gene!"]}])
    r = rare.assist(spec, [{"role": "user", "text": "S01 is the patient (female), S02 her mother; we suspect TIMMDC1 or NDUFS4"}], llm)
    roles = {x["sample_id"]: x for x in r["setup"]["rows"]}
    assert roles["S01"]["role"] == "proband" and roles["S01"]["family_id"] == "F1" and roles["S02"]["role"] == "parent"
    assert "GHOST" not in roles
    assert r["setup"]["candidate_genes"] == ["TIMMDC1", "NDUFS4"] and set(r["changes"]) == {"roles", "candidate_genes", "title"}


def test_checks(tmp_path):
    spec = spec_for(tmp_path)
    c = rare.check(spec)
    assert not c["ok"] and any("patient" in l["text"] for l in c["lines"] if l["status"] == "fail")
    spec["rows"][0]["role"] = "proband"
    c = rare.check(spec)
    assert c["ok"], c
    text = " ".join(l["text"] for l in c["lines"])
    assert "40 samples for expression" in text and "Allele counts for S01" in text and "VCF" in text
    small = spec_for(tmp_path / "small", n=8)
    small["rows"][0]["role"] = "proband"
    assert any("8 samples for expression" in l["text"] and l["status"] == "warn" for l in rare.check(small)["lines"])


def test_job_writes_sheet_and_config(tmp_path, monkeypatch):
    spec = spec_for(tmp_path)
    spec["rows"][0].update(role="proband", family_id="F 1")
    spec["candidate_genes"] = ["TIMMDC1"]
    monkeypatch.setattr(settings, "data_dir", tmp_path / "home")
    monkeypatch.setattr(rare.rare_jobs._pool, "submit", lambda *a, **k: None)
    job = rare.rare_jobs.start(spec)
    d = tmp_path / "home" / "rare" / "jobs" / job["id"]
    import yaml
    cfg = yaml.safe_load((d / "rare.yaml").read_text())
    assert cfg["counts_file"].endswith("counts.tsv") and cfg["candidate_genes"] == ["TIMMDC1"]
    sheet = (d / "samples.tsv").read_text().splitlines()
    assert sheet[1].startswith("S01\tproband\tF_1\t") and sheet[1].split("\t")[4].endswith("S01_alleles.tsv")
    assert job["probands"] == ["S01"]


# ---- the example, run for real (RNA-seq code bank with the rare module + its R): real patients ----------------
@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    cb = Path(os.environ.get("RARE_CODEBANK") or "/home/user/rnaseq-codebank")
    r = os.environ.get("RARE_RSCRIPT")
    if not (cb / "rare" / "scripts" / "run_rare.R").exists() or not r or not Path(r).is_file():
        pytest.skip("set RARE_CODEBANK and RARE_RSCRIPT to run the rare-disease integration test")
    home = tmp_path_factory.mktemp("rarehome")
    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "data_dir", home / "data")
    mp.setattr(settings, "codebank_dir", cb)
    from app import codebank
    if hasattr(codebank.manifest, "cache_clear"):
        codebank.manifest.cache_clear()
    spec = rare.example_spec()
    expected = json.loads((rare.example_dir() / "expected.json").read_text())
    assert expected["probands"] == ["sample1", "sample3"] and not (rare.example_dir() / "truth.json").exists()
    assert [x["sample_id"] for x in spec["rows"] if x["role"] == "proband"] == ["sample1", "sample3"]
    assert rare.check(spec)["ok"], rare.check(spec)
    job = rare.rare_jobs.start(spec)
    for _ in range(900):
        j = rare.rare_jobs.load(job["id"])
        if j["status"] in rare.FINAL:
            break
        time.sleep(1)
    yield j
    mp.undo()


def test_example_runs_and_reads_back(finished):
    assert finished["status"] == "success", finished.get("error")
    ov = rare.overview(finished["id"])
    assert ov["done"] and all(s["status"] == "done" for s in ov["progress"])
    assert any("MCOLN1" in h for h in ov["headline"]), ov["headline"]
    c3 = rare.candidates(finished["id"], "sample3")["rows"]
    assert c3[0]["gene"] == "MCOLN1" and c3[0]["splicing"]
    spec = rare.chart(finished["id"], "splicing", "sample1")
    assert spec["type"] == "scatter" and "TIMMDC1" in spec["label"]
    assert rare.chart(finished["id"], "expression", "sample1")["type"] == "message"     # no gene counts in the example
    assert rare.qc_table(finished["id"])["rows"]
    assert rare.bundle(finished["id"]).stat().st_size > 1000
    ctx = rare.chat_context(finished["id"], "is MCOLN1 abnormal?")
    assert ctx["patients"]["sample3"]["candidates"][0]["gene"] == "MCOLN1" and ctx["patients"]["sample3"]["asked_splicing"]
    with pytest.raises(KeyError):
        rare.safe_file(finished["id"], "../../job.json")


def test_check_endpoint_resolves_the_picked_folder(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    fake_folder(tmp_path / "lab" / "cohort")
    monkeypatch.setenv("SERVER_FILE_ROOTS", f"Lab={tmp_path / 'lab'}")
    c = TestClient(app)
    info = c.post("/api/rare/inspect", json={"server": "lab:cohort"}).json()
    info["rows"][0]["role"] = "proband"
    chk = c.post("/api/rare/check", json={"server": "lab:cohort", "files": info["files"], "pick": info["pick"], "rows": info["rows"]}).json()
    assert chk["ok"], chk
