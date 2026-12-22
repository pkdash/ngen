"""A small synthetic ngen project on disk: no ngen binary or model library needed."""

import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

CATS = ["cat-1", "cat-2", "cat-3"]

CFE_CONFIG = """\
forcing_file=BMI
soil_params.b=4.05[]
soil_params.satdk=0.00000338[m s-1]
soil_params.smcmax=0.439[m/m]
refkdt=3.0
max_gw_storage=0.0129[m]
gw_storage=0.35[m/m]
giuh_ordinates=0.6,0.4
"""

NOAH_CONFIG = """\
&timing
  dt                 = 3600.0                       ! timestep [seconds]
/

&structure
  isltyp           = 3              ! soil texture class
  nsoil            = {nsoil}              ! number of soil levels
/

&forcing
  ZREF               = 10.0
  rain_snow_thresh   = 1.0                          ! rain-snow temperature threshold
/
"""

PET_CONFIG = "verbose=0\nvegetation_height_m=16.0\nsite_elevation_m=100.0\n"

# The parts of a t-route config that ngen_bmi rewrites per run.
ROUTING_YAML = """\
network_topology_parameters:
  supernetwork_parameters:
    geo_file_path: ./hydrofabric.gpkg
compute_parameters:
  cpu_pool: 1
  restart_parameters:
    start_datetime: "2000-01-01_00:00:00"
  forcing_parameters:
    dt: 300
    qlat_input_folder: ./
    binary_nexus_file_folder: ./
    nts: 1
output_parameters:
  chanobs_output:
    chanobs_output_directory: ./
    chanobs_filepath: Chanobs.nc
  lakeout_output: ./
"""


def _module(name, model_type, init_config, **extra):
    params = {"model_type_name": model_type, "library_file": f"./lib/lib{model_type}.so",
              "init_config": init_config, "main_output_variable": "out",
              "uses_forcing_file": False, **extra}
    return {"name": name, "params": params}


def multi_realization():
    return {
        "global": {
            "formulations": [{
                "name": "bmi_multi",
                "params": {
                    "model_type_name": "bmi_multi_noah_pet_cfe",
                    "init_config": "",
                    "main_output_variable": "Q_OUT",
                    "modules": [
                        _module("bmi_c", "PET", "./pet/{{id}}_pet.txt"),
                        _module("bmi_fortran", "bmi_fortran_noahowp", "./noah/{{id}}.input"),
                        _module("bmi_c", "bmi_c_cfe", "./cfe/{{id}}_cfe.txt",
                                model_params={"refkdt": {"source": "hydrofabric"}}),
                    ],
                },
            }],
            "forcing": {"file_pattern": ".*{{id}}.*.csv", "path": "./forcing/",
                        "provider": "CsvPerFeature"},
        },
        "time": {"start_time": "2015-12-01 00:00:00", "end_time": "2015-12-01 02:00:00",
                 "output_interval": 3600},
        "routing": {"t_route_config_file_with_path": "./routing.yaml"},
    }


def single_realization(init_config):
    real = multi_realization()
    real["global"]["formulations"] = [_module("bmi_c", "bmi_c_cfe", init_config)]
    real.pop("routing")
    return real


def _hydrofabric(root: Path):
    feats = [{"type": "Feature", "id": c, "properties": {}, "geometry": None} for c in CATS]
    (root / "catchments.geojson").write_text(json.dumps({"type": "FeatureCollection",
                                                         "features": feats}))
    nex = [{"type": "Feature", "id": "nex-1", "properties": {}, "geometry": None}]
    (root / "nexus.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": nex}))


@pytest.fixture
def project_dir(tmp_path):
    root = tmp_path / "proj"
    for sub in ("cfe", "noah", "pet", "forcing"):
        (root / sub).mkdir(parents=True)
    for c in CATS:
        (root / "cfe" / f"{c}_cfe.txt").write_text(CFE_CONFIG)
        (root / "noah" / f"{c}.input").write_text(NOAH_CONFIG.format(nsoil=4))
        (root / "pet" / f"{c}_pet.txt").write_text(PET_CONFIG)
    (root / "cfe" / "shared.txt").write_text(CFE_CONFIG)
    (root / "routing.yaml").write_text(ROUTING_YAML)
    _hydrofabric(root)
    (root / "realization.json").write_text(json.dumps(multi_realization(), indent=1))
    return root


