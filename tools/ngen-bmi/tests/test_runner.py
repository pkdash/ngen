"""Runner and RunResult, with a stand-in ngen script."""

import json
import os
import stat
import subprocess
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from ngen_bmi import NgenRunError, find_ngen, runner
from ngen_bmi.runner import (check_features, find_mpirun, find_partition_generator, ngen_info,
                             partition_count, required_features, scan_log)

LOG = """\
NGen Framework 0.3.0
Exception setting parameter value: bad
Skipping parameter: satdk
Cannot pass parameter of type String as a BMI parameter, skipping refkdt
Cannot pass non-numeric lists as a BMI parameter, skipping SMCMAX
"""


def test_scan_log():
    assert scan_log(LOG) == ["satdk", "refkdt", "SMCMAX"]
    assert scan_log("all good\n") == []


def test_find_ngen(fake_ngen, monkeypatch, tmp_path):
    assert find_ngen() == fake_ngen
    assert find_ngen(fake_ngen) == fake_ngen
    with pytest.raises(FileNotFoundError, match="ngen="):
        find_ngen(tmp_path / "missing")
    monkeypatch.setenv("NGEN_BIN", str(tmp_path / "missing"))
    with pytest.raises(FileNotFoundError, match="NGEN_BIN"):
        find_ngen()


def test_required_and_checked_features(fake_ngen, monkeypatch, load):
    p = load()
    need = required_features(p.realization, ["a.gpkg"])
    assert need == ["NGEN_WITH_BMI_C", "NGEN_WITH_BMI_FORTRAN", "NGEN_WITH_ROUTING",
                    "NGEN_WITH_SQLITE"]
    assert ngen_info(fake_ngen) == {"NGEN_WITH_BMI_C": "ON", "NGEN_WITH_BMI_FORTRAN": "ON"}
    with pytest.raises(NgenRunError, match="drop_routing=True"):
        check_features(fake_ngen, need)
    check_features(fake_ngen, ["NGEN_WITH_BMI_C"])


def test_run_writes_reads_and_uses_root_as_cwd(load, fake_ngen, project_dir, tmp_path):
    p = load()
    p.module("cfe").set(satdk=2e-5)
    run = p.run(tmp_path / "run", validate=False, drop_routing=True)
    assert f"cwd={project_dir}" in run.log.read_text()
    assert run.catchment_ids() == ["cat-1", "cat-2", "cat-3"]
    assert run.nexus_ids() == ["nex-1"]
    cat = run.catchment("cat-2")
    assert list(cat.columns) == ["Time Step", "Time", "Q_OUT"]
    assert cat["Time"].dtype.kind == "M" and cat["Q_OUT"].tolist() == [0.5, 0.25]
    nex = run.nexus("nex-1")
    assert list(nex.columns) == ["time_index", "time", "flow"]
    assert nex["flow"].tolist() == [1.5, 1.25]
    assert nex["time"].iloc[1] == pd.Timestamp("2015-12-01 01:00:00")
    with pytest.raises(FileNotFoundError):
        run.catchment("cat-9")


def test_run_dir_protection(load, fake_ngen, tmp_path):
    p = load()
    p.run(tmp_path / "run", validate=False, drop_routing=True)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        p.run(tmp_path / "run", validate=False, drop_routing=True)
    p.run(tmp_path / "run", validate=False, drop_routing=True, overwrite=True)
    other = tmp_path / "precious"
    other.mkdir()
    (other / "notes.txt").write_text("keep")
    with pytest.raises(FileExistsError, match="not removing"):
        p.run(other, validate=False, drop_routing=True, overwrite=True)
    assert (other / "notes.txt").read_text() == "keep"


def test_routing_needs_the_feature(load, fake_ngen, tmp_path):
    with pytest.raises(NgenRunError, match="NGEN_WITH_ROUTING"):
        load().run(tmp_path / "run", validate=False)


def test_python_env_exposes_the_running_venv(monkeypatch, tmp_path):
    """A Python-enabled ngen finds its venv only via VIRTUAL_ENV and PATH."""
    venv = tmp_path / "venv"
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    env = runner._python_env({"PATH": "/usr/bin"})
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PATH"].split(":") == [str(venv / "bin"), "/usr/bin"]
    # An activated (or the image's wrapper-chosen) venv is left alone
    assert runner._python_env({"PATH": "/usr/bin", "VIRTUAL_ENV": "/opt/v"}) == \
        {"PATH": "/usr/bin", "VIRTUAL_ENV": "/opt/v"}
    # Not in a venv: nothing to add
    monkeypatch.setattr(sys, "base_prefix", str(venv))
    assert runner._python_env({"PATH": "/usr/bin"}) == {"PATH": "/usr/bin"}


