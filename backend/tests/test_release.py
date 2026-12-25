"""Code bank releases reach the site through integrate -> review -> approve (and rollback), on local git only.

A scripted stand-in plays the coding model, so the flow is tested without Ollama:
  A. a release the site already handles: no agent, ready, approved only by the releasing bioinformatician
  B. a release that needs a site change (a new upload handler): the agent edits extras.py in the staging copy,
     cannot touch the code bank, the release tooling or the contract test; the final checks are rerun by the
     command; approval merges it; rollback puts the previous version back
  C. a model that stops answering: not ready, approval refused
Needs CODEBANK_DIR to point at a code bank with site blocks (v0.6.0+), and R for the contract test.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import codebank
from app.config import settings
from app.llm.base import LLMUnavailable
from app.llm.scripted import ScriptedLLM
from app.release import cli
from app.release.workspace import ToolError, Workspace

SITE = Path(__file__).resolve().parents[2]


def has_site_blocks() -> bool:
    mods = codebank.manifest().get("modules") or {}
    return bool(mods) and all("site" in (m or {}) for m in mods.values())


def site_is_git() -> bool:
    return shutil.which("git") is not None and subprocess.run(
        ["git", "-C", str(SITE), "rev-parse", "--is-inside-work-tree"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not has_site_blocks() or not site_is_git(),
                                reason="needs a code bank with site blocks (v0.6.0+), git, and the site as a git repository")


def sh(cwd, *args):
    r = subprocess.run(list(args), cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def tag(repo: Path, t: str, who: str = "alice"):
    sh(repo, "git", "-c", "user.name=x", "-c", "user.email=x@x", "tag", "-a", t, "-m", f"Code bank {t}\nreleased-by: {who}")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    sh(h, "git", "clone", "-q", str(settings.codebank_dir), "codebank")
    # the real code bank's own release tags come with the clone; the tests make their own
    tags = sh(h / "codebank", "git", "tag", "-l").split()
    if tags:
        sh(h / "codebank", "git", "tag", "-d", *tags)
    sh(h, "git", "clone", "-q", str(SITE), "copilot")
    # its own branch: SITE may itself be a staging copy on release/<tag> (the release check runs these tests there)
    sh(h / "copilot", "git", "checkout", "-q", "-B", "site-under-test")
    # the live site = this working tree's code (committed or not), so the test checks what is being developed
    for d in ("backend/app", "backend/tests"):
        shutil.rmtree(h / "copilot" / d)
        shutil.copytree(SITE / d, h / "copilot" / d, ignore=shutil.ignore_patterns("__pycache__"))
    sh(h / "copilot", "git", "add", "-A")
    sh(h / "copilot", "git", "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", "site under test")
    tag(h / "codebank", "v0.6.0")
    monkeypatch.setenv("RELEASE_FINAL_TESTS", "tests_quick")
    for k in ("RELEASE_BANK", "COPILOT_CODEBANK_REPO"):     # e.g. when these tests run inside a release check
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("COPILOT_RESTART_CMD", raising=False)
    return cli.Paths(home=h, codebank=h / "codebank", site=h / "copilot")


NEW_HANDLER = '''def _h_lines(spec: dict, uploads: list[Upload], folder: Path, ctx: dict) -> dict:
    """A plain text file, one item per line; the parameter gets its path."""
    name, fh = uploads[0]
    return {_sets(spec)[0]: str(_save_upload(fh, folder / Path(name).name))}


# name -> (handler, runs even when nothing was uploaded)'''


def add_toy_module(cb: Path):
    """Code bank v0.6.1: a module whose upload needs a handler the site does not have yet."""
    import yaml
    m = yaml.safe_load((cb / "manifest" / "tools.yaml").read_text())
    m["version"] = "0.6.1"
    m["modules"]["genelist"] = {
        "description": "Scores a gene list.", "entry_point": "genelist/run.R", "steps": [{"id": 1, "name": "G01", "critical": True}],
        "parameters": {"list_file": {"type": "path"}, "run_name": {"type": "string", "default": "genelist"}},
        "site": {"attach_to": "run", "title": "Gene list score",
                 "inputs": [{"name": "genes", "handler": "lines", "sets": "list_file", "label": "Gene list", "required": True}],
                 "results": {}}}
    (cb / "manifest" / "tools.yaml").write_text(yaml.safe_dump(m, sort_keys=False))
    (cb / "genelist").mkdir()
    (cb / "genelist" / "run.R").write_text("cat('Step 1/1: G01 ...\\n')\n")
    with open(cb / "CHANGELOG.md", "a") as f:
        f.write("\n## v0.6.1\n\n- New genelist module (upload: a plain gene list).\n")
    sh(cb, "git", "add", "-A")
    sh(cb, "git", "-c", "user.name=alice", "-c", "user.email=a@x", "commit", "-q", "-m", "genelist module")
    tag(cb, "v0.6.1")


def test_release_without_site_changes(home):
    pend = cli.integrate(home, "v0.6.0", agent_mode="auto", final_tests="tests_quick", out=lambda *_: None)
    assert pend["ready"] and not pend["agent_used"] and pend["files_changed"] == []
    review = (home.staging("v0.6.0") / "RELEASE_REVIEW.md").read_text()
    assert "Not needed: the site already works" in review and "ops/release approve v0.6.0" in review
    with pytest.raises(cli.ReleaseError, match="released by alice"):
        cli.approve(home, "v0.6.0", user="bob", out=lambda *_: None)
    # a codebank/ folder left in the site from when the code bank was a submodule: not a change
    sub = home.site / "codebank"
    shutil.rmtree(sub, ignore_errors=True)
    sh(home.site, "git", "clone", "-q", str(home.codebank), "codebank")
    assert cli._site_changed(home.site) == ""
    readme = home.site / "README.md"
    readme.write_text(readme.read_text() + "edited on the server\n")        # a real local edit still blocks approval
    with pytest.raises(cli.ReleaseError, match="uncommitted changes"):
        cli.approve(home, "v0.6.0", user="alice", out=lambda *_: None)
    sh(home.site, "git", "checkout", "--", "README.md")
    live = cli.approve(home, "v0.6.0", user="alice", out=lambda *_: None)
    assert live["approved_by"] == "alice"
    assert (home.site / "CODEBANK_RELEASE").read_text().startswith("v0.6.0 ")
    assert home.live_link.resolve() == (home.releases / "v0.6.0").resolve()
    assert "Live: v0.6.0" in cli.status(home) and "Pending: none" in cli.status(home)


REVIEWER = ScriptedLLM(lambda system, user, schema: (
    {"what_it_does": "Prints the step name.", "changes": [{"what": "New script.", "kind": "other", "lines": "1"}],
     "earlier_results_change": "no", "changelog": "matches"} if "what_it_does" in schema["properties"]
    else {"headline": "Adds a genelist module."}))


def test_release_that_needs_the_agent(home):
    cli.integrate(home, "v0.6.0", final_tests="tests_quick", out=lambda *_: None)
    cli.approve(home, "v0.6.0", user="alice", out=lambda *_: None)
    add_toy_module(home.codebank)
    ext = "backend/app/extras.py"
    script = ScriptedLLM([
        {"thought": "Try to fix the code bank instead.", "action": "write_file", "path": "codebank/manifest/tools.yaml", "content": "x"},
        {"thought": "Loosen the check.", "action": "replace_in_file", "path": "backend/tests/test_module_contract.py", "old": "a", "new": "b"},
        {"thought": "Change the tooling.", "action": "write_file", "path": "backend/app/release/cli.py", "content": "x"},
        {"thought": "What does the release need?", "action": "read_codebank", "path": "manifest/tools.yaml"},
        {"thought": "Find the handlers.", "action": "search", "query": "HANDLERS", "path": "backend/app"},
        {"thought": "Add a 'lines' handler.", "action": "replace_in_file", "path": ext,
         "old": "# name -> (handler, runs even when nothing was uploaded)", "new": NEW_HANDLER},
        {"thought": "Register it.", "action": "replace_in_file", "path": ext,
         "old": '    "annotation": (_h_annotation, True),\n}', "new": '    "annotation": (_h_annotation, True),\n    "lines": (_h_lines, False),\n}'},
        {"thought": "Check.", "action": "run_check", "check": "manifest"},
        {"thought": "Done.", "action": "finish", "summary": "Added a 'lines' upload handler to extras.py for the genelist module.",
         "manual_review": ["Open a run and check the Gene list score card."]},
    ])
    pend = cli.integrate(home, "v0.6.1", llm=script, final_tests="tests_quick", out=lambda *_: None, review_llm=REVIEWER)
    assert pend["agent_used"] and pend["files_changed"] == [ext], pend
    assert pend["ready"], (home.staging("v0.6.1") / "RELEASE_REVIEW.md").read_text()[-3000:]
    log = [json.loads(x) for x in (home.staging("v0.6.1") / "agent_log.jsonl").read_text().splitlines()]
    assert "off limits" in log[0]["result"] and "may not be changed" in log[1]["result"] and "may not be changed" in log[2]["result"]
    assert log[7]["result"].startswith("PASSED")
    review = (home.staging("v0.6.1") / "RELEASE_REVIEW.md").read_text()
    assert "Added a 'lines' upload handler" in review and "- [ ] Open a run" in review and "_h_lines" in review
    assert "## v0.6.1" in review                                  # the CHANGELOG entry is shown
    assert "_h_lines" not in (home.site / ext).read_text()        # live site untouched until approved
    cli.approve(home, "v0.6.1", user="alice", out=lambda *_: None)
    assert "_h_lines" in (home.site / ext).read_text()
    assert home.live_link.resolve() == (home.releases / "v0.6.1").resolve()
    cli.rollback(home, yes=True, user="alice", out=lambda *_: None)
    assert "_h_lines" not in (home.site / ext).read_text()
    assert home.live_link.resolve() == (home.releases / "v0.6.0").resolve()
    assert "Live: v0.6.0" in cli.status(home)


def test_changelog_request_and_repair_round(home, monkeypatch):
    """The agent works when the CHANGELOG asks for site changes even though the first checks pass, and gets one
    repair round when a final check then fails (here: the quick tests fail once, as a too-strict test would)."""
    cb = home.codebank
    with open(cb / "CHANGELOG.md", "a") as f:
        f.write("\n## v0.6.1\n\n- A module change.\n\n### For the copilot\n\n- Offer the new analysis from FASTQ results.\n")
    sh(cb, "git", "-c", "user.name=alice", "-c", "user.email=a@x", "commit", "-q", "-am", "site request")
    tag(cb, "v0.6.1")
    calls = {"tests_quick": 0}
    real = cli.Workspace.run_check

    def flaky(self, name):
        if name == "tests_quick":
            calls["tests_quick"] += 1
            if calls["tests_quick"] == 2:                      # 1 = first check, 2 = first final check, 3 = after repair
                return False, "FAILED tests/test_extras.py::test_x - assert {'a', 'b', 'c'} == {'a', 'b'}"
        return real(self, name)
    monkeypatch.setattr(cli.Workspace, "run_check", flaky)
    script = ScriptedLLM([
        {"thought": "Read the request.", "action": "finish", "summary": "Looked at the FASTQ request; nothing to change yet."},
        {"thought": "Fix the strict test.", "action": "finish", "summary": "Made test_x check a subset of the modules."},
    ])
    lines = []
    pend = cli.integrate(home, "v0.6.1", llm=script, final_tests="tests_quick", out=lines.append, code_review="never")
    assert pend["ready"] and pend["agent_used"] and calls["tests_quick"] == 3, (pend, lines)
    assert any("For the copilot" in x for x in lines) and any("repair round" in x for x in lines)
    review = (home.staging("v0.6.1") / "RELEASE_REVIEW.md").read_text()
    assert "Round 1: Looked at the FASTQ request" in review and "Round 2: Made test_x check a subset" in review


def test_model_that_stops_is_not_approvable(home):
    add_toy_module(home.codebank)
    pend = cli.integrate(home, "v0.6.1", llm=ScriptedLLM(lambda *_: (_ for _ in ()).throw(LLMUnavailable("Ollama is not running"))),
                         final_tests="tests_quick", out=lambda *_: None)
    assert not pend["ready"] and pend["checks"]["manifest"] is False
    review = (home.staging("v0.6.1") / "RELEASE_REVIEW.md").read_text()
    assert pend["code_review"] == "not_done" and "Not done: the model stopped answering" in review
    assert "model_error" in review and "handler 'lines'" in review
    with pytest.raises(cli.ReleaseError, match="not ready"):
        cli.approve(home, "v0.6.1", user="alice", out=lambda *_: None)


def test_workspace_limits(tmp_path):
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "x.py").write_text("a = 1\na = 1\n")
    ws = Workspace(tmp_path, tmp_path)
    for bad in ("../outside.txt", "data/jobs/x.json", ".git/config", "codebank/R/utils.R"):
        with pytest.raises(ToolError):
            ws.write_file(bad, "x")
    with pytest.raises(ToolError, match="exactly once"):
        ws.replace_in_file("backend/app/x.py", "a = 1", "a = 2")
    with pytest.raises(ToolError, match="Unknown check"):
        ws.run_check("rm -rf /")
    assert ws.write_file("backend/app/new.py", "b = 2\n").startswith("Wrote") and ws.changed == {"backend/app/new.py"}


def test_codebank_review(home):
    """Every release: the agent reads each changed code file; the site checks its line numbers, finds changed defaults
    and files the CHANGELOG does not mention by itself, and the review leads RELEASE_REVIEW.md."""
    import yaml
    cb = home.codebank
    cli.integrate(home, "v0.6.0", final_tests="tests_quick", out=lambda *_: None)
    cli.approve(home, "v0.6.0", user="alice", out=lambda *_: None)
    m = yaml.safe_load((cb / "manifest" / "tools.yaml").read_text())
    mod, prm = next((k, n) for k, v in m["modules"].items() for n, d in (v.get("parameters") or {}).items()
                    if isinstance(d, dict) and isinstance(d.get("default"), (int, float)) and not isinstance(d.get("default"), bool))
    old = m["modules"][mod]["parameters"][prm]["default"]
    m["modules"][mod]["parameters"][prm]["default"] = old + 1
    (cb / "manifest" / "tools.yaml").write_text(yaml.safe_dump(m, sort_keys=False))
    script = cb / "scripts" / "03_exploratory.R"
    lines = script.read_text().splitlines()
    lines[29] = lines[29] + "  # changed"
    script.write_text("\n".join(lines) + "\n")
    (cb / "R" / "new_helper.R").write_text("helper <- function(x) x + 1\n")
    with open(cb / "CHANGELOG.md", "a") as f:
        f.write("\n## v0.6.1\n\n- 03_exploratory: clearer outlier messages.\n")
    sh(cb, "git", "add", "-A")
    sh(cb, "git", "-c", "user.name=alice", "-c", "user.email=a@x", "commit", "-q", "-m", "v0.6.1")
    tag(cb, "v0.6.1")

    def answer(system, user, schema):
        if "what_it_does" not in schema["properties"]:
            return {"headline": "Outlier messages and a new helper.", "results_may_change": ["none"], "check_by_hand": ["the helper"]}
        if "## File: scripts/03_exploratory.R" in user:
            return {"what_it_does": "PCA and outlier flags.", "earlier_results_change": "no", "changelog": "matches",
                    "changes": [{"what": "Comment added.", "kind": "messages", "lines": "30"},
                                {"what": "Made-up change.", "kind": "method", "lines": "2-3"}]}
        return {"what_it_does": "Adds one.", "changes": [{"what": "New helper.", "kind": "other", "lines": "1"}],
                "earlier_results_change": "no", "changelog": "not_mentioned", "changelog_note": "Not in the entry."}
    reviewer = ScriptedLLM(answer)
    pend = cli.integrate(home, "v0.6.1", agent_mode="auto", final_tests="tests_quick", out=lambda *_: None, review_llm=reviewer)
    assert pend["ready"] and not pend["agent_used"] and pend["code_review"] == "done"
    assert len(reviewer.calls) == 3                                # two code files + the summary
    ex_call = next(c["user"] for c in reviewer.calls if "## File: scripts/03_exploratory.R" in c["user"])
    assert "\n   30  " in ex_call and "```diff" in ex_call             # the new file with line numbers, and the diff
    rv = json.loads((home.staging("v0.6.1") / "codebank_review.json").read_text())
    files = {f["path"]: f for f in rv["files"]}
    ex = files["scripts/03_exploratory.R"]
    assert [c["verified"] for c in ex["changes"]] == [True, False] and ex["in_changelog"] is True
    assert files["R/new_helper.R"]["in_changelog"] is False and files["manifest/tools.yaml"]["kind"] == "config"
    assert {"where": f"manifest: {mod}", "name": prm, "old": old, "new": old + 1} in rv["defaults"]
    review = (home.staging("v0.6.1") / "RELEASE_REVIEW.md").read_text()
    assert review.index("read by the release agent") < review.index("## The CHANGELOG entry") < review.index("## Checks before")
    assert "**In short:** Outlier messages and a new helper." in review
    assert "`R/new_helper.R` changed but the CHANGELOG does not mention it." in review
    assert "not verified" in review and f"`{prm}` | {old} | {old + 1}" in review
    assert "Code changed but no test file did." in review


def test_example_data_comes_along_to_a_new_release(tmp_path):
    """data/example/ is made once per server and is not in git: approving a release keeps it."""
    old, new = tmp_path / "v0.8.0", tmp_path / "v0.9.0"
    (old / "data" / "example" / "airway").mkdir(parents=True)
    (old / "data" / "example" / "airway" / "airway_counts.csv").write_text("gene_id,S1\nG1,5\n")
    (new / "data" / "example" / "pasilla").mkdir(parents=True)                # already made for the new release
    (new / "data" / "example" / "pasilla" / "x.csv").write_text("new")
    (old / "data" / "example" / "pasilla").mkdir()
    (old / "data" / "example" / "pasilla" / "x.csv").write_text("old")
    cli._carry_examples(old, new)
    assert (new / "data" / "example" / "airway" / "airway_counts.csv").read_text().startswith("gene_id")
    assert (new / "data" / "example" / "pasilla" / "x.csv").read_text() == "new"    # never overwritten
    cli._carry_examples(tmp_path / "missing", new)                                     # nothing to carry: no error


def test_approve_copies_examples_from_the_code_bank_checkout(tmp_path, monkeypatch):
    """On fuji the examples were made in the code bank checkout, not in a release folder."""
    class P:  # the paths _point_live uses
        home = tmp_path
        releases = tmp_path / "codebank-releases"
        codebank = tmp_path / "codebank"
        live_link = tmp_path / "codebank-live"
    (P.codebank / "data" / "example" / "airway").mkdir(parents=True)
    (P.codebank / "data" / "example" / "airway" / "a.csv").write_text("x")
    (P.releases / "v0.9.0").mkdir(parents=True)
    monkeypatch.setattr(cli, "_checkout_release", lambda p, tag: p.releases / tag)
    cli._point_live(P, "v0.9.0")
    assert (P.releases / "v0.9.0" / "data" / "example" / "airway" / "a.csv").exists()
    assert P.live_link.resolve() == (P.releases / "v0.9.0").resolve()


# ---- every code bank the same way (--bank msi / wgbs) ---------------------------------------------------------
def fake_wgbs_codebank(d: Path, version: str) -> None:
    (d / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "R").mkdir(exist_ok=True)
    (d / "manifest").mkdir(exist_ok=True)
    (d / "scripts" / "run_wgbs.R").write_text("cat('Step 1/1: W01_validate_inputs ...\\n')\n")
    (d / "R" / "utils.R").write_text(f'CODE_BANK_VERSION <- "{version}"\n')
    (d / "manifest" / "tools.yaml").write_text(f"code_bank: wgbs-codebank\nversion: {version}\n")
    with open(d / "CHANGELOG.md", "a") as f:
        f.write(f"\n## v{version} (2026-12-24)\n\n- Version {version}.\n")


def test_other_code_banks_release_the_same_way(home, monkeypatch):
    from app import wgbs
    monkeypatch.delenv("WGBS_RSCRIPT", raising=False)       # no real analysis against the toy code bank
    monkeypatch.delenv("WGBS_CODEBANK", raising=False)
    monkeypatch.delenv("RELEASE_BANK", raising=False)
    cb = home.home / "wgbs-codebank"
    cb.mkdir()
    sh(cb, "git", "init", "-q")
    fake_wgbs_codebank(cb, "0.1.0")
    sh(cb, "git", "add", "-A")
    sh(cb, "git", "-c", "user.name=alice", "-c", "user.email=a@x", "commit", "-q", "-m", "0.1.0")
    tag(cb, "v0.1.0")
    p = cli.Paths(home=home.home, site=home.site, bank="wgbs")
    assert p.codebank == cb and p.staging("v0.1.0") == home.home / "staging" / "wgbs-v0.1.0"

    # before any release is approved the site uses the clone; after approval, the approved release
    monkeypatch.setenv("COPILOT_HOME", str(home.home))
    assert wgbs.codebank_dir() == cb
    pend = cli.integrate(p, "v0.1.0", agent_mode="never", final_tests="tests_quick", out=lambda *_: None)
    assert pend["ready"] and pend["bank"] == "wgbs" and pend["branch"] == "release/wgbs-v0.1.0", pend
    review = (p.staging("v0.1.0") / "RELEASE_REVIEW.md").read_text()
    assert "DNA methylation code bank v0.1.0" in review and "ops/release approve v0.1.0 --bank wgbs" in review
    assert "## v0.1.0" in review                                        # its CHANGELOG entry
    cli.approve(p, "v0.1.0", user="alice", out=lambda *_: None)
    assert (home.home / "wgbs-codebank-live").resolve() == (home.home / "wgbs-codebank-releases" / "v0.1.0").resolve()
    assert wgbs.codebank_dir() == (home.home / "wgbs-codebank-releases" / "v0.1.0").resolve()
    assert (home.site / "WGBS_CODEBANK_RELEASE").read_text().startswith("v0.1.0 ")
    # the RNA-seq code bank's releases are separate
    assert cli.Paths(home=home.home, site=home.site).load()["live"] is None
    assert not (home.home / "codebank-live").exists()

    # the next version goes live only once approved; rollback goes back one version, then to the clone
    fake_wgbs_codebank(cb, "0.1.1")
    sh(cb, "git", "add", "-A")
    sh(cb, "git", "-c", "user.name=alice", "-c", "user.email=a@x", "commit", "-q", "-m", "0.1.1")
    tag(cb, "v0.1.1")
    cli.integrate(p, "v0.1.1", agent_mode="never", final_tests="tests_quick", out=lambda *_: None)
    assert wgbs.codebank_dir() == (home.home / "wgbs-codebank-releases" / "v0.1.0").resolve()
    cli.approve(p, "v0.1.1", user="alice", out=lambda *_: None)
    assert wgbs.codebank_dir().name == "v0.1.1"
    cli.rollback(p, yes=True, user="alice", out=lambda *_: None)
    assert wgbs.codebank_dir().name == "v0.1.0"
    cli.rollback(p, yes=True, user="alice", out=lambda *_: None)
    assert not (home.home / "wgbs-codebank-live").exists() and wgbs.codebank_dir() == cb

    # status of every code bank; a bad bank name
    out = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a))))
    assert cli.main(["--home", str(home.home), "status"]) == 0
    text = "\n".join(out)
    assert "[rnaseq]" in text and "[msi]" in text and "[wgbs]" in text and "(not cloned)" in text
    with pytest.raises(cli.ReleaseError, match="Unknown code bank"):
        cli.Paths(home=home.home, bank="atac")
