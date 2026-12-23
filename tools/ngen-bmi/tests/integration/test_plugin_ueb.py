"""The UEB plugin end to end (``-m ueb``): prepare, set parameters and run, in both modes.

Needs the ``ueb`` plugin installed in the user's plugins folder first::

    BOOST_ROOT=/opt/boost-built python -c "from ngen_bmi import plugins; plugins.install('~/ueb_bmi')"

plus an ngen binary, ``data/gage-10109001`` (``make -C commands prepare-data``) and the global
baseline ``data/gage-10109001-ueb-baseline/global`` (CSVs of the old ``prepare-ueb``/``run-ueb``
targets, 88 catchments). ``UEB_BMI_SRC`` (default ``~/ueb_bmi``) is the ueb_bmi checkout, used
for the config-only install. The baseline test runs every catchment; the others use a
3-catchment subset (about 10 minutes in all).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ngen_bmi import Project, find_ngen, plugins
from ngen_bmi.plugins import RunSpec
from ngen_bmi.registry import REPO_ROOT

pytestmark = [pytest.mark.ngen, pytest.mark.ueb]

DATA = REPO_ROOT / "data/gage-10109001"
GPKG = DATA / "config/gage-10109001_subset.gpkg"
FORCING = DATA / "forcings/forcings.nc"
BASELINE = REPO_ROOT / "data/gage-10109001-ueb-baseline/global"
START, END = "2010-12-01", "2011-01-31T23"
EXTRA = ["--synthetic", "--resolution", "500"]
SUBSET = ["cat-2861379", "cat-2861380", "cat-2861387"]
SUBSET_NEXUS = ["nex-2861380", "nex-2861381", "nex-2861388"]
# Read now: conftest points NGEN_PLUGINS_DIR at an empty folder for every test.
USER_PLUGINS = plugins.plugins_dir()
UEB_SOURCE = Path(os.environ.get("UEB_BMI_SRC", "~/ueb_bmi")).expanduser()
LEAN_NGEN = Path(os.environ["NGEN_LEAN_BIN"]) if os.environ.get("NGEN_LEAN_BIN") else None


def _prerequisites():
    try:
        find_ngen()
    except FileNotFoundError as err:
        return str(err)
    if not (USER_PLUGINS / "ueb" / "install.json").is_file():
        return (f"no ueb plugin in {USER_PLUGINS}; install it first: "
                "plugins.install('~/ueb_bmi')")
    for path in (GPKG, FORCING, BASELINE, UEB_SOURCE / "ngen-plugin.json"):
        if not path.exists():
            return f"{path} is missing"
    return None


_missing = _prerequisites()
if _missing:
    pytest.skip(f"UEB plugin prerequisites: {_missing}", allow_module_level=True)


@pytest.fixture(scope="module")
def user_plugins():
    """The user's plugins folder, for module fixtures (they run before conftest's)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NGEN_PLUGINS_DIR", str(USER_PLUGINS))
        yield


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("NGEN_PLUGINS_DIR", str(USER_PLUGINS))


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("ueb")


@pytest.fixture(scope="module")
def full(work, user_plugins):
    """Every catchment of gage-10109001, prepared and run with no changes."""
    run = plugins.prepare("ueb", gpkg=GPKG, forcing=FORCING, start=START, end=END,
                          out=work / "full", extra=EXTRA)
    return Project.from_run(run).run(work / "full-run")


@pytest.fixture(scope="module")
def subset(work, user_plugins):
    """The prepared 3-catchment run folder."""
    return plugins.prepare("ueb", gpkg=GPKG, forcing=FORCING, start=START, end=END,
                           out=work / "subset", ids=SUBSET, extra=EXTRA)


@pytest.fixture(scope="module")
def subset_run(work, subset, user_plugins):
    return Project.from_run(subset).run(work / "subset-run")


