"""Bring a code bank release into the site: integrate (staging + checks + agent), approve, status, rollback.

Every code bank the site runs goes through the same steps (--bank, default rnaseq): RNA-seq (rnaseq), spatial
lipidomics (msi) and DNA methylation (wgbs). Everything is local folders and git on the server; GitHub is not needed.

    $COPILOT_HOME/
      copilot/                          the live site (git, this repository)
      <repo>/                           the bioinformatician's code bank (git); releases are tags vX.Y.Z
      <repo>-releases/<tag>/            each released version, checked out at its tag (read-only use)
      <repo>-live -> <repo>-releases/<approved tag>      what the running site uses
      staging/<name>/site/              staging copy of the site (git worktree, branch release/<name>)
      staging/<name>/RELEASE_REVIEW.md, agent_log.jsonl
      release-state[-<bank>].json       live release, pending release, history

    repos: codebank (rnaseq), msi-codebank (msi), wgbs-codebank (wgbs); <name> is the tag for rnaseq
    (staging/v0.10.0) and <bank>-<tag> for the others (staging/msi-v0.4.2).

    python -m app.release integrate v0.6.0 [--bank msi]     (run by the code bank's scripts/release.sh)
    python -m app.release approve v0.6.0 [--bank msi]       (by the bioinformatician who made the release)
    python -m app.release status | rollback --yes [--bank msi]
"""

import argparse
import getpass
import json
import os
import shutil
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import codebank_review
from .agent import ReleaseAgent
from .workspace import Workspace

SITE_ROOT = Path(__file__).resolve().parents[3]
BOT = ["-c", "user.name=Copilot release agent", "-c", "user.email=release-agent@localhost"]


class ReleaseError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed in {repo}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


# Each code bank the site runs. env: what the site's checks are told (the release being checked, and the
# bank's own interpreter when it is installed, so the workspace's tests run a real analysis with it).
BANKS = {
    "rnaseq": {"label": "RNA-seq code bank", "repo": "codebank", "state": "release-state.json", "marker": "CODEBANK_RELEASE",
               "first": ["manifest", "tests_quick"], "quick": ["tests/test_module_contract.py", "tests/test_unit.py"],
               "env": lambda cb, home: {"CODEBANK_DIR": str(cb)}},
    "msi": {"label": "spatial lipidomics code bank", "repo": "msi-codebank", "state": "release-state-msi.json",
            "marker": "MSI_CODEBANK_RELEASE", "first": ["tests_quick"], "quick": ["tests/test_msi.py"],
            "env": lambda cb, home: {"MSI_CODEBANK": str(cb), **_if_exists("MSI_PYTHON", home / "envs" / "msi" / "bin" / "python")}},
    "wgbs": {"label": "DNA methylation code bank", "repo": "wgbs-codebank", "state": "release-state-wgbs.json",
             "marker": "WGBS_CODEBANK_RELEASE", "first": ["tests_quick"], "quick": ["tests/test_wgbs.py"],
             "env": lambda cb, home: {"WGBS_CODEBANK": str(cb), **_if_exists("WGBS_RSCRIPT", home / "envs" / "wgbs" / "bin" / "Rscript")}},
}


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _if_exists(var: str, path: Path) -> dict:
    v = os.environ.get(var)
    if v:
        return {var: v}
    return {var: str(path)} if path.exists() else {}


