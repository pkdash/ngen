"""Routed runs (``-m routing``): ngen runs t-route after the simulation.

Needs what ``test_ngen.py`` needs, plus an ngen built with routing
(``make -C commands install-troute configure-routing build``) and t-route in the
venv. Runs the 5-catchment gauge_01073000 example for 2 days (48 hours): most of
a routed run's time is t-route starting up.
"""

import os
import subprocess

import numpy as np
import pytest
import yaml

from ngen_bmi import Project, find_ngen
from ngen_bmi.registry import REPO_ROOT

pytestmark = [pytest.mark.ngen, pytest.mark.routing]

GAUGE = REPO_ROOT / "data/gauge_01073000"
REALIZATION = GAUGE / "example_bmi_multi_realization_config_w_routing.json"
GPKG = GAUGE / "gauge_01073000.gpkg"
END = "2015-12-02 23:00:00"                 # 2015-12-01 00:00 + 47 h: 48 hourly outputs
SEGMENTS = [11223, 11224, 11371, 11410, 11509]


def _prerequisites():
    from ngen_bmi.runner import ngen_info
    try:
        binary = find_ngen()
    except FileNotFoundError as err:
        return str(err)
    info = ngen_info(binary)
    for feature in ("NGEN_WITH_BMI_C", "NGEN_WITH_BMI_FORTRAN", "NGEN_WITH_ROUTING"):
        if info.get(feature, "OFF").upper() != "ON":
            return (f"{binary} was built without {feature} (make -C commands install-troute "
                    f"configure-routing build)")
    for mod in ("nwm_routing", "netCDF4", "pymt_cfe", "pymt_noah_owp", "pymt_pet"):
        try:
            __import__(mod)
        except ImportError:
            return f"{mod} is not installed"
    if not GPKG.is_file():
        return f"{GPKG} is missing"
    return None


_missing = _prerequisites()
if _missing:
    pytest.skip(f"routing integration prerequisites: {_missing}", allow_module_level=True)


def _root_state():
    """Where a t-route path left relative would write, so a test can see that nothing did.

    - git's view of the repo, every untracked file listed (not only its folder);
    - the repo root's own entries, ignored ones included (``./troute_logs/``);
    - every file under the example's folder, with its size and mtime.
    """
    git = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                         cwd=REPO_ROOT, capture_output=True, text=True)
    status = set(git.stdout.splitlines()) if git.returncode == 0 else set()
    top = set(os.listdir(REPO_ROOT))
    gauge = {(str(p.relative_to(GAUGE)), p.stat().st_size, p.stat().st_mtime_ns)
             for p in GAUGE.rglob("*") if p.is_file()}
    return {"git status": status, "repo root": top, GAUGE.name: gauge}


@pytest.fixture(scope="module")
def root_before():
    return _root_state()


@pytest.fixture(scope="module")
def runs(tmp_path_factory, root_before):
    return tmp_path_factory.mktemp("routed")


def load() -> Project:
    p = Project.load(REALIZATION, hydrofabric=GPKG, root=REPO_ROOT)
    p.realization["time"]["end_time"] = END
    return p


@pytest.fixture(scope="module")
def base(runs):
    return load().run(runs / "base", overwrite=True)


@pytest.fixture(scope="module")
def changed(runs):
    p = load()
    p.module("cfe").set(satdk=2.0e-05)
    return p.run(runs / "satdk", overwrite=True)


@pytest.fixture(scope="module")
def parallel(runs):
    """A 2-rank routed run, or the reason it cannot run here."""
    from ngen_bmi.runner import find_mpirun, find_partition_generator, ngen_info
    binary = find_ngen()
    if ngen_info(binary).get("NGEN_WITH_MPI", "OFF").upper() != "ON":
        return f"{binary} was built without NGEN_WITH_MPI (configure with MPI=ON)"
    try:
        find_mpirun()
        find_partition_generator(binary)
    except FileNotFoundError as err:
        return str(err)
    return load().run(runs / "mpi2", overwrite=True, nprocs=2)     # t-route runs on rank 0


@pytest.fixture(scope="module")
def unrouted(runs):
    return load().run(runs / "unrouted", overwrite=True, drop_routing=True, validate=False)


def test_routed_output(base):
    df = base.routing()
    assert list(df.columns) == ["time", "feature_id", "flow", "velocity", "depth"]
    assert sorted(df["feature_id"].unique()) == SEGMENTS
    assert len(df) == len(SEGMENTS) * 48
    # t-route labels each value with the end of its interval.
    assert df["time"].min() == np.datetime64("2015-12-01T01:00")
    assert df["time"].max() == np.datetime64("2015-12-03T00:00")
    assert df["flow"].notna().all() and (df["flow"] >= 0).all() and df["flow"].max() > 0
    seg = base.segment("wb-11223")
    assert len(seg) == 48 and (seg["feature_id"] == 11223).all()
    assert list(base.chanobs().columns) == ["time", "feature_id", "streamflow"]


def test_routed_files_stay_in_run_dir(base):
    cfg = yaml.safe_load(base.routing_config.read_text())
    forcing = cfg["compute_parameters"]["forcing_parameters"]
    assert (forcing["nts"], forcing["dt"], forcing["qts_subdivisions"]) == (576, 300, 12)
    assert cfg["compute_parameters"]["restart_parameters"]["start_datetime"] == \
        "2015-12-01_00:00:00"
    assert len(list((base.run_dir / "troute").glob("troute_output_*.nc"))) == 1
    assert (base.run_dir / "Chanobs.nc").is_file()
    assert "Unable to import a supported routing module" not in base.log.read_text()


def test_parameter_change_reaches_the_routed_flow(base, changed):
    a, b = base.routing(), changed.routing()
    assert a[["time", "feature_id"]].equals(b[["time", "feature_id"]])
    assert not np.array_equal(a["flow"].to_numpy(), b["flow"].to_numpy())


def test_parallel_routed_run_equals_serial(base, parallel):
    if isinstance(parallel, str):
        pytest.skip(parallel)
    assert parallel.routing().equals(base.routing())


def test_drop_routing_skips_t_route(unrouted):
    assert not unrouted.routing_config.exists()
    with pytest.raises(FileNotFoundError, match="was the run routed"):
        unrouted.routing()


def test_nothing_written_to_root(root_before, base, changed, parallel, unrouted):
    """Every run of this module has finished (the fixtures above), whatever the test order."""
    after = _root_state()
    for what, seen in after.items():
        assert seen == root_before[what], (
            f"{what} changed: new {sorted(seen - root_before[what])[:5]}, "
            f"gone {sorted(root_before[what] - seen)[:5]}")
