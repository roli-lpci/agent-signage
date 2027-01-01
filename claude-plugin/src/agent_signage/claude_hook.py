"""The command `agent-signage install` writes, and how to recognise it again.

`install` and `doctor` share this so they agree on which entries belong to us:
`install` repairs the ones it wrote, `doctor` says what to do about the rest.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from typing import Optional

_CELLAR = re.compile(r"^(?P<prefix>.*)/Cellar/(?P<name>[^/]+)/(?P<version>[^/]+)/(?P<rest>.+)$")
_PYTHON = re.compile(r"^(?:python|pypy)[\d.]*(?:\.exe)?$", re.IGNORECASE)

# The module or the console script, as a whole word, plus the word after it.
_NAMES_US = re.compile(
    r"""(?:-m\s+agent_signage|(?:^|[\s/\\"'])agent-signage(?:\.exe)?)"""
    r"""(?=$|[\s"';|&)>])["']?\s*(?P<next>[\w-]*)"""
)


def stable_python(executable: Optional[str] = None) -> str:
    """The running Python, by a path that survives an upgrade where one exists.

    A virtual environment's symlink is not resolved: that would lead to the base
    Python, which does not have this package. Its `bin/python` is used instead of
    `bin/python3.13`, which is gone once it is rebuilt with 3.14. Homebrew's
    `Cellar/<name>/<version>` is removed on upgrade, while `opt/<name>` always
    points at the current version, so that one is used when both are the same.
    """
    path = executable or sys.executable
    if not path:
        return "python3"
    m = _CELLAR.match(path)
    if m:
        keg = os.path.join(m.group("prefix"), "Cellar", m.group("name"), m.group("version"))
        opt = os.path.join(m.group("prefix"), "opt", m.group("name"))
        if os.path.realpath(opt) == os.path.realpath(keg):
            path = os.path.join(opt, m.group("rest"))
    bindir = os.path.dirname(path)
    plain = os.path.join(bindir, "python")
    if (os.path.isfile(os.path.join(os.path.dirname(bindir), "pyvenv.cfg"))
            and os.path.exists(plain) and os.path.realpath(plain) == os.path.realpath(path)):
        path = plain
    if os.name == "nt":
        # Claude Code runs hooks in Git Bash there, where "\" is an escape.
        path = path.replace("\\", "/")
    return path


def default_command() -> str:
    return " ".join(shlex.quote(p) for p in (stable_python(), "-m", "agent_signage"))


def is_plain(command: str) -> bool:
    """Exactly `<some python> -m agent_signage`, the only form `install` writes."""
    if "$" in command or "`" in command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (len(words) == 3 and words[1:] == ["-m", "agent_signage"]
            and bool(_PYTHON.match(re.split(r"[/\\]", words[0])[-1])))


def is_customised(command: str) -> bool:
    """Runs this hook in a form the user wrote: a wrapper, a flag, a variable.

    The publication gate also names this package but is a different hook.
    """
    m = _NAMES_US.search(command)
    return bool(m) and m.group("next") != "gate" and not is_plain(command)