@pytest.fixture
def load(project_dir):
    from ngen_bmi import Project

    def _load(realization=None, **kw):
        path = project_dir / "realization.json"
        if realization is not None:
            path = project_dir / "custom_realization.json"
            path.write_text(json.dumps(realization))
        return Project.load(path, catchments=project_dir / "catchments.geojson",
                            nexus=project_dir / "nexus.geojson", root=project_dir, **kw)
    return _load


FAKE_NGEN = textwrap.dedent("""\
    #!{python}
    # Stand-in for ngen: --info flags, then writes outputs to the realization's output_root.
    import json, os, sys
    if sys.argv[1:] == ["--info"]:
        print(os.environ.get("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\\n  NGEN_WITH_BMI_FORTRAN: ON"))
        sys.exit(0)
    real = json.load(open(sys.argv[5]))
    out = real["output_root"]
    print("cwd=" + os.getcwd())
    print(os.environ.get("FAKE_NGEN_LOG", ""))
    for cat in ("cat-1", "cat-2", "cat-3"):
        with open(out + cat + ".csv", "w") as fh:
            fh.write("Time Step,Time,Q_OUT\\n0,2015-12-01 00:00:00,0.5\\n1,2015-12-01 01:00:00,0.25\\n")
    with open(out + "nex-1_output.csv", "w") as fh:
        fh.write("0, 2015-12-01 00:00:00, 1.5\\n1, 2015-12-01 01:00:00, 1.25\\n")
    sys.exit(int(os.environ.get("FAKE_NGEN_EXIT", "0")))
""")


@pytest.fixture
def fake_ngen(tmp_path, monkeypatch):
    from ngen_bmi import runner
    runner.ngen_info.cache_clear()
    path = tmp_path / "bin" / "ngen"
    path.parent.mkdir()
    path.write_text(FAKE_NGEN.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("NGEN_BIN", str(path))
    yield path
    runner.ngen_info.cache_clear()


class FakeModel:
    """Stands in for bmi_setup.Model in validate(): stores what is set."""

    readback_scale = 1.0
    opened = []

    def __init__(self, key, config, workdir=None, **_):
        self.key, self.config, self.workdir = key, Path(config), Path(workdir)
        self.values = {}
        FakeModel.opened.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def set(self, name, value):
        import numpy as np
        self.values[name] = np.atleast_1d(np.asarray(value, dtype="float64")) * self.readback_scale

    def get(self, name):
        import numpy as np
        if name in self.values:
            return self.values[name]
        if name == "max_gw_storage":                    # read from the (rewritten) config
            from bmi_setup import KeyValueConfig
            return np.array([float(KeyValueConfig.read(self.config).get(name))])
        return np.array([0.0])


@pytest.fixture
def fake_model(monkeypatch):
    from ngen_bmi import project
    FakeModel.opened = []
    FakeModel.readback_scale = 1.0
    monkeypatch.setattr(project, "open_model", FakeModel)
    return FakeModel


def read_json(path):
    with open(path) as fh:
        return json.load(fh)


def module_params(block, model_type):
    for form in block["formulations"]:
        mods = form["params"].get("modules")
        for m in (mods if mods is not None else [form]):
            if m["params"]["model_type_name"] == model_type:
                return m["params"]
    raise KeyError(model_type)


os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


# --- Plugins (ngen_bmi.plugins) ---------------------------------------------------------------

FAKE_PLUGIN_DIR = Path(__file__).parent / "plugins" / "fake"


@pytest.fixture(autouse=True)
def _no_user_plugins(tmp_path, monkeypatch):
    """Keep the user's installed plugins out of every test (``plugins_home`` sets its own)."""
    monkeypatch.setenv("NGEN_PLUGINS_DIR", str(tmp_path / "no-plugins"))

# divide -> nexus it drains to
HF_DIVIDES = [("cat-1", "nex-1"), ("cat-2", "nex-2"), ("cat-3", "nex-2")]


def make_gpkg(path: Path, rows=HF_DIVIDES, id_column="divide_id") -> Path:
    """A GeoPackage stand-in: an SQLite file with a ``divides`` table (id and toid)."""
    import sqlite3
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute(f"CREATE TABLE divides ({id_column} TEXT, toid TEXT)")
    con.executemany("INSERT INTO divides VALUES (?, ?)", rows)
    con.commit()
    con.close()
    return path


@pytest.fixture
def plugins_home(tmp_path, monkeypatch):
    """An empty plugins folder (NGEN_PLUGINS_DIR)."""
    home = tmp_path / "plugins-home"
    monkeypatch.setenv("NGEN_PLUGINS_DIR", str(home))
    return home


@pytest.fixture
def fake_repo(tmp_path, monkeypatch):
    """A copy of the fake model repo; its ``fake_wrapper`` module is importable."""
    import shutil
    repo = tmp_path / "fake-src"
    shutil.copytree(FAKE_PLUGIN_DIR, repo)
    monkeypatch.syspath_prepend(str(repo))
    return repo


@pytest.fixture
def hf_gpkg(tmp_path):
    return make_gpkg(tmp_path / "data" / "hf.gpkg")


@pytest.fixture
def installed_fake(plugins_home, fake_repo, fake_ngen, tmp_path):
    from ngen_bmi import plugins
    return plugins.install(fake_repo, prefix=tmp_path / "prefix")


@pytest.fixture
def prepared_fake(installed_fake, hf_gpkg, tmp_path, monkeypatch):
    """A run folder prepared by the fake plugin for cat-1 and cat-2.

    The fake ngen reports NetCDF and SQLite support, which its realization and
    GeoPackage need.
    """
    from ngen_bmi import plugins
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_NETCDF: ON\n"
                                         "  NGEN_WITH_SQLITE: ON")
    from ngen_bmi import runner
    runner.ngen_info.cache_clear()                  # install asked the fake ngen already
    forcing = tmp_path / "data" / "forcing.nc"
    forcing.write_text("")
    return plugins.prepare("fake", gpkg=hf_gpkg, forcing=forcing, start="2010-12-01 00:00:00",
                           end="2010-12-02 00:00:00", out=tmp_path / "run",
                           ids=["cat-1", "cat-2"])