class Paths:
    def __init__(self, home: Path | None = None, codebank: Path | None = None, site: Path | None = None, bank: str | None = None) -> None:
        self.bank = bank or os.environ.get("RELEASE_BANK") or "rnaseq"
        if self.bank not in BANKS:
            raise ReleaseError(f"Unknown code bank '{self.bank}' (known: {', '.join(BANKS)}).")
        self.cfg = BANKS[self.bank]
        repo = self.cfg["repo"]
        self.site = (site or SITE_ROOT).resolve()
        self.home = (home or Path(os.environ.get("COPILOT_HOME", self.site.parent))).resolve()
        self.codebank = (codebank or Path(os.environ.get("COPILOT_CODEBANK_REPO", self.home / repo))).resolve()
        self.releases = self.home / f"{repo}-releases"
        self.live_link = self.home / f"{repo}-live"
        self.staging_root = self.home / "staging"
        self.state_file = self.home / self.cfg["state"]

    def name(self, tag: str) -> str:
        """staging folder / branch name of a release: the tag for the RNA-seq code bank, <bank>-<tag> for the others."""
        return tag if self.bank == "rnaseq" else f"{self.bank}-{tag}"

    def staging(self, tag: str) -> Path:
        return self.staging_root / self.name(tag)

    def opt(self) -> str:
        """The --bank option to repeat in commands shown to people ('' for the default code bank)."""
        return "" if self.bank == "rnaseq" else f" --bank {self.bank}"

    def load(self) -> dict:
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else {"live": None, "pending": None, "history": []}

    def save(self, state: dict) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(self.state_file)


def _check_tag(tag: str) -> str:
    if not re.fullmatch(r"v\d+\.\d+\.\d+([-.][A-Za-z0-9.]+)?", tag):
        raise ReleaseError(f"'{tag}' is not a release tag like v0.6.0.")
    return tag


def tag_info(p: Paths, tag: str) -> dict:
    if not (p.codebank / ".git").exists():
        raise ReleaseError(f"No {p.cfg['label']} repository at {p.codebank} (clone it there, or set COPILOT_CODEBANK_REPO).")
    if not git(p.codebank, "tag", "-l", tag):
        raise ReleaseError(f"The code bank at {p.codebank} has no tag {tag}. Release it with scripts/release.sh first.")
    msg = git(p.codebank, "tag", "-l", "--format=%(contents)", tag)
    m = re.search(r"released-by:\s*(\S+)", msg)
    return {"tag": tag, "commit": git(p.codebank, "rev-list", "-n", "1", tag), "message": msg,
            "released_by": m.group(1) if m else git(p.codebank, "tag", "-l", "--format=%(taggername)", tag) or None}


def _changelog(text: str, tag: str) -> str:
    """The CHANGELOG section of this version, headed '## v0.4.2' or '## 0.4.2' (with or without a date)."""
    m = re.search(rf"^## v?{re.escape(tag.lstrip('v'))}\b.*?(?=^## |\Z)", text, re.M | re.S)
    return m.group(0).strip() if m else "(no CHANGELOG entry for this version)"


def _checkout_release(p: Paths, tag: str) -> Path:
    d = p.releases / tag
    if not d.exists():
        p.releases.mkdir(parents=True, exist_ok=True)
        git(p.codebank, "worktree", "add", "--detach", str(d), tag)
    return d


