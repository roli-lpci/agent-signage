"""`agent-signage doctor` -- why is it quiet here?

A tool whose whole design is to say nothing most of the time has one structural
adoption problem: silence is indistinguishable from a broken install. That is
not a hypothesis about this project. It is the standard reported experience of
Claude Code hooks generally, where the usual debugging advice is to append a
line to a log file and tail it in another terminal, and where a hook that is
silently not firing at all -- wrong matcher, wrong path, not executable -- looks
exactly like a hook that has nothing to report.

`doctor` answers the question directly, for one repository, from measurements:

  * is the hook wired into a settings file at all, and with what matcher
  * does the command written there actually run, outside this environment
  * what git actually says about this repository right now
  * for every registered sign: does it speak here, and if not, which measured
    fact makes it quiet
  * what an invocation costs on this machine, in this repository

It has no side effects. It writes no session stamps, and it sets
AGENT_SIGNAGE_NO_FETCH for the duration so that inspecting the tool cannot
start a fetch in the repository being inspected.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__, claude_hook, gitfacts, more_signs, signs, state

# Settings files Claude Code reads, in the order it merges them.
SETTINGS_PATHS = (
    "~/.claude/settings.json",
    "~/.claude/settings.local.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
)

# Runs used for the latency figure. Enough for a p95 to mean something, few
# enough that `doctor` stays interactive.
TIMING_RUNS = 20

# Cap on the tracked-file listing scanned to pick a representative sample file.
SAMPLE_SCAN_LIMIT = 2000


# ------------------------------------------------------------------ facts

def _installs() -> List[Dict[str, Any]]:
    """Every settings file with a PreToolUse hook that names this package."""
    found = []
    for raw in SETTINGS_PATHS:
        path = os.path.abspath(os.path.expanduser(raw))
        if any(i["settings"] == path for i in found):
            continue  # run from the home directory, both spellings are one file
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        hooks = data.get("hooks")
        if not isinstance(hooks, dict):
            continue
        pre_tool_use = hooks.get("PreToolUse")
        if not isinstance(pre_tool_use, list):
            continue
        for group in pre_tool_use:
            if not isinstance(group, dict):
                continue
            entries = group.get("hooks")
            if not isinstance(entries, list):
                continue
            for h in entries:
                if not isinstance(h, dict):
                    continue
                cmd = h.get("command", "")
                if not isinstance(cmd, str):
                    continue
                if "agent_signage" in cmd or "agent-signage" in cmd:
                    found.append({
                        "settings": path,
                        "matcher": group.get("matcher", ""),
                        "command": cmd,
                        "timeout": h.get("timeout"),
                        "from_project": not os.path.isabs(os.path.expanduser(raw)),
                    })
    return found


def _may_run(install: Dict[str, Any]) -> bool:
    """Whether `doctor` may execute this entry.

    The user's own settings: yes. A project's settings file came with the
    repository and can hold any command, and inspecting a repository must not
    run what it brings along. From there only the two commands `install` itself
    has written are run. A command that needs the project directory Claude Code
    supplies is not judged without it.
    """
    command = install["command"]
    if "CLAUDE_PROJECT_DIR" in command:
        return False
    if os.name == "nt" and not claude_hook.is_plain(command):
        return False  # needs the shell Claude Code picks, which is not known here
    return (not install["from_project"] or command == claude_hook.default_command()
            or command == "python3 -m agent_signage")


def check_hook(install: Dict[str, Any], target: str, expect_sign: bool) -> Optional[str]:
    """Run a configured hook command as written. Returns what is wrong, or None.

    The harness starts the hook from its own environment, so what this process
    has and the harness may not is taken away first: an activated virtual
    environment on PATH is exactly what makes `python3 -m agent_signage` look
    healthy here and fail there. It runs in an empty directory, so the result
    does not depend on where `doctor` was started, and with its own state
    directory, so it leaves no stamps.
    """
    command = install["command"]
    env = dict(os.environ)
    env["AGENT_SIGNAGE_NO_FETCH"] = "1"
    if sys.prefix != sys.base_prefix:
        env.pop("VIRTUAL_ENV", None)
        own = os.path.realpath(os.path.join(sys.prefix, "Scripts" if os.name == "nt" else "bin"))
        env["PATH"] = os.pathsep.join(
            p for p in env.get("PATH", "").split(os.pathsep) if os.path.realpath(p) != own)
    payload = json.dumps({
        "session_id": "doctor-hook-%d" % os.getpid(),
        "tool_name": "Edit",
        "tool_input": {"file_path": target},
    }).encode()
    timeout = install["timeout"]
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        timeout = 60

    scratch = tempfile.mkdtemp(prefix="agent-signage-doctor-")
    env["AGENT_SIGNAGE_STATE_DIR"] = os.path.join(scratch, "state")
    argv = shlex.split(command) if os.name == "nt" else ["/bin/sh", "-c", command]
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd=scratch, start_new_session=True,
        )
        try:
            out, err = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            # The whole group: a child of the shell would keep the pipes open.
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            return "no answer within its %g second timeout" % timeout
    except OSError as exc:
        return str(exc)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        return "exit %d%s" % (proc.returncode, ": " + lines[-1][:300] if lines else "")
    if expect_sign and claude_hook.is_plain(command) and b"additionalContext" not in out:
        return "it ran but said nothing, although a sign speaks here"
    return None


def _advice(install: Dict[str, Any]) -> str:
    """The next step for an entry that does not work. It has to be one that helps."""
    command, path = install["command"], install["settings"]
    if command == claude_hook.default_command():
        return "It already uses this Python. Run the command above by hand to see why."
    if not claude_hook.is_plain(command):
        return "install does not change a customised entry. Correct or delete it in that file."
    default = os.path.abspath(os.path.expanduser(SETTINGS_PATHS[0]))
    where = "" if path == default else " --settings %s" % shlex.quote(path)
    return "Run: agent-signage install%s" % where


def _sample_file(root: str, given: str) -> Optional[str]:
    """A file in this repo worth evaluating the file-shaped signs against.

    Prefers what the caller named, then a file with uncommitted changes -- the
    thing an agent is most likely to be about to touch -- and falls back to the
    most recently modified tracked file.
    """
    if os.path.isfile(given):
        return os.path.abspath(given)

    changed = gitfacts._git(root, "diff", "--name-only", "HEAD")
    for rel in (changed or "").splitlines():
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return p

    listing = gitfacts._git(root, "ls-files")
    newest: Tuple[float, Optional[str]] = (-1.0, None)
    for rel in (listing or "").splitlines()[:SAMPLE_SCAN_LIMIT]:
        p = os.path.join(root, rel)
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if m > newest[0]:
            newest = (m, p)
    return newest[1]


def collect(target: str, ttl: float = signs.DEFAULT_FETCH_TTL_S) -> Dict[str, Any]:
    """Every fact `doctor` reports. Measurements only; no side effects."""
    gitfacts.clear_caches()
    more_signs.clear_caches()

    f: Dict[str, Any] = {"target": os.path.abspath(target), "installs": _installs()}
    root = gitfacts.repo_root(f["target"])
    f["root"] = root
    if root is None:
        return f

    f["ignored"] = os.path.abspath(root) in signs._ignored_repos()
    f["vendored"] = bool(signs.VENDORED_RE.search(f["target"]))
    gitdir = gitfacts.git_dir(root)
    f["git_dir"] = gitdir
    f["branch"] = gitfacts.current_branch(root)
    f["upstream"] = gitfacts.upstream_ref(root)
    f["in_progress"] = gitfacts.in_progress(gitdir).name if gitdir else None
    f["fetch_age_s"] = gitfacts.fetch_age_seconds(gitdir) if gitdir else None
    f["fetch_is_stale"] = f["fetch_age_s"] is None or f["fetch_age_s"] > ttl
    f["behind"] = f["ahead"] = None
    f["stale_checkout_acked"] = False
    if f["upstream"]:
        f["behind"] = gitfacts.commits_behind(root, f["upstream"])
        f["ahead"] = gitfacts.commits_ahead(root, f["upstream"])
        if f["behind"]:
            # Re-derive the sign's own state token so an acknowledgement can be
            # named as the reason. Without this, `doctor` would fall through to
            # "already reported this session" -- which is never true here, since
            # it evaluates under a session id nothing else uses.
            sha = gitfacts.upstream_sha(root, f["upstream"]) or "unknown"
            token = "%s@%s:%d" % (f["upstream"], sha[:12], f["behind"])
            f["stale_checkout_acked"] = state.is_acknowledged(root, "stale_checkout", token)
            f["stale_checkout_token"] = token

    listing = gitfacts._git(root, "worktree", "list", "--porcelain") or ""
    wts = [ln[len("worktree "):].strip() for ln in listing.splitlines()
           if ln.startswith("worktree ")]
    f["worktrees"] = [w for w in wts if os.path.realpath(w) != os.path.realpath(root)]

    sample = _sample_file(root, f["target"])
    f["sample"] = sample
    f["sample_is_symlink"] = bool(sample and os.path.abspath(sample) != os.path.realpath(sample))
    return f


def evaluate_here(facts: Dict[str, Any]) -> Dict[str, str]:
    """What each sign says about the sample file, via the real sign functions.

    Uses a session id nothing else will ever use, so once-per-session dedupe
    cannot make `doctor` under-report, and a write-shaped tool name, so the
    signs that only fire on writes are exercised rather than shown as inert for
    a reason that has nothing to do with this repository.

    Falls back to the repository root when there is no sample file (a repo
    with nothing tracked, e.g. only empty commits): repo-level signs like
    `stale_checkout` only need a path to resolve the repo root from, not an
    actual file, and must still be exercised for real rather than reported via
    `quiet_reason`'s "this is unexpected" fallback.
    """
    target = facts.get("sample") or facts.get("root")
    if not target:
        return {}
    ctx = signs.Context(
        session_id="doctor-%d-%d" % (os.getpid(), int(time.time() * 1000)),
        tool_name="Edit",
        target_path=target,
        allow_background_fetch=False,
    )
    gitfacts.clear_caches()
    more_signs.clear_caches()
    return {s.id: s.text for s in signs.evaluate(ctx)}


def quiet_reason(sign_id: str, f: Dict[str, Any]) -> str:
    """The measured fact that makes `sign_id` quiet in this repository.

    Every registered sign must have an entry; `test_every_sign_has_a_doctor_
    reason` fails if one is added without one, so this cannot silently rot into
    a shorter list than the registry.
    """
    name = os.path.basename(f.get("sample") or "the sampled file")
    if f.get("ignored"):
        return "this repo is listed in AGENT_SIGNAGE_IGNORE"
    if f.get("vendored"):
        return "the target path is vendored or build output"

    if sign_id == "stale_checkout":
        if not f.get("branch"):
            return "HEAD is detached, so being behind a branch is the point"
        if f.get("in_progress"):
            return "a %s is in progress; this tree is behind on purpose" % f["in_progress"]
        if not f.get("upstream"):
            return "no upstream is configured for %s -- nothing to compare against" % f["branch"]
        if not f.get("behind"):
            return "level with %s as of %s" % (
                f["upstream"],
                "the clone" if f["fetch_age_s"] is None
                else "a fetch %s ago" % signs.human_age(f["fetch_age_s"]),
            )
        if f.get("stale_checkout_acked"):
            return "%d behind, but acknowledged -- undo with: agent-signage clear" % f["behind"]
        return "measurably behind but not speaking; this is unexpected, please report it"
    if sign_id == "symlink_escape":
        if not f.get("sample_is_symlink"):
            return "%s is not reached through a symlink" % name
        return "the symlink resolves back inside this repo"
    if sign_id == "conflict_markers":
        return "no conflict markers in the first %dKB of %s" % (
            more_signs.SAMPLE_BYTES // 1024, name)
    if sign_id == "concurrent_worktree_edit":
        if not f.get("worktrees"):
            return "this repo has no other worktree"
        return "%d other worktree(s), none holding uncommitted changes to %s" % (
            len(f["worktrees"]), name)
    if sign_id == "binary_edit":
        return "%s has no NUL bytes" % name
    if sign_id == "generated_file":
        return "%s declares no generator in its first 5 lines" % name
    return "no measured condition to report"


def time_invocation(target: str, runs: int = TIMING_RUNS) -> Optional[Dict[str, float]]:
    """End-to-end subprocess cost, which is what a harness actually pays.

    Timed the way it is really invoked -- a fresh interpreter per call, reading
    a payload on stdin -- rather than by calling `run()` in a warm process,
    which would omit interpreter startup and understate it by roughly 16ms.

    Two details keep the number honest. Each run gets its own session id, so no
    run is measuring the cheap already-signed path that the previous one set up;
    without that, only the first of N runs times the case anyone cares about.
    And the children are pointed at a throwaway state directory, so inspecting
    the tool cannot leave stamps that suppress a later real session.
    """
    env = dict(os.environ)
    env["AGENT_SIGNAGE_NO_FETCH"] = "1"
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    current_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        [package_parent] + ([current_pythonpath] if current_pythonpath else [])
    )
    scratch = tempfile.mkdtemp(prefix="agent-signage-doctor-")
    env["AGENT_SIGNAGE_STATE_DIR"] = scratch
    samples: List[float] = []
    try:
        for i in range(runs):
            payload = json.dumps({
                "session_id": "doctor-timing-%d-%d" % (os.getpid(), i),
                "tool_name": "Edit",
                "tool_input": {"file_path": target},
            })
            t0 = time.time()
            try:
                subprocess.run(
                    [sys.executable, "-m", "agent_signage"],
                    input=payload.encode(), stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, env=env, timeout=30,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            samples.append((time.time() - t0) * 1000.0)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    samples.sort()

    def pct(p: float) -> float:
        return round(samples[min(len(samples) - 1, int(p * len(samples)))], 1)

    return {"runs": float(runs), "p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99),
            "max": round(samples[-1], 1)}


# ----------------------------------------------------------------- reporting

def _line(label: str, value: str) -> str:
    return "  %-16s %s" % (label, value)


def report(target: str, runs: int = TIMING_RUNS) -> Tuple[List[str], bool]:
    """Render the report. Returns (lines, wired_and_running)."""
    out: List[str] = ["agent-signage %s" % __version__, ""]
    f = collect(target)
    speaking = evaluate_here(f)
    broken = False

    out.append("install")
    if f["installs"]:
        for i in f["installs"]:
            out.append(_line("settings", i["settings"]))
            out.append(_line("matcher", i["matcher"] or "(none -- matches every tool)"))
            out.append(_line("command", i["command"]))
            if not _may_run(i):
                out.append(_line("hook check", "not run -- doctor does not start this command; try it by hand"))
                continue
            problem = check_hook(i, f.get("sample") or f["root"] or f["target"], bool(speaking))
            if problem is None:
                out.append(_line("hook check", "ok -- the command runs"))
            else:
                broken = True
                out.append(_line("hook check", "FAILED -- %s" % problem))
                out.append(_line("", "-> this entry delivers no signs. %s" % _advice(i)))
    else:
        out.append(_line("settings", "no PreToolUse hook naming agent-signage was found in:"))
        for p in SETTINGS_PATHS:
            out.append(_line("", os.path.expanduser(p)))
        out.append(_line("", "-> silence here means it is not wired. Run: agent-signage install"))
    out.append("")

    if f["root"] is None:
        out.append("repository")
        out.append(_line("", "%s is not inside a git repository." % f["target"]))
        out.append(_line("", "Every sign is git-derived, so all of them are quiet here"))
        out.append(_line("", "by design. This is not a fault."))
        return out, bool(f["installs"]) and not broken

    out.append("repository")
    out.append(_line("root", f["root"]))
    out.append(_line("branch", f["branch"] or "(detached HEAD)"))
    out.append(_line("upstream", f["upstream"] or "(none configured)"))
    if f["upstream"]:
        when = ("never -- remote-tracking refs are as `git clone` left them"
                if f["fetch_age_s"] is None
                else "%s ago" % signs.human_age(f["fetch_age_s"]))
        if f["fetch_is_stale"]:
            when += "  (past the %s refresh threshold, so the count below is dated)" % \
                signs.human_age(signs.DEFAULT_FETCH_TTL_S)
        out.append(_line("last fetch", when))
        out.append(_line("behind / ahead", "%s / %s  (as measured at that point)"
                         % (f["behind"], f["ahead"])))
        if f.get("stale_checkout_token"):
            out.append(_line("ack token", f["stale_checkout_token"]))
    out.append(_line("worktrees", "%d other" % len(f["worktrees"]) if f["worktrees"] else "none"))
    if f["in_progress"]:
        out.append(_line("in progress", f["in_progress"]))
    if f["ignored"]:
        out.append(_line("ignored", "yes -- AGENT_SIGNAGE_IGNORE lists this repo"))
    out.append(_line("sampled file", f["sample"] or "(no tracked file found)"))
    out.append("")

    out.append("signs")
    if broken:
        out.append("  Measured by doctor itself. The failing hook above does not deliver them.")
    for sid in signs.registered():
        if sid in speaking:
            out.append("  %-24s SPEAKS" % sid)
            out.append("      %s" % speaking[sid])
        else:
            out.append("  %-24s quiet    %s" % (sid, quiet_reason(sid, f)))
    out.append("")
    out.append("  A quiet sign is a working sign with nothing to report. Silence never")
    out.append("  means verified-current; it means no drift is known.")
    out.append("")

    t = time_invocation(f["sample"] or f["root"], runs=runs)
    out.append("cost")
    if t:
        out.append(_line("per tool call", "p50 %.0fms  p95 %.0fms  p99 %.0fms  max %.0fms"
                         % (t["p50"], t["p95"], t["p99"], t["max"])))
        out.append(_line("", "%d end-to-end subprocess runs against the sampled file"
                         % int(t["runs"])))
    else:
        out.append(_line("per tool call", "could not measure (subprocess failed)"))
    out.append("")

    d = state.state_dir()
    try:
        stamps = len([n for n in os.listdir(d) if n.split("-")[0] in ("sess", "ack", "fetch")])
    except OSError:
        stamps = 0
    out.append("state")
    out.append(_line("directory", d))
    out.append(_line("stamps", "%d  (clear with: agent-signage clear)" % stamps))
    return out, bool(f["installs"]) and not broken