FAKE_LL_DIR = Path(__file__).parent / "plugins" / "fake_ll"


@pytest.fixture
def fake_ll_repo(tmp_path):
    """A copy of the labeled-lines fake model repo (no wrapper: config-only)."""
    import shutil
    repo = tmp_path / "fake-ll-src"
    shutil.copytree(FAKE_LL_DIR, repo)
    return repo


@pytest.fixture
def installed_ll(plugins_home, fake_ll_repo, fake_ngen, tmp_path):
    from ngen_bmi import plugins
    return plugins.install(fake_ll_repo, prefix=tmp_path / "ll-prefix")


def make_ll_run(folder: Path, library: Path, cats=("cat-1", "cat-2"), skip=()) -> "RunSpec":
    """A hand-made run folder for fake_ll: per-catchment control.dat naming its param.dat.

    Catchments in ``skip`` get no files, as in a folder with wrong paths.
    """
    from ngen_bmi.plugins import RunSpec
    folder.mkdir(parents=True, exist_ok=True)
    gpkg = make_gpkg(folder / "hf.gpkg")
    for cat in cats:
        if cat in skip:
            continue
        (folder / "ll" / cat).mkdir(parents=True)
        control = (FAKE_LL_DIR / "control.dat").read_bytes().replace(b"{id}", cat.encode())
        (folder / "ll" / cat / "control.dat").write_bytes(control)
        (folder / "ll" / cat / "param.dat").write_bytes((FAKE_LL_DIR / "param.dat").read_bytes())
    realization = {
        "global": {"formulations": [{"name": "bmi_c++", "params": {
            "model_type_name": "FAKELL", "library_file": str(library),
            "init_config": "./ll/{{id}}/control.dat", "main_output_variable": "swe",
            "uses_forcing_file": False}}],
            "forcing": {"path": "forcing.nc", "provider": "NetCDF"}},
        "time": {"start_time": "2010-12-01 00:00:00", "end_time": "2010-12-02 00:00:00",
                 "output_interval": 3600},
    }
    (folder / "realization.json").write_text(json.dumps(realization, indent=2))
    return RunSpec.from_files(realization=folder / "realization.json", gpkg=gpkg,
                              ids=list(cats), root=folder)


@pytest.fixture
def ll_run(installed_ll, tmp_path, monkeypatch):
    """A fake_ll run folder for cat-1 and cat-2; the fake ngen has NetCDF and SQLite."""
    from ngen_bmi import runner
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_NETCDF: ON\n"
                                         "  NGEN_WITH_SQLITE: ON")
    runner.ngen_info.cache_clear()
    return make_ll_run(tmp_path / "ll-run", installed_ll.library)