@pytest.fixture(scope="module")
def rho_run(work, subset, user_plugins):
    """Live mode, rho=300: returns the project (before the run) and the result."""
    p = Project.from_run(subset)
    p.module("ueb").set(rho=300)
    return p, p.run(work / "rho-run")


def outputs(folder):
    """{file name: frame} for every catchment and nexus CSV in an ngen output folder."""
    out = {}
    for path in sorted(Path(folder).glob("cat-*.csv")):
        out[path.name] = pd.read_csv(path)
    for path in sorted(Path(folder).glob("nex-*_output.csv")):
        out[path.name] = pd.read_csv(path, header=None)
    return out


def assert_same_outputs(got, expected, names=None, atol=0.0):
    """Same files (or ``names``), headers and times; values equal within ``atol``."""
    a, b = outputs(got), outputs(expected)
    names = sorted(b) if names is None else sorted(names)
    assert sorted(set(a) & set(names)) == names, f"missing in {got}: {set(names) - set(a)}"
    for name in names:
        x, y = a[name], b[name]
        assert list(x.columns) == list(y.columns), name
        assert x.shape == y.shape, name
        for col in x.columns:
            if pd.api.types.is_numeric_dtype(y[col]):
                np.testing.assert_allclose(x[col], y[col], rtol=0, atol=atol, err_msg=name)
            else:
                assert (x[col].astype(str).str.strip() == y[col].astype(str).str.strip()).all(), \
                    f"{name}: {col}"


def subset_files():
    return [f"{c}.csv" for c in SUBSET] + [f"{n}_output.csv" for n in SUBSET_NEXUS]


def test_prepare_and_run_matches_baseline(full):
    """Every catchment and nexus CSV equals the old Phase 3 global run, within 6-decimal rounding
    (the baseline prints 9 decimals)."""
    assert len(full.catchment_ids()) == 88
    assert_same_outputs(full.run_dir, BASELINE, atol=5e-7)


def test_subset_run(subset, subset_run):
    assert subset.catchments == SUBSET and subset.nexus == SUBSET_NEXUS
    command = (subset_run.run_dir / "ngen.log").read_text().splitlines()[0]
    assert f" {','.join(SUBSET)} " in command and f" {','.join(SUBSET_NEXUS)} " in command
    assert subset_run.catchment_ids() == SUBSET
    # UEB runs each catchment on its own, so the subset gives the full run's values.
    assert_same_outputs(subset_run.run_dir, BASELINE, names=[f"{c}.csv" for c in SUBSET],
                        atol=5e-7)


def test_from_files_route_same_csvs(work, subset, subset_run, live):
    """A folder the user already has: no ngen-run.json needed."""
    spec = RunSpec.from_files(realization=subset.realization, gpkg=GPKG, ids=SUBSET)
    assert spec.folder == subset.folder and spec.nexus == SUBSET_NEXUS
    result = Project.from_run(spec).run(work / "from-files-run")
    assert_same_outputs(result.run_dir, subset_run.run_dir, names=subset_files())


@pytest.mark.parametrize("breakage, message", [
    ("control", "control.dat"),
    ("param", "rho"),
])
def test_broken_inputs_reported_before_ngen(work, subset, live, breakage, message):
    from ngen_bmi.project import ValidationError
    folder = work / f"broken-{breakage}"
    shutil.copytree(subset.folder, folder)
    ueb = folder / "config/cat_config/ueb" / SUBSET[1]
    if breakage == "control":
        (ueb / "control.dat").unlink()
    else:
        lines = (ueb / "param.dat").read_bytes().splitlines(keepends=True)   # LF or CRLF
        i = next(i for i, ln in enumerate(lines) if ln.startswith(b"rho:"))
        (ueb / "param.dat").write_bytes(b"".join(lines[:i] + lines[i + 2:]))
    run_dir = work / f"broken-{breakage}-run"
    with pytest.raises(ValidationError, match=message):
        Project.from_run(folder).run(run_dir)
    assert not (run_dir / "ngen.log").exists()


