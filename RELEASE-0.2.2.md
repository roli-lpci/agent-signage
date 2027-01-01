# agent-signage 0.2.2

**If you added the Claude Code hook with `agent-signage install`, run `agent-signage install` once
more after upgrading.** Upgrading alone does not change your settings file. The Claude Code plugin is
not affected.

- `install` wrote `python3 -m agent_signage`. When the package was in a virtual environment and
  `python3` was another Python, the hook failed and no sign reached the agent. It now writes the
  path of the Python that runs it and repairs an entry an earlier version wrote.
- `doctor` runs the configured hook command. When it fails, `doctor` shows the error, says what to
  do and exits 1.
- New since 0.2.1: a GitHub Copilot CLI hook, an opt-in stale check for Codex before
  `apply_patch`, and a GitHub Action for the attribution check.
- An acknowledgement made with 0.2.1 or earlier is not recognised any more, so a sign you silenced
  can speak once more. Acknowledge it again.

Python 3.9+; no runtime dependencies. The passive hook remains fail-open and non-blocking.
The full list is in the [changelog](https://github.com/roli-lpci/agent-signage/blob/main/CHANGELOG.md).