# ---- integrate ------------------------------------------------------------------------------------
def integrate(p: Paths, tag: str, agent_mode: str = "auto", llm=None, final_tests: str | None = None,
              max_steps: int = 40, out=print, code_review: str = "auto", review_llm=None) -> dict:
    _check_tag(tag)
    info = tag_info(p, tag)
    state = p.load()
    prev = (state.get("live") or {}).get("tag")
    cb_dir = _checkout_release(p, tag)
    out(f"{_cap(p.cfg['label'])} {tag} ({info['commit'][:7]}), released by {info['released_by'] or 'unknown'}; live now: {prev or 'none'}")

    # staging copy of the live site, on branch release/<tag>
    sdir = p.staging(tag)
    site = sdir / "site"
    if site.exists():
        git(p.site, "worktree", "remove", "--force", str(site), check=False)
    sdir.mkdir(parents=True, exist_ok=True)
    for f in ("agent_log.jsonl", "RELEASE_REVIEW.md", "codebank_review.json"):
        (sdir / f).unlink(missing_ok=True)
    base = git(p.site, "rev-parse", "HEAD")
    git(p.site, "worktree", "add", "-B", f"release/{p.name(tag)}", str(site), base)
    nm = p.site / "frontend" / "node_modules"
    if nm.exists() and not (site / "frontend" / "node_modules").exists():
        (site / "frontend" / "node_modules").symlink_to(nm)

    ws = Workspace(site, cb_dir, env_vars=p.cfg["env"](cb_dir, p.home), quick_tests=p.cfg["quick"])
    changelog = _changelog((cb_dir / "CHANGELOG.md").read_text() if (cb_dir / "CHANGELOG.md").exists() else "", tag)
    manifest_diff = git(p.codebank, "diff", f"{prev}..{tag}", "--", "manifest/tools.yaml", check=False)[:20000] if prev else "(first release on this server)"
    files_changed = git(p.codebank, "diff", "--stat", f"{prev}..{tag}", check=False)[-4000:] if prev else ""

    def get_llm():
        nonlocal llm
        if llm is None:
            from ..llm.ollama import OllamaClient
            llm = OllamaClient(model=os.environ.get("RELEASE_AGENT_MODEL", "qwen3-coder:30b"),
                               url=os.environ.get("OLLAMA_URL", "http://localhost:11434"),
                               timeout=float(os.environ.get("RELEASE_AGENT_TIMEOUT", "1200")),
                               num_ctx=int(os.environ.get("RELEASE_AGENT_CONTEXT", "32768")))
        return llm

    # 1. read what changed in the code bank itself (every release; informs the person approving)
    rv = None
    if code_review != "never" and agent_mode != "never":
        out("  reading the code bank changes ...")
        rv = codebank_review.review(p.codebank, prev, tag, changelog, review_llm or get_llm(), out=out)
        (sdir / "codebank_review.json").write_text(json.dumps(rv.to_json(), indent=2, default=str))
        n = sum(f.reviewed for f in rv.files)
        out(f"  code bank review: {rv.status}" + (f" ({n} code file(s) read)" if n else "") + (f"; {rv.reason}" if rv.reason else ""))

    first = {}
    for c in p.cfg["first"]:
        ok, txt = ws.run_check(c)
        first[c] = {"ok": ok, "output": txt[-6000:]}
        out(f"  check {c}: {'passed' if ok else 'FAILED'}")

    agent_res = None
    # The agent works when a first check fails, or when the code bank's changelog asks for site changes
    # ("For the copilot" section); and gets one repair round if the final checks fail after that.
    site_requests = bool(re.search(r"^#+\s*for the (copilot|site)\b", changelog, re.I | re.M))
    need = not all(v["ok"] for v in first.values()) or site_requests
    summaries = []

    def run_agent(task: str):
        llm = get_llm()
        out(f"  release agent ({getattr(llm, 'name', 'model')}) working in {site} ...")
        res = ReleaseAgent(llm, ws, max_steps=max_steps, log=sdir / "agent_log.jsonl").run(task)
        out(f"  agent {'finished' if res.finished else 'stopped: ' + (res.stopped_because or '')}; "
            f"files changed: {', '.join(res.changed) or 'none'}")
        if res.summary:
            summaries.append(res.summary)
        return res

    if agent_mode == "always" or (agent_mode == "auto" and need):
        if site_requests and all(v["ok"] for v in first.values()):
            out("  the CHANGELOG asks for site changes (For the copilot): the release agent works on them")
        agent_res = run_agent(_task(tag, info, prev, changelog, manifest_diff, files_changed, first,
                                    codebank_review.brief(rv) if rv else "", p.cfg["label"]))

    # final checks, always by this command (never taken from the agent's word)
    def final_checks() -> dict:
        res = {}
        plan = (["manifest"] if "manifest" in p.cfg["first"] else []) + [final_tests or os.environ.get("RELEASE_FINAL_TESTS", "tests_full")]
        if any(f.startswith("frontend/") for f in ws.changed):
            plan.append("frontend")
        for c in plan:
            ok, txt = ws.run_check(c)
            res[c] = {"ok": ok, "output": txt[-6000:]}
            out(f"  final check {c}: {'passed' if ok else 'FAILED'}")
        return res

    final = final_checks()
    if not all(v["ok"] for v in final.values()) and agent_mode != "never":
        out("  a final check failed: one repair round for the release agent")
        agent_res = run_agent(_repair_task(tag, changelog, final))
        final = final_checks()
    if agent_res is not None and len(summaries) > 1:
        agent_res.summary = "\n\n".join(f"Round {i + 1}: {t}" for i, t in enumerate(summaries))
    ready = all(v["ok"] for v in final.values())

    (site / p.cfg["marker"]).write_text(f"{tag} {info['commit']}\n")
    git(site, "add", "-A", "--", ".", ":!frontend/node_modules")
    msg = f"Integrate {p.cfg['label']} {tag}" + (" (release agent)" if ws.changed else "") + \
          (f"\n\nChanged by the release agent: {', '.join(sorted(ws.changed))}\n\n{agent_res.summary}" if agent_res and ws.changed else "")
    git(site, *BOT, "commit", "-q", "-m", msg)
    commit = git(site, "rev-parse", "HEAD")
    diffstat = git(site, "diff", "--stat", base, commit)
    diff = git(site, "diff", base, commit, "--", ".", f":!{p.cfg['marker']}")

    pending = {"tag": tag, "bank": p.bank, "codebank_commit": info["commit"], "released_by": info["released_by"], "staging": str(site),
               "branch": f"release/{p.name(tag)}", "base": base, "staging_commit": commit, "ready": ready,
               "checks": {k: v["ok"] for k, v in final.items()}, "agent_used": agent_res is not None,
               "files_changed": sorted(ws.changed), "integrated": _now(),
               "code_review": rv.status if rv else "not run"}
    state["pending"] = pending
    p.save(state)
    review = _review(pending, info, prev, changelog, first, final, agent_res, diffstat, diff, rv, p)
    (sdir / "RELEASE_REVIEW.md").write_text(review)
    out(f"\n{'READY FOR APPROVAL' if ready else 'NEEDS ATTENTION'}: read {sdir / 'RELEASE_REVIEW.md'}")
    return pending