@pytest.mark.parametrize("nprocs", [None, 2])
def test_run_ngen_starts_ngen_with_the_venv(nprocs, monkeypatch, tmp_path):
    """run_ngen hands the venv to the ngen it starts, serial and under mpirun."""
    venv = tmp_path / "venv"
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin")
    before = dict(os.environ)
    mpirun = tmp_path / "mpirun"
    mpirun.write_text("#!/bin/sh\n")
    mpirun.chmod(mpirun.stat().st_mode | stat.S_IXUSR)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(cmd=cmd, env=kwargs["env"])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    hf = SimpleNamespace(catchments=tmp_path / "c.gpkg", nexus=tmp_path / "n.gpkg")
    runner.run_ngen(tmp_path / "ngen", hf, tmp_path / "real.json", tmp_path / "ngen.log",
                    tmp_path, nprocs=nprocs, partition=tmp_path / "part.json", mpirun=mpirun)
    assert seen["env"]["VIRTUAL_ENV"] == str(venv)
    assert seen["env"]["PATH"].split(os.pathsep)[0] == str(venv / "bin")
    assert (seen["cmd"][0] == str(mpirun.resolve())) == (nprocs == 2)
    if nprocs == 2:
        # Each rank starts through env PATH=...: mpirun would put its own bin/ first.
        cmd = seen["cmd"]
        i = next(k for k, a in enumerate(cmd) if os.path.basename(a) == "env")
        assert cmd[i + 1:i + 3] == ["PATH=" + seen["env"]["PATH"], str(tmp_path / "ngen")]
    assert dict(os.environ) == before


def test_nonzero_exit_raises_with_log_tail(load, fake_ngen, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_NGEN_EXIT", "3")
    monkeypatch.setenv("FAKE_NGEN_LOG", "something broke")
    with pytest.raises(NgenRunError, match="status 3(.|\n)*something broke") as err:
        load().run(tmp_path / "run", validate=False, drop_routing=True)
    assert err.value.log == tmp_path / "run/ngen.log"


def test_skipped_parameter_raises(load, fake_ngen, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_NGEN_LOG", "Skipping parameter: satdk")
    with pytest.raises(NgenRunError, match="skipped parameter.*satdk"):
        load().run(tmp_path / "run", validate=False, drop_routing=True)


def test_run_validates_first(load, fake_ngen, fake_model, tmp_path):
    p = load()
    p.module("cfe").set(satdk=2e-5)
    fake_model.readback_scale = 2.0
    from ngen_bmi import ValidationError
    with pytest.raises(ValidationError):
        p.run(tmp_path / "run", drop_routing=True)
    assert not (tmp_path / "run/ngen.log").exists()


# ------------------------------------------------------------ parallel (MPI) runs
FAKE_MPIRUN = """\
#!{python}
# Stand-in for mpirun: records its argv and Open MPI env, then runs the command once.
import json, os, subprocess, sys
rec = {{"argv": sys.argv[1:],
        "env": {{k: v for k, v in os.environ.items() if k.startswith("OMPI_")}}}}
with open(os.environ["FAKE_MPIRUN_RECORD"], "w") as fh:
    json.dump(rec, fh)
assert sys.argv[1] == "-n"
sys.exit(subprocess.call(sys.argv[3:]))
"""

FAKE_PARTITION_GENERATOR = """\
#!{python}
# Stand-in for partitionGenerator: cats nex out n '' ''.
import json, os, sys
if os.environ.get("FAKE_PG_FAIL"):
    print("Input error: cannot partition")
    sys.exit(1)
n = int(sys.argv[4])
json.dump({{"partitions": [{{"id": i}} for i in range(n)]}}, open(sys.argv[3], "w"))
print("Partitioning into", n, "partitions")
"""


def _script(path, text):
    path.write_text(text.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def mpi(fake_ngen, monkeypatch, tmp_path):
    """fake ngen reporting NGEN_WITH_MPI, plus fake mpirun and partitionGenerator beside it."""
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_BMI_FORTRAN: ON\n"
                                         "  NGEN_WITH_MPI: ON")
    mpirun = _script(fake_ngen.parent / "mpirun", FAKE_MPIRUN)
    _script(fake_ngen.parent / "partitionGenerator", FAKE_PARTITION_GENERATOR)
    record = tmp_path / "mpirun.json"
    monkeypatch.setenv("FAKE_MPIRUN_RECORD", str(record))
    monkeypatch.setenv("NGEN_MPIRUN", str(mpirun))
    for var in ("OMPI_ALLOW_RUN_AS_ROOT", "OMPI_ALLOW_RUN_AS_ROOT_CONFIRM",
                "OMPI_MCA_rmaps_base_oversubscribe", "NGEN_PARTITION_GENERATOR"):
        monkeypatch.delenv(var, raising=False)
    return lambda: json.loads(record.read_text())


def test_parallel_run_generates_partitions_and_uses_mpirun(load, mpi, tmp_path):
    run = load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=2)
    rec = mpi()
    parts = tmp_path / "run/partitions_2.json"
    assert rec["argv"][:2] == ["-n", "2"]
    assert rec["argv"][-1] == str(parts)
    assert rec["argv"][-2] == str(run.realization)
    assert partition_count(parts) == 2
    assert "Partitioning into 2" in (tmp_path / "run/partition.log").read_text()
    assert run.catchment_ids() == ["cat-1", "cat-2", "cat-3"]


def test_parallel_run_reuses_a_partition_file(load, mpi, tmp_path):
    mine = tmp_path / "mine.json"
    mine.write_text(json.dumps({"partitions": [{"id": 0}, {"id": 1}, {"id": 2}]}))
    p = load()
    p.run(tmp_path / "run", validate=False, drop_routing=True, partition=mine)
    assert mpi()["argv"][:2] == ["-n", "3"]
    assert json.loads((tmp_path / "run/partitions_3.json").read_text()) == json.loads(
        mine.read_text())
    assert not (tmp_path / "run/partition.log").exists()
    # The saved copy can be reused to rerun into the same run_dir, which overwrite removes.
    saved = tmp_path / "run/partitions_3.json"
    p.run(tmp_path / "run", validate=False, drop_routing=True, partition=saved, overwrite=True)
    assert json.loads(saved.read_text()) == json.loads(mine.read_text())
    with pytest.raises(ValueError, match="nprocs=2 but .* has 3 partitions"):
        p.run(tmp_path / "run2", validate=False, drop_routing=True, nprocs=2, partition=mine)


def test_one_process_stays_serial(load, mpi, tmp_path):
    run = load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=1)
    assert not (tmp_path / "mpirun.json").exists()
    assert not list(run.run_dir.glob("partitions_*.json"))


