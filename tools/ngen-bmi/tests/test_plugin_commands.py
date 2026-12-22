"""Filling plugin command templates and running them with their output streamed."""

import sys
from pathlib import Path

import pytest

from ngen_bmi.plugins.commands import fill, run_streaming
from ngen_bmi.plugins.schema import PluginError


def test_fill_replaces_and_flattens():
    cmd = fill(["${python}", "${source}/prep.py", "--range", "${start}..${end}", ["--ids", "${ids}"]],
               {"python": "/usr/bin/python3", "source": "/src", "start": "a", "end": "b",
                "ids": "cat-1,cat-2"})
    assert cmd == ["/usr/bin/python3", "/src/prep.py", "--range", "a..b", "--ids", "cat-1,cat-2"]


def test_fill_drops_group_with_empty_value():
    assert fill(["run", ["--ids", "${ids}"]], {"ids": ""}) == ["run"]
    assert fill(["run", ["--ids", "${ids}"]], {}) == ["run"]


def test_fill_keeps_spaces_in_one_arg():
    assert fill(["--out", "${out}"], {"out": "/a b"}) == ["--out", "/a b"]


def test_fill_expands_tilde_at_start_only(monkeypatch):
    monkeypatch.setenv("HOME", "/home/u")
    assert fill(["~/x", "a~b", "${p}"], {"p": "~/y"}) == ["/home/u/x", "a~b", "/home/u/y"]


def test_fill_missing_required_raises():
    with pytest.raises(PluginError, match=r"\$\{gpkg\}"):
        fill(["--gpkg", "${gpkg}"], {})
    with pytest.raises(PluginError, match=r"\$\{gpkg\}"):
        fill(["--gpkg", "${gpkg}"], {"gpkg": ""})


def test_run_streaming_writes_log_and_stdout(tmp_path, capfd):
    log = tmp_path / "logs" / "x.log"
    run_streaming([sys.executable, "-c", "import os,sys; print('hi', os.getcwd()); "
                   "print('err', file=sys.stderr); print(os.environ['ZZ'])"],
                  cwd=tmp_path, log=log, env={"ZZ": "set"})
    out = capfd.readouterr().out
    text = log.read_text()
    for s in ("hi " + str(tmp_path), "err", "set"):
        assert s in out and s in text


def test_run_streaming_failure_shows_tail(tmp_path, capfd):
    log = tmp_path / "x.log"
    script = "import sys\nfor i in range(1, 31): print('line', i)\nsys.exit(3)"
    with pytest.raises(PluginError) as info:
        run_streaming([sys.executable, "-c", script], cwd=tmp_path, log=log)
    msg = str(info.value)
    assert str(log) in msg and "line 30" in msg and "line 1\n" not in msg and "3" in msg


def test_run_streaming_missing_program(tmp_path):
    with pytest.raises(PluginError, match="no-such-program"):
        run_streaming(["no-such-program-xyz"], cwd=tmp_path, log=tmp_path / "x.log")


def test_run_streaming_interrupt_stops_child(tmp_path, monkeypatch):
    import time

    class Interrupting:
        def write(self, text):
            raise KeyboardInterrupt

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stdout", Interrupting())
    marker = tmp_path / "still-running"
    script = (f"import time; print('x', flush=True); time.sleep(2); "
              f"open({str(marker)!r}, 'w').close()")
    with pytest.raises(KeyboardInterrupt):
        run_streaming([sys.executable, "-c", script], cwd=tmp_path, log=tmp_path / "x.log")
    time.sleep(3)
    assert not marker.exists()   # the child was stopped, not left running