def _task(tag, info, prev, changelog, manifest_diff, files_changed, first, code_notes="", label="code bank") -> str:
    checks = "\n\n".join(f"### {k}: {'passed' if v['ok'] else 'FAILED'}\n{v['output'][-5000:]}" for k, v in first.items())
    return f"""# Release {tag} of the {label} (previous live release: {prev or 'none'})

## CHANGELOG entry
{changelog}

## Manifest changes (git diff)
```
{manifest_diff[:12000]}
```

## Code bank files changed
```
{files_changed}
```

## What the code changes do (from the code bank review)
{code_notes or "(not reviewed)"}

## Checks of the CURRENT site against the new code bank
{checks}

Make the site work with this release (staging copy; a person reviews your changes). Use read_codebank to read the
new code bank (e.g. manifest/tools.yaml, docs/ADDING_A_MODULE.md, CHANGELOG.md)."""


def _repair_task(tag, changelog, final) -> str:
    fails = "\n\n".join(f"### {k}: FAILED\n{v['output'][-6000:]}" for k, v in final.items() if not v["ok"])
    return f"""# Code bank release {tag}: a final check failed

The release command ran its final checks on the staging site and these failed:

{fails}

Find the cause and fix the site (staging copy; a person reviews your changes). If a site test assumes something this
release legitimately changes (for example an exact list of modules), update the test so it checks what it means to
check, and say so in your summary; never delete a test or weaken what it protects. Run the failing check again before
you finish.

## CHANGELOG entry
{changelog}"""


