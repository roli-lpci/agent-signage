# agent-signage for GitHub Copilot CLI

This native Copilot CLI plugin runs agent-signage after successful calls to the
built-in `view`, `edit`, and `create` file tools. It reads only the target path
and reports a measured sign as `additionalContext`; clean operations stay
silent. Because Copilot CLI's command `preToolUse` contract does not document
context injection, this supported `postToolUse` hook delivers signs after the
file operation. It never blocks a tool call, parses shell commands, or executes
a command from hook input. The hook disables background fetches and reads only
Git state already on disk.

Install the agent-signage Python package first, then register the Hermes Labs
marketplace and install the plugin:

```bash
python3 -m pip install --force-reinstall git+https://github.com/roli-lpci/agent-signage.git
copilot plugin marketplace add roli-lpci/agent-signage
copilot plugin install agent-signage@hermes-labs
```

Release 0.2.1 does not include the Copilot hook yet, so the first line installs the current
source. It replaces any copy that pip installed in the same Python environment. Keep
`--force-reinstall`. The source is also numbered 0.2.1, so without it pip keeps the old copy.

If you installed with Homebrew, create and activate a virtual environment first. If you
installed in a virtual environment, activate it before starting Copilot so it can find
`agent-signage-copilot-hook`.

If the `hermes-labs` marketplace is already registered, refresh it with
`copilot plugin marketplace update hermes-labs`. If the older catalog installed
the Claude Code plugin in Copilot, run `copilot plugin uninstall agent-signage`,
then install `agent-signage@hermes-labs` again.

In a new Copilot CLI session, run `/plugin list` to confirm the plugin is
enabled. Copilot CLI hooks run only when hooks are enabled for the session and
the plugin is trusted. The package requires Python 3.9 or newer and Git.

This integration is maintained by Hermes Labs. The package and plugin are
open-source contributions from the Hermes Labs maintainers; the hook is a
deterministic local check, not an autonomous reviewer or a guarantee that a
file operation is correct.

## How often will I see a gap warning?

The first edit after a teammate pushes can stay quiet. The hook compares
your branch with the last upstream commit Git knows about locally. It never
fetches. An unchanged gap warns once per session. A new session can repeat
the warning, and a fetch that changes the gap can trigger another warning
in the same session.

In a [two-repository test](../../tests/test_copilot_hook.py), one new commit
went unseen until a manual fetch. The next edit warned once and the repeat
edit stayed quiet. After a second upstream commit, a fresh session still
reported one commit behind. Fetching again changed the warning to two.

To see whether your own reading is stale, run the first command before and
after your usual fetch on a branch with an upstream.

```bash
git rev-list --count 'HEAD..@{upstream}'
git fetch
git rev-list --count 'HEAD..@{upstream}'
```

The [earlier survey](../../evals/metrics-0.1.2.json) detected all 16
checkouts known to be behind their local tracking refs. It didn't measure
how often those refs differ from the server or how often users see warnings.

To reproduce the synthetic Copilot events after [development setup](../../CONTRIBUTING.md),
run `pytest tests/test_copilot_hook.py -k gap_across_fetches_and_sessions`.
