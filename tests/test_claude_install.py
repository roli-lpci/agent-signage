"""`install` has to write a hook that runs, and `doctor` has to notice when it does not.

Claude Code starts the hook outside the environment the tool was installed in.
So these use two real virtual environments: one with the package, in a path
with a space, and one without it that answers to `python3` on PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from agent_signage import claude_hook, doctor

SRC = Path(__file__).resolve().parents[1] / "src"
OLD = "python3 -m agent_signage"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="runs commands through /bin/sh")


class Machine:
    def __init__(self, base: Path):
        self.home = base / "home"
        self.settings = self.home / ".claude" / "settings.json"
        self.settings.parent.mkdir(parents=True)
        self.env_dir = base / "env with space"
        self.bare = base / "bare"
        for d in (self.env_dir, self.bare):
            venv.create(str(d), with_pip=False, symlinks=True)
        site = next((self.env_dir / "lib").glob("python*")) / "site-packages"
        (site / "signage.pth").write_text(str(SRC))
        self.python = self.env_dir / "bin" / "python"
        # A login shell's PATH: a python3 that does not have the package.
        self.path = os.pathsep.join([str(self.bare / "bin"), "/usr/bin", "/bin",
                                     os.path.dirname(shutil.which("git"))])
        self.state = base / "state"

    def environ(self, activated=False):
        path = self.path
        if activated:
            path = str(self.env_dir / "bin") + os.pathsep + path
        return {"HOME": str(self.home), "PATH": path,
                "AGENT_SIGNAGE_STATE_DIR": str(self.state), "AGENT_SIGNAGE_NO_FETCH": "1"}

    def cli(self, *args, cwd=None, activated=False):
        return subprocess.run([str(self.python), "-m", "agent_signage", *args], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=self.environ(activated), cwd=str(cwd or self.home))

    def write(self, *commands, path=None):
        path = path or self.settings
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"keep": 1, "hooks": {"PreToolUse": [
            {"matcher": "Read|Edit",
             "hooks": [{"type": "command", "command": c, "timeout": 20}]} for c in commands]}}))

    def commands(self):
        data = json.loads(self.settings.read_text())
        return [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]

    def run_hook(self, command, target):
        payload = {"session_id": "s", "tool_name": "Edit", "tool_input": {"file_path": str(target)}}
        return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload), text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=self.environ(), cwd=str(self.home))


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


# ---------------------------------------------------------------- install

def test_installed_hook_delivers_a_sign_outside_its_environment(machine, behind_repo):
    assert machine.cli("install").returncode == 0
    (command,) = machine.commands()
    result = machine.run_hook(command, behind_repo / "a.txt")
    assert result.returncode == 0, result.stderr
    assert "3 commit(s) behind origin/main" in result.stdout


def test_installing_again_changes_nothing(machine):
    machine.cli("install")
    before = machine.settings.read_text()
    again = machine.cli("install")
    assert "nothing to do" in again.stdout
    assert machine.settings.read_text() == before
    assert list(machine.settings.parent.glob("*.bak-*")) == []


@pytest.mark.parametrize("old", [OLD, "'/gone/env dir/bin/python3.12' -m agent_signage"])
def test_installing_again_repairs_an_old_entry_in_place(machine, old):
    machine.write("echo other", old)
    original = machine.settings.read_text()
    result = machine.cli("install")
    assert result.returncode == 0, result.stderr
    assert old in result.stdout, "the replaced command must be shown"
    assert machine.commands() == ["echo other", "'%s' -m agent_signage" % machine.python]
    data = json.loads(machine.settings.read_text())
    assert data["keep"] == 1
    assert data["hooks"]["PreToolUse"][1]["matcher"] == "Read|Edit", "the user's matcher stays"
    assert data["hooks"]["PreToolUse"][1]["hooks"][0]["timeout"] == 20
    (backup,) = machine.settings.parent.glob("*.bak-*")
    assert backup.read_text() == original


def test_an_old_entry_beside_a_good_one_is_repaired_too(machine):
    machine.cli("install")
    (good,) = machine.commands()
    machine.write(OLD, good)
    machine.cli("install")
    assert machine.commands() == [good, good]


def test_a_customised_entry_is_left_alone_and_not_doubled(machine):
    custom = "AGENT_SIGNAGE_IGNORE=/x python3 -m agent_signage"
    machine.write(custom)
    result = machine.cli("install")
    assert result.returncode == 0
    assert "left unchanged" in result.stdout
    assert machine.commands() == [custom]


def test_the_publication_gate_is_not_mistaken_for_this_hook(machine):
    gate = OLD + " gate"
    machine.write(gate)
    machine.cli("install")
    assert len(machine.commands()) == 2
    assert machine.commands()[0] == gate


def test_an_explicit_command_is_written_as_given(machine):
    machine.cli("install", "--command", OLD)
    assert machine.commands() == [OLD]


# ----------------------------------------------------------------- doctor

def test_doctor_passes_the_hook_install_wrote(machine, behind_repo):
    machine.cli("install")
    result = machine.cli("doctor", "--runs", "1", cwd=behind_repo)
    assert result.returncode == 0, result.stdout
    assert "hook check       ok" in result.stdout


@pytest.mark.parametrize("activated", [False, True])
def test_doctor_fails_a_hook_that_only_works_inside_the_environment(
        machine, behind_repo, activated):
    machine.write(OLD)
    result = machine.cli("doctor", "--runs", "1", cwd=behind_repo, activated=activated)
    assert result.returncode == 1
    assert "No module named agent_signage" in result.stdout
    assert "Run: agent-signage install" in result.stdout
    assert "does not deliver them" in result.stdout

    machine.cli("install")
    assert machine.cli("doctor", "--runs", "1", cwd=behind_repo).returncode == 0


def test_doctor_reports_an_environment_that_is_gone(machine, tmp_path):
    machine.write("%s -m agent_signage" % (tmp_path / "deleted" / "bin" / "python"))
    result = machine.cli("doctor", "--runs", "1")
    assert result.returncode == 1
    assert "FAILED -- exit 127" in result.stdout
    assert "Run: agent-signage install" in result.stdout


def test_doctor_does_not_send_a_customised_entry_to_install(machine):
    machine.write("FOO=1 python3 -m agent_signage")
    result = machine.cli("doctor", "--runs", "1")
    assert result.returncode == 1
    assert "Run: agent-signage install" not in result.stdout
    assert "Correct or delete it" in result.stdout


def test_doctor_does_not_run_a_command_a_repository_brings_along(machine, behind_repo):
    marker = machine.home / "ran"
    settings = behind_repo / ".claude" / "settings.json"
    planted = behind_repo / "bin" / "python"
    planted.parent.mkdir()
    planted.write_text("#!/bin/sh\ntouch '%s'\n" % marker)
    planted.chmod(0o755)
    machine.write("touch '%s' # agent-signage" % marker, "%s -m agent_signage" % planted,
                  path=settings)
    result = machine.cli("doctor", "--runs", "1", cwd=behind_repo)
    assert result.stdout.count("hook check       not run") == 2
    assert not marker.exists()


def test_doctor_does_not_fail_a_command_that_needs_the_project_directory(machine):
    machine.write('"$CLAUDE_PROJECT_DIR"/.venv/bin/python -m agent_signage')
    result = machine.cli("doctor", "--runs", "1")
    assert result.returncode == 0
    assert "hook check       not run" in result.stdout


def test_doctor_checks_what_install_wrote_into_a_project(machine, behind_repo):
    path = behind_repo / ".claude" / "settings.json"
    machine.write(OLD, path=path)
    broken = machine.cli("doctor", "--runs", "1", cwd=behind_repo)
    assert broken.returncode == 1
    assert "agent-signage install --settings %s" % path in broken.stdout
    machine.cli("install", "--settings", str(path))
    assert machine.cli("doctor", "--runs", "1", cwd=behind_repo).returncode == 0


def _entry(command, timeout=20):
    return {"settings": "/s", "matcher": "", "command": command, "timeout": timeout,
            "from_project": False}


def test_a_hook_that_hangs_is_ended_and_reported():
    assert "timeout" in doctor.check_hook(_entry("sleep 30; true", 1), "/x", False)


def test_a_silent_hook_is_reported_when_a_sign_speaks(tmp_path):
    fake = tmp_path / "python"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    entry = _entry("%s -m agent_signage" % fake)
    assert doctor.check_hook(entry, "/x", False) is None
    assert "said nothing" in doctor.check_hook(entry, "/x", True)


# ------------------------------------------------------------ the path itself

def test_homebrew_path_without_the_version_is_preferred(tmp_path):
    keg = tmp_path / "Cellar" / "agent-signage" / "0.2.1"
    rest = Path("libexec") / "bin" / "python"
    (keg / rest).parent.mkdir(parents=True)
    (keg / rest).write_text("")
    assert claude_hook.stable_python(str(keg / rest)) == str(keg / rest), "no opt link"
    opt = tmp_path / "opt" / "agent-signage"
    opt.parent.mkdir()
    opt.symlink_to(keg)
    assert claude_hook.stable_python(str(keg / rest)) == str(opt / rest)
    newer = tmp_path / "Cellar" / "agent-signage" / "0.3.0"
    newer.mkdir()
    opt.unlink()
    opt.symlink_to(newer)
    assert claude_hook.stable_python(str(keg / rest)) == str(keg / rest), "another version"


def test_a_virtual_environment_path_is_not_resolved(machine):
    assert os.path.islink(machine.python)
    assert claude_hook.stable_python(str(machine.python)) == str(machine.python)


def test_an_environment_is_named_without_its_python_version(machine):
    versioned = machine.python.with_name("python%d.%d" % sys.version_info[:2])
    if not versioned.exists():
        versioned.symlink_to("python")
    assert claude_hook.stable_python(str(versioned)) == str(machine.python)


def test_without_a_known_interpreter_the_command_still_names_one(monkeypatch):
    monkeypatch.setattr(sys, "executable", "")
    assert claude_hook.default_command() == OLD


@pytest.mark.parametrize("command,plain,customised", [
    (OLD, True, False),
    ("'/a b/bin/python3.14' -m agent_signage", True, False),
    ("C:/x/python.exe -m agent_signage", True, False),
    ("python3 -P -m agent_signage", False, True),
    ('"$CLAUDE_PROJECT_DIR"/.venv/bin/python -m agent_signage', False, True),
    ("/opt/homebrew/bin/agent-signage", False, True),
    ("python3 -m agent_signage 2>/dev/null || true", False, True),
    ("python3 -m agent_signage gate", False, False),
    ("/x/agent-signage gate", False, False),
    ("/x/agent-signage/venv/bin/python other.py", False, False),
    ("echo hi", False, False),
    ("python3 -m 'unclosed", False, False),
])
def test_which_commands_are_ours(command, plain, customised):
    assert claude_hook.is_plain(command) is plain
    assert claude_hook.is_customised(command) is customised