def _review(pending, info, prev, changelog, first, final, agent_res, diffstat, diff, rv=None, p=None) -> str:
    tag = pending["tag"]
    label, o, marker = (p.cfg["label"], p.opt(), p.cfg["marker"]) if p else ("code bank", "", "CODEBANK_RELEASE")
    lines = [f"# Review: {label} {tag} on the site", "",
             f"- Released by: **{pending['released_by'] or 'unknown'}** (commit {info['commit'][:10]}); previous live release: {prev or 'none'}",
             f"- Staging copy: `{pending['staging']}` (branch `{pending['branch']}`, commit {pending['staging_commit'][:10]})",
             f"- Status: **{'ready for approval' if pending['ready'] else 'NOT ready: a check failed (see below)'}**",
             f"- Code bank review: **{pending.get('code_review', 'not run')}**", ""]
    if rv is not None:
        lines += [codebank_review.markdown(rv), ""]
    lines += ["## The CHANGELOG entry (as written by the bioinformatician)", "", changelog, "",
              "## Checks before any change", ""]
    lines += [f"- {k}: {'passed' if v['ok'] else 'FAILED'}" for k, v in first.items()]
    lines += ["", "## Release agent", ""]
    if agent_res is None:
        lines.append("Not needed: the site already works with this release (no website code changed).")
    else:
        lines += [f"Finished: {'yes' if agent_res.finished else 'no (' + str(agent_res.stopped_because) + ')'}; "
                  f"{len(agent_res.steps)} actions; log: `agent_log.jsonl`.", "", "**Its summary (check it against the diff):**", "",
                  agent_res.summary or "(none)", ""]
        tests_touched = [f for f in pending["files_changed"] if f.startswith("backend/tests/")]
        if tests_touched:
            lines += [f"**Warning: the agent changed test files ({', '.join(tests_touched)}). Check that it did not weaken a test "
                      "to make it pass.**", ""]
        if agent_res.manual_review:
            lines += ["**Look at by hand:**", ""] + [f"- [ ] {x}" for x in agent_res.manual_review] + [""]
    lines += ["## Checks after the changes (run by the release command, not by the agent)", ""]
    for k, v in final.items():
        lines.append(f"- {k}: {'passed' if v['ok'] else 'FAILED'}")
        if not v["ok"]:
            lines += ["", "```", v["output"][-3000:], "```", ""]
    lines += ["", "## Changes to the site", "", "```", diffstat or f"(only {marker})", "```", ""]
    if diff:
        lines += ["<details><summary>Full diff</summary>", "", "```diff", diff[:60000], "```", "", "</details>", ""]
    lines += ["## Decide", "",
              f"- Approve (as {pending['released_by'] or 'the releasing bioinformatician'}):  `ops/release approve {tag}{o}`",
              f"- Look at the staging site first:  `ops/release preview {tag}{o}`  (port 8001)",
              "- Reject: do nothing (or fix the code bank and release a new version); the live site is unchanged.", ""]
    return "\n".join(lines)