def test_readonly_forcing_folder(work, live):
    """The Tmin/Tmax copy goes into the run folder, never next to the user's forcing file.

    The devcontainer runs as root, which chmod does not stop, so this also checks that nothing
    new appears in the forcing folder."""
    ro = work / "readonly"
    ro.mkdir()
    shutil.copy2(FORCING, ro / "forcings.nc")
    ro.chmod(0o555)
    try:
        run = plugins.prepare("ueb", gpkg=GPKG, forcing=ro / "forcings.nc", start=START,
                              end=END, out=work / "readonly-run", ids=SUBSET[:1], extra=EXTRA)
        assert sorted(p.name for p in ro.iterdir()) == ["forcings.nc"]
        assert (run.folder / "forcings_tminmax.nc").is_file()
    finally:
        ro.chmod(0o755)


def test_set_rho_changes_swe(subset, subset_run, rho_run, live):
    p, result = rho_run
    module = p.module("ueb")
    assert module.mode == "live"
    params = module.parameters()
    assert float(params.loc["rho", "value"]) == 337.0
    for cat in SUBSET:
        control = result.run_dir / "configs/ueb" / cat / "control.dat"
        param = Path(control.read_text().splitlines()[1].strip())
        assert param == result.run_dir / "configs/ueb" / cat / "param.dat"
        lines = param.read_text().splitlines()
        i = next(i for i, ln in enumerate(lines) if ln.startswith("rho:"))
        assert float(lines[i + 1]) == 300.0
        # The original inputs are untouched.
        original = subset.folder / "config/cat_config/ueb" / cat / "param.dat"
        assert "\n337" in original.read_text().replace("\r", "")
    swe = [(subset_run.catchment(c)["SWE_kg_m2"] != result.catchment(c)["SWE_kg_m2"]).sum()
           for c in SUBSET]
    assert max(swe) > 0


def test_config_only_mode_same_results(work, subset, rho_run, tmp_path, monkeypatch):
    """All 33 UEB parameters are in param.dat, so the two modes differ only in where
    parameters() reads values and how validate() checks: the results are the same."""
    from ngen_bmi.project import NotSettable
    monkeypatch.setenv("NGEN_PLUGINS_DIR", str(tmp_path / "plugins"))
    plugin = plugins.install(UEB_SOURCE, build=False, wrapper=False)
    assert plugin.wrapper_class is None
    p = Project.from_run(subset)
    module = p.module("ueb")
    assert module.mode == "config"
    assert str(module.parameters().loc["rho", "value"]) == "337"
    with pytest.raises(NotSettable):
        module.set(rho=300, route="model_params")
    module.set(rho=300)
    assert p.validate() == []
    result = p.run(work / "config-only-run")
    assert_same_outputs(result.run_dir, rho_run[1].run_dir, names=subset_files())


def test_cli_route_same_csvs(work, subset_run, live):
    cli = str(Path(sys.executable).parent / "ngen-bmi")
    out, run_dir = work / "cli", work / "cli-run"
    subprocess.run([cli, "plugin", "prepare", "ueb", "--gpkg", str(GPKG), "--forcing",
                    str(FORCING), "--start", START, "--end", END, "--out", str(out),
                    "--ids", *SUBSET, "--", *EXTRA], check=True)
    subprocess.run([cli, "plugin", "run", str(out), "--run-dir", str(run_dir)], check=True)
    assert_same_outputs(run_dir, subset_run.run_dir, names=subset_files())


@pytest.mark.skipif(LEAN_NGEN is None or not LEAN_NGEN.is_file(),
                    reason="set NGEN_LEAN_BIN to an ngen built without BMI C/Fortran/Python")
def test_lean_ngen_same_csvs(work, subset, subset_run, live):
    """An ngen built without BMI C/Fortran/Python still runs UEB (bmi_c++ is always built in)."""
    result = Project.from_run(subset).run(work / "lean-run", ngen=LEAN_NGEN)
    assert_same_outputs(result.run_dir, subset_run.run_dir, names=subset_files())