@pytest.mark.parametrize("nprocs,match", [(0, "positive integer"), (2.0, "positive integer"),
                                          (4, "more than the 3 catchments")])
def test_bad_nprocs(load, mpi, tmp_path, nprocs, match):
    with pytest.raises(ValueError, match=match):
        load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=nprocs)
    assert not (tmp_path / "run").exists()


def test_parallel_needs_an_mpi_build(load, fake_ngen, tmp_path):
    with pytest.raises(NgenRunError, match="NGEN_WITH_MPI"):
        load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=2)


def test_partition_generator_failure_raises(load, mpi, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_PG_FAIL", "1")
    with pytest.raises(NgenRunError, match="partitionGenerator exited(.|\n)*cannot partition"):
        load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=2)
    assert not (tmp_path / "run/ngen.log").exists()


def test_mpi_env_for_root_and_oversubscription(load, mpi, monkeypatch, tmp_path):
    monkeypatch.setattr(runner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(runner.os, "cpu_count", lambda: 1)
    load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=2)
    assert mpi()["env"] == {"OMPI_ALLOW_RUN_AS_ROOT": "1", "OMPI_ALLOW_RUN_AS_ROOT_CONFIRM": "1",
                            "OMPI_MCA_rmaps_base_oversubscribe": "1"}


def test_mpi_env_for_a_normal_user(load, mpi, monkeypatch, tmp_path):
    monkeypatch.setattr(runner.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(runner.os, "cpu_count", lambda: 8)
    load().run(tmp_path / "run", validate=False, drop_routing=True, nprocs=2)
    assert mpi()["env"] == {}


def test_find_partition_generator_and_mpirun(mpi, fake_ngen, monkeypatch, tmp_path):
    assert find_partition_generator(fake_ngen) == fake_ngen.parent / "partitionGenerator"
    monkeypatch.setenv("NGEN_PARTITION_GENERATOR", str(tmp_path / "missing"))
    with pytest.raises(FileNotFoundError, match="NGEN_PARTITION_GENERATOR"):
        find_partition_generator(fake_ngen)
    assert find_mpirun() == fake_ngen.parent / "mpirun"
    with pytest.raises(FileNotFoundError, match="mpirun="):
        find_mpirun(tmp_path / "missing")
    monkeypatch.delenv("NGEN_MPIRUN")
    monkeypatch.setenv("PATH", str(fake_ngen.parent))
    assert find_mpirun() == fake_ngen.parent / "mpirun"
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="no MPI launcher"):
        find_mpirun()


def test_partition_count_rejects_other_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"catchments": []}')
    with pytest.raises(ValueError, match="not an ngen partition config"):
        partition_count(bad)
