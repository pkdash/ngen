"""Filling a plugin's command templates and running them.

Commands are argument lists, never shell strings: a filled-in path with a space
in it stays one argument.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Union

from .schema import PluginError, placeholders_in

__all__ = ["fill", "fill_one", "run_streaming"]

Template = List[Union[str, List[str]]]


def _expand(arg: str) -> str:
    return os.path.expanduser(arg) if arg.startswith("~") else arg


def _substitute(arg: str, values: Dict[str, str]) -> str:
    for name in placeholders_in(arg):
        arg = arg.replace("${" + name + "}", values[name])
    return _expand(arg)


def fill_one(text: str, values: Dict[str, str], where: str = "") -> str:
    """One templated string; every placeholder in it must have a non-empty value."""
    missing = [n for n in placeholders_in(text) if not values.get(n)]
    if missing:
        raise PluginError(f"{where or text!r}: no value for "
                          + ", ".join("${" + n + "}" for n in missing))
    return _substitute(text, values)


def fill(template: Template, values: Dict[str, str]) -> List[str]:
    """The command ``template`` with ``${name}`` replaced from ``values``.

    An inner list is an optional group: it is left out when any placeholder in
    it has no value or an empty one, else flattened into the command. A
    placeholder outside a group must have a value. ``~`` at the start of an
    argument is expanded.
    """
    cmd: List[str] = []
    for arg in template:
        if isinstance(arg, list):
            if all(values.get(n) for a in arg for n in placeholders_in(a)):
                cmd.extend(_substitute(a, values) for a in arg)
        else:
            cmd.append(fill_one(arg, values, where=f"argument {arg!r}"))
    return cmd


def run_streaming(cmd: List[str], *, cwd: Path, log: Path,
                  env: Optional[Dict[str, str]] = None) -> None:
    """Run ``cmd`` in ``cwd``, copying its output to ``sys.stdout`` and to ``log`` as it comes.

    ``sys.stdout`` is flushed after every line so a notebook cell shows a long
    build as it runs. ``env`` is added to the current environment. A non-zero
    exit raises :class:`PluginError` naming ``log`` with its last lines.
    """
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    full_env = dict(os.environ, **(env or {}))
    tail: deque = deque(maxlen=20)
    with open(log, "w", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(cmd) + "\n")
        try:
            proc = subprocess.Popen(cmd, cwd=str(cwd), env=full_env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace",
                                    bufsize=1)
        except OSError as e:
            fh.write(f"could not start: {e}\n")
            raise PluginError(f"could not run {cmd[0]}: {e}") from None
        try:
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                fh.write(line)
                tail.append(line)
        except BaseException:   # e.g. a notebook interrupt: do not leave the build running
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            raise
        finally:
            proc.stdout.close()
        code = proc.wait()
    if code != 0:
        raise PluginError(f"command failed (exit {code}): {' '.join(cmd)}\n"
                          f"Full output: {log}\nLast lines:\n" + "".join(tail).rstrip())
