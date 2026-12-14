"""The Copilot adapter accepts only the native file-hook contract."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from agent_signage import copilot_hook

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.usefixtures("isolated_state")


@pytest.mark.parametrize(
    "tool_name,internal_name",
    [("view", "Read"), ("edit", "Edit"), ("create", "Write")],
)
def test_translates_camel_case_args_and_relative_path(tmp_path, tool_name, internal_name):
    payload = {
        "sessionId": "copilot-1",
        "timestamp": 1,
        "cwd": str(tmp_path),
        "toolName": tool_name,
        "toolArgs": json.dumps({"path": "src/example.py"}),
        "toolResult": {"resultType": "success", "textResultForLlm": "ok"},
    }

    translated = json.loads(copilot_hook.build_payload(json.dumps(payload)))

    assert translated == {
        "session_id": "copilot-1",
        "tool_name": internal_name,
        "tool_input": {"file_path": os.path.join(str(tmp_path), "src/example.py")},
    }


@pytest.mark.parametrize(
    "payload",
    [
        "not-json",
        "[]",
        json.dumps({"toolName": "bash", "cwd": "/tmp", "toolArgs": {"path": "/tmp/x"}}),
        json.dumps({"toolName": "edit", "cwd": "/tmp", "toolArgs": {"command": "rm -rf /"}}),
        json.dumps({"toolName": "view", "cwd": "/tmp", "toolArgs": {"path": " "}}),
        json.dumps({"toolName": "view", "cwd": "/tmp", "toolArgs": {"path": "x"},
                    "toolResult": {"resultType": "failure"}}),
    ],
)
def test_unsupported_or_malformed_event_stays_silent(payload):
    assert copilot_hook.run(payload) is None


def test_reports_stale_checkout_as_additional_context_only(behind_repo, monkeypatch):
    monkeypatch.setenv("AGENT_SIGNAGE_NO_FETCH", "1")
    payload = {
        "sessionId": "copilot-stale",
        "timestamp": 1,
        "cwd": str(behind_repo),
        "toolName": "edit",
        "toolArgs": json.dumps({"path": "a.txt"}),
        "toolResult": {"resultType": "success", "textResultForLlm": "ok"},
    }

    result = copilot_hook.run(json.dumps(payload))

    assert result is not None
    assert "3 commit(s) behind origin/main" in result["additionalContext"]
    assert set(result) == {"additionalContext"}


def test_clean_checkout_emits_nothing(behind_repo):
    subprocess.run(
        ["git", "-C", str(behind_repo), "merge", "-q", "origin/main"], check=True
    )
    payload = {
        "sessionId": "copilot-clean",
        "timestamp": 1,
        "cwd": str(behind_repo),
        "toolName": "view",
        "toolArgs": {"path": "a.txt"},
        "toolResult": {"resultType": "success", "textResultForLlm": "ok"},
    }

    assert copilot_hook.run(json.dumps(payload)) is None


def test_plugin_uses_native_copilot_posttooluse_schema():
    manifest = json.loads((ROOT / "integrations/copilot-cli/plugin.json").read_text())
    hooks = json.loads(
        (ROOT / "integrations/copilot-cli/com.github.copilot/hooks/hooks.json").read_text()
    )

    assert manifest["name"] == "agent-signage"
    assert manifest["author"]["name"] == "Hermes Labs"
    assert hooks["version"] == 1
    [hook] = hooks["hooks"]["postToolUse"]
    assert hook["matcher"] == "^(view|edit|create)$"
    assert hook["exec"] == "agent-signage-copilot-hook"
    assert hook["timeoutSec"] == 5


def test_marketplace_selects_the_native_copilot_hook():
    catalog = json.loads((ROOT / ".github/plugin/marketplace.json").read_text())
    assert catalog["name"] == "hermes-labs"
    [entry] = catalog["plugins"]
    assert entry["name"] == "agent-signage"
    plugin = (ROOT / entry["source"]).resolve()
    assert plugin == (ROOT / "integrations/copilot-cli").resolve()
    hooks = json.loads((plugin / "com.github.copilot/hooks/hooks.json").read_text())
    assert "postToolUse" in hooks["hooks"]

    readme = (plugin / "README.md").read_text()
    assert "copilot plugin marketplace add roli-lpci/agent-signage" in readme
    assert "copilot plugin marketplace update hermes-labs" in readme
    assert "copilot plugin install agent-signage@hermes-labs" in readme


def test_gap_across_fetches_and_sessions(repo, tmp_path, monkeypatch):
    """Exercise the Copilot adapter against two local Git repositories."""
    clone = tmp_path / "reader"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True)

    def edit(session):
        with (clone / "seed.txt").open("a") as stream:
            stream.write("edit\n")
        return copilot_hook.run(json.dumps({
            "sessionId": session, "cwd": str(clone), "toolName": "edit",
            "toolArgs": {"path": "seed.txt"}, "toolResult": {"resultType": "success"},
        }))

    def advance():
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "advance"], cwd=repo, check=True)

    def fetch():
        subprocess.run(["git", "fetch", "-q", "origin"], cwd=clone, check=True)

    monkeypatch.setenv("AGENT_SIGNAGE_NO_FETCH", "0")
    assert edit("one") is None
    assert os.environ["AGENT_SIGNAGE_NO_FETCH"] == "1"
    advance()
    assert edit("one") is None  # Local origin/main still matches HEAD.
    fetch()
    assert "1 commit(s) behind origin/main" in edit("one")["additionalContext"]
    assert edit("one") is None
    assert "1 commit(s) behind origin/main" in edit("two")["additionalContext"]
    advance()
    assert "1 commit(s) behind origin/main" in edit("three")["additionalContext"]
    fetch()
    assert "2 commit(s) behind origin/main" in edit("three")["additionalContext"]
    assert edit("three") is None
    subprocess.run(["git", "merge", "--ff-only", "origin/main"], cwd=clone, check=True)
    assert edit("three") is None