# ---- approve / rollback / status ---------------------------------------------------------------------
def _site_changed(site: Path) -> str:
    """Uncommitted changes to the live site's tracked files. A codebank/ submodule left over from older versions of
    the site is ignored: the site runs the code bank from codebank-live."""
    return git(site, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all")


def approve(p: Paths, tag: str, user: str | None = None, override: str | None = None, out=print) -> dict:
    state = p.load()
    pend = state.get("pending")
    if not pend or pend["tag"] != tag:
        raise ReleaseError(f"No pending release {tag} of the {p.cfg['label']} (pending: {pend['tag'] if pend else 'none'}). "
                           f"Run integrate first{' (with --bank ' + p.bank + ')' if p.bank != 'rnaseq' else ''}.")
    if not pend["ready"]:
        raise ReleaseError(f"{tag} is not ready: a check failed. Read {p.staging(tag) / 'RELEASE_REVIEW.md'}.")
    user = user or getpass.getuser()
    if pend.get("released_by") and user != pend["released_by"] and not override:
        raise ReleaseError(f"{tag} was released by {pend['released_by']}; they approve it (you are {user}). "
                           "An admin can use --override 'reason'.")
    head = git(Path(pend["staging"]), "rev-parse", "HEAD")
    if head != pend["staging_commit"]:
        raise ReleaseError("The staging copy changed after the review was written. Run integrate again.")
    if _site_changed(p.site):
        raise ReleaseError(f"The live site folder {p.site} has uncommitted changes; commit or remove them first.")
    previous = git(p.site, "rev-parse", "HEAD")
    r = subprocess.run(["git", "-C", str(p.site), "merge", "--ff-only", pend["branch"]], capture_output=True, text=True)
    if r.returncode != 0:
        git(p.site, *BOT, "merge", "--no-edit", "-m", f"Approve {p.cfg['label']} {tag}", pend["branch"])
    _point_live(p, tag)
    entry = {"tag": tag, "codebank_commit": pend["codebank_commit"], "copilot_commit": git(p.site, "rev-parse", "HEAD"),
             "previous_copilot_commit": previous, "previous_tag": (state.get("live") or {}).get("tag"),
             "released_by": pend.get("released_by"), "approved_by": user, "approved": _now(),
             "override": override, "agent_used": pend["agent_used"], "files_changed": pend["files_changed"]}
    state["live"] = entry
    state["history"].append({**entry, "event": "approved"})
    state["pending"] = None
    p.save(state)
    git(p.site, "worktree", "remove", "--force", pend["staging"], check=False)
    out(f"{_cap(p.cfg['label'])} {tag} is live (site commit {entry['copilot_commit'][:7]}, {p.live_link} -> {tag}).")
    _restart(out)
    return entry


def _carry_examples(old: Path, new: Path) -> None:
    """Example datasets are made once per server (scripts/make_example_data.R) and are not in git: a new release's
    checkout has none, so they come along from the release the site used before."""
    src, dst = old / "data" / "example", new / "data" / "example"
    if not src.is_dir():
        return
    for d in src.iterdir():
        if d.is_dir() and not (dst / d.name).exists():
            shutil.copytree(d, dst / d.name)


def _point_live(p: Paths, tag: str) -> None:
    target = _checkout_release(p, tag)
    # from the release the site used before, then from the code bank checkout (where make_example_data.R is usually run)
    for src in ([p.live_link.resolve()] if p.live_link.exists() else []) + [p.codebank]:
        _carry_examples(src, target)
    tmp = p.home / f".{p.live_link.name}.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(p.live_link)


def _restart(out) -> None:
    cmd = os.environ.get("COPILOT_RESTART_CMD")
    if cmd:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        out(f"Restart ({cmd}): {'done' if r.returncode == 0 else 'FAILED: ' + r.stderr.strip()}")
    else:
        out("Restart the site so it uses the new version: containers/ada/restart_site.sh "
            "(or set COPILOT_RESTART_CMD to do it automatically).")


def rollback(p: Paths, yes: bool = False, user: str | None = None, out=print) -> dict:
    state = p.load()
    live = state.get("live")
    if not live or not live.get("previous_copilot_commit"):
        raise ReleaseError("Nothing to roll back to.")
    if not yes:
        raise ReleaseError(f"This puts the site back to {live.get('previous_tag') or 'the version before ' + live['tag']}. Add --yes.")
    if _site_changed(p.site):
        raise ReleaseError(f"The live site folder {p.site} has uncommitted changes.")
    if live.get("files_changed"):
        # the release changed the site: put its code back too, unless something else changed the site since
        # (another code bank's release, a site update), which a reset would undo as well
        if git(p.site, "rev-parse", "HEAD") != live["copilot_commit"]:
            raise ReleaseError(f"The site changed after {live['tag']} was approved (another release or a site update), so it cannot "
                               f"simply be reset. Undo the site changes of {live['tag']} by hand (git revert in {p.site}), "
                               f"then point {p.live_link.name} at {live.get('previous_tag') or 'the previous release'}.")
        git(p.site, "reset", "-q", "--hard", live["previous_copilot_commit"])
    if live.get("previous_tag"):
        _point_live(p, live["previous_tag"])
    else:   # the first approved release: the site goes back to the code bank's clone
        p.live_link.unlink(missing_ok=True)
    back = next((h for h in reversed(state["history"]) if h.get("event") == "approved" and h["tag"] == live.get("previous_tag")), None)
    state["history"].append({"event": "rolled back", "from": live["tag"], "to": live.get("previous_tag"), "by": user or getpass.getuser(), "at": _now()})
    state["live"] = back
    p.save(state)
    out(f"Rolled back from {live['tag']} to {live.get('previous_tag') or 'the previous site version'}.")
    _restart(out)
    return state


def status(p: Paths) -> str:
    s = p.load()
    live, pend = s.get("live"), s.get("pending")
    using = p.live_link if p.live_link.exists() else (p.codebank if p.codebank.exists() else None)
    out = [f"Copilot home: {p.home}" if p.bank == "rnaseq" else "",
           f"[{p.bank}] {p.cfg['label']}: {p.codebank}" + ("" if p.codebank.exists() else " (not cloned)"),
           f"Live: {live['tag']} (site {live['copilot_commit'][:7]}, approved by {live['approved_by']} {live['approved']})" if live
           else f"Live: none approved yet; the site uses {using or 'nothing (not installed)'}",
           (f"Pending: {pend['tag']} ({'ready for approval' if pend['ready'] else 'needs attention'}; released by {pend['released_by']}; "
            f"review: {p.staging(pend['tag']) / 'RELEASE_REVIEW.md'})") if pend else "Pending: none"]
    return "\n".join(x for x in out if x)


def main(argv: list[str] | None = None) -> int:
    def common(parser: argparse.ArgumentParser) -> None:
        # accepted before or after the command (ops/release --bank msi status, ops/release approve v0.4.2 --bank msi)
        parser.add_argument("--home", type=Path, default=argparse.SUPPRESS, help="COPILOT_HOME (default: the folder above the site)")
        parser.add_argument("--codebank", type=Path, default=argparse.SUPPRESS,
                            help="the code bank repository (default: $COPILOT_HOME/codebank, msi-codebank or wgbs-codebank)")
        parser.add_argument("--bank", choices=list(BANKS), default=argparse.SUPPRESS,
                            help="which code bank: rnaseq (default, or $RELEASE_BANK), msi, wgbs")

    ap = argparse.ArgumentParser(prog="ops/release", description="Bring code bank releases into the site.")
    common(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("integrate", help="check the site against a code bank release; fix it in a staging copy if needed")
    common(a)
    a.add_argument("tag")
    a.add_argument("--agent", choices=["auto", "always", "never"], default="auto")
    a.add_argument("--max-steps", type=int, default=40)
    b = sub.add_parser("approve", help="make a reviewed release live")
    common(b)
    b.add_argument("tag")
    b.add_argument("--override", help="approve although you did not make the release (reason is recorded)")
    c = sub.add_parser("rollback", help="put the site back to the previous release")
    common(c)
    c.add_argument("--yes", action="store_true")
    st = sub.add_parser("status")
    common(st)
    st.add_argument("--all", action="store_true", help="every code bank")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "status" and (getattr(args, "all", False) or not getattr(args, "bank", None)) and not os.environ.get("RELEASE_BANK"):
            print("\n\n".join(status(Paths(getattr(args, "home", None), None, bank=b)) for b in BANKS))
            return 0
        p = Paths(getattr(args, "home", None), getattr(args, "codebank", None), bank=getattr(args, "bank", None))
        if args.cmd == "integrate":
            return 0 if integrate(p, args.tag, args.agent, max_steps=args.max_steps)["ready"] else 2
        if args.cmd == "approve":
            approve(p, args.tag, override=args.override)
        elif args.cmd == "rollback":
            rollback(p, yes=args.yes)
        else:
            print(status(p))
        return 0
    except ReleaseError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
