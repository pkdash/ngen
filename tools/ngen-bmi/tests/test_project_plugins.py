"""Project with plugin models: run files, catchment subsets, model sources."""

import dataclasses
import json
import shlex
from pathlib import Path

import numpy as np
import pytest

from ngen_bmi import Project, ValidationError


def _ngen_argv(run_dir):
    """The ngen command line run_ngen wrote at the top of ngen.log."""
    first = (run_dir / "ngen.log").read_text().splitlines()[0]
    assert first.startswith("$ ")
    return shlex.split(first[2:])


# ------------------------------------------------------------------ Project.from_run
def test_from_run_loads_runspec(prepared_fake):
    for run in (prepared_fake, prepared_fake.folder, str(prepared_fake.folder / "ngen-run.json")):
        p = Project.from_run(run)
        assert p.root == prepared_fake.folder
        assert p.hydrofabric.catchments == prepared_fake.folder / "config" / "hf.gpkg"
        assert p.source == prepared_fake.realization
        assert p.catchment_ids() == ["cat-1", "cat-2"]
        assert p.modules() == {"fake": "FAKE"}


# ------------------------------------------------------------------ catchment subsets
def test_run_passes_subset_and_nexuses(prepared_fake, fake_ngen, tmp_path):
    Project.from_run(prepared_fake).run(tmp_path / "exp1")
    argv = _ngen_argv(tmp_path / "exp1")
    assert argv[2] == "cat-1,cat-2" and argv[4] == "nex-1,nex-2"

    # subset= on Project.load: the nexuses are derived from the hydrofabric
    p = Project.load(prepared_fake.realization, hydrofabric=prepared_fake.catchment_data,
                     root=prepared_fake.folder, subset=["cat-2"])
    p.run(tmp_path / "exp2")
    argv = _ngen_argv(tmp_path / "exp2")
    assert argv[2] == "cat-2" and argv[4] == "nex-2"


def test_run_without_subset_passes_all(prepared_fake, fake_ngen, tmp_path):
    p = Project.load(prepared_fake.realization, hydrofabric=prepared_fake.catchment_data,
                     root=prepared_fake.folder)
    # cat-3 was not prepared, so the plugin checks would (rightly) stop this run
    with pytest.raises(ValidationError, match="fake_cat-3.ini"):
        p.run(tmp_path / "exp")
    p.run(tmp_path / "exp", validate=False)
    argv = _ngen_argv(tmp_path / "exp")
    assert argv[2] == "all" and argv[4] == "all"


def test_set_outside_subset_refused(prepared_fake):
    p = Project.from_run(prepared_fake)
    with pytest.raises(KeyError, match="cat-3"):
        p.module("fake").set(scalar=2.0, catchments=["cat-3"])
    p.module("fake").set(scalar=2.0, catchments=["cat-2"])          # inside the subset: fine

    bad = Project.load(prepared_fake.realization, hydrofabric=prepared_fake.catchment_data,
                       root=prepared_fake.folder, subset=["cat-1", "cat-9"])
    with pytest.raises(ValueError, match="cat-9"):
        bad.catchment_ids()


# ------------------------------------------------------------------ model sources
def test_plugin_module_found_by_alias(prepared_fake):
    real = json.loads(prepared_fake.realization.read_text())
    real["global"]["formulations"][0]["params"]["model_type_name"] = "BMI_C++_Fake"
    path = prepared_fake.folder / "alias_realization.json"
    path.write_text(json.dumps(real))
    p = Project.from_run(dataclasses.replace(prepared_fake, realization=path))
    assert p.modules() == {"fake": "BMI_C++_Fake"}
    fake = p.module("fake")
    assert fake.catalog["scalar"].config_key == "scalar"
    assert fake.read_config(prepared_fake.folder / "config" / "fake_cat-1.ini").get("scalar") == "1.5"


def test_plugin_name_clash_raises(installed_fake):
    from ngen_bmi.registry import model_sources
    sources = model_sources(plugins={"fake": installed_fake})
    assert {"cfe", "noah", "fake"} <= set(sources)
    assert sources["fake"].plugin is installed_fake
    assert sources["cfe"].wrapper == "cfe" and sources["cfe"].plugin is None
    with pytest.raises(KeyError, match="cfe"):
        model_sources(plugins={"cfe": dataclasses.replace(installed_fake, name="cfe")})


def test_parallel_run_with_subset_refused(prepared_fake, fake_ngen, tmp_path):
    # partitionGenerator partitions the whole hydrofabric, not the subset
    with pytest.raises(NotImplementedError, match="subset"):
        Project.from_run(prepared_fake).run(tmp_path / "exp", nprocs=2)
    assert not (tmp_path / "exp").exists()


# ------------------------------------------------------------------ config formats, two modes
from conftest import FAKE_LL_DIR, make_ll_run  # noqa: E402
from ngen_bmi import NotSettable  # noqa: E402
from ngen_bmi.plugins import PluginWarning  # noqa: E402


def test_config_only_parameters_from_file(ll_run):
    p = Project.from_run(ll_run)
    assert p.module_modes() == {"fake_ll": "config"}
    ll = p.module("fake_ll")
    assert ll.mode == "config"
    df = ll.parameters()
    assert df.loc["rho", "value"] == "337" and df.loc["rho", "units"] == "kg m-3"
    assert df.loc["as", "value"] == "0.25" and df.loc["lambda", "value"] == "0.857143"
    assert df.loc["rho", "route"] == "init_config" and df.loc["swe", "route"] is None
    assert df.loc["rho", "note"] == "snow density"


def test_module_set_keyword_named_param(ll_run, tmp_path):
    p = Project.from_run(ll_run)
    p.module("fake_ll").set(**{"lambda": 0.1, "as": 0.3})
    run_dir = p.write(tmp_path / "exp")
    real = json.loads(run_dir.read_text())
    template = real["global"]["formulations"][0]["params"]["init_config"]
    for cat in ("cat-1", "cat-2"):
        control = Path(template.replace("{{id}}", cat))
        lines = control.read_bytes().decode().split("\r\n")
        param = Path(lines[1])
        assert param.parent == control.parent and param.name == "param.dat"
        text = param.read_bytes().decode()
        assert "\r\n0.1\r\n" in text and "\r\n0.3   \r\n" in text and "\r\n337 \r\n" in text
        assert not text.endswith("\n")
    # the inputs are untouched
    assert (ll_run.folder / "ll" / "cat-1" / "param.dat").read_bytes() == \
        (FAKE_LL_DIR / "param.dat").read_bytes()


def test_config_only_set_writes_copy_and_validates(ll_run, tmp_path):
    p = Project.from_run(ll_run)
    p.module("fake_ll").set(rho=300, catchments=["cat-2"])
    p.module("fake_ll").set(**{"lambda": 0.5})
    notes = p.validate()
    assert all("fake_ll" in n for n in notes)
    p.write(tmp_path / "exp")
    from bmi_setup import LabeledLinesConfig
    got = {}
    for control in (tmp_path / "exp" / "configs" / "fake_ll").rglob("control.dat"):
        param = Path(control.read_bytes().decode().split("\r\n")[1])
        cfg = LabeledLinesConfig.read(param, header_lines=1)
        got[control.parent.name] = (cfg.get("rho"), cfg.get("lambda"))
    assert got == {"cat-1": ("337", "0.5"), "cat-2": ("300.0", "0.5")}       # rho is float64


def test_config_only_validate_catches_a_lost_edit(ll_run, monkeypatch):
    from bmi_setup import LabeledLinesConfig
    p = Project.from_run(ll_run)
    p.module("fake_ll").set(rho=300)
    monkeypatch.setattr(LabeledLinesConfig, "set", lambda self, key, value: None)
    with pytest.raises(ValidationError, match="rho"):
        p.validate()


def test_config_only_refuses_bmi_only_param(ll_run):
    ll = Project.from_run(ll_run).module("fake_ll")
    with pytest.raises(NotSettable, match="wrapper"):
        ll.set(swe=0.2)
    with pytest.raises(NotSettable, match="wrapper"):
        ll.set(rho=300, route="model_params")


def test_validate_reports_missing_init_config(installed_ll, fake_ngen, tmp_path):
    run = make_ll_run(tmp_path / "hand-made", installed_ll.library, skip=("cat-2",))
    p = Project.from_run(run)
    with pytest.raises(ValidationError, match="init_config not found"):
        p.validate()
    with pytest.raises(ValidationError, match=r"ll/cat-2/control\.dat"):
        p.run(tmp_path / "exp")
    assert not (tmp_path / "exp" / "ngen.log").exists()             # ngen never started


def test_check_opens_parameter_file_with_codec(installed_ll, ll_run):
    from ngen_bmi import plugins
    assert plugins.check(installed_ll, ll_run) == []
    param = ll_run.folder / "ll" / "cat-1" / "param.dat"
    param.write_bytes(param.read_bytes().replace(b"lambda:", b"lamda:"))
    problems = plugins.check(installed_ll, ll_run)
    assert len(problems) == 1 and "lambda" in problems[0] and str(param) in problems[0]


def test_check_opens_every_catchments_parameter_file(installed_ll, ll_run):
    """UEB reads param.dat by position, so a key missing in any catchment's file shifts every
    later value: the check reads each distinct parameter file, not only the first."""
    from ngen_bmi import plugins
    param = ll_run.folder / "ll" / "cat-2" / "param.dat"
    param.write_bytes(param.read_bytes().replace(b"lambda:", b"lamda:"))
    problems = plugins.check(installed_ll, ll_run)
    assert len(problems) == 1 and "lambda" in problems[0] and str(param) in problems[0]
    first = ll_run.folder / "ll" / "cat-1" / "param.dat"
    first.write_bytes(first.read_bytes().replace(b"rho:", b"roh:"))
    problems = plugins.check(installed_ll, ll_run)
    assert len(problems) == 1 and "2 parameter file(s)" in problems[0]
    assert str(param) in problems[0] and str(first) in problems[0]


def test_live_mode_uses_wrapper(prepared_fake, tmp_path):
    p = Project.from_run(prepared_fake)
    assert p.module_modes() == {"fake": "live"}
    fake = p.module("fake")
    assert fake.mode == "live"
    df = fake.parameters()                       # read live from fake_wrapper.FakeBmi
    assert float(np.asarray(df.loc["scalar", "value"])) == 1.5
    fake.set(scalar=2.5)
    p.validate()                                 # the wrapper reads 2.5 back from the copy
    fake.set(scalar=4.0, route="model_params")
    p.validate()


def test_broken_wrapper_falls_back_to_config_only(installed_fake, prepared_fake, fake_repo,
                                                   monkeypatch):
    import sys
    (fake_repo / "fake_wrapper.py").write_text("raise ImportError('built against an older model')\n")
    monkeypatch.delitem(sys.modules, "fake_wrapper", raising=False)
    with pytest.warns(PluginWarning, match="fake_wrapper"):
        p = Project.from_run(prepared_fake)
        assert p.module_modes() == {"fake": "config"}
    fake = p.module("fake")
    assert fake.parameters().loc["scalar", "value"] == "1.5"
    fake.set(scalar=2.5)
    p.validate()


def test_plugin_codec_file_loaded(plugins_home, fake_ll_repo, fake_ngen, tmp_path, monkeypatch):
    from ngen_bmi import plugins, runner
    (fake_ll_repo / "my_codec.py").write_text(
        "from bmi_setup import LabeledLinesConfig\n\n\n"
        "class MyCodec(LabeledLinesConfig):\n"
        "    @classmethod\n"
        "    def read(cls, path):\n"
        "        return super().read(path, header_lines=1)\n")
    data = json.loads((fake_ll_repo / "ngen-plugin.json").read_text())
    del data["parameters"]["config_format"]
    data["codec"] = "my_codec.py:MyCodec"
    (fake_ll_repo / "ngen-plugin.json").write_text(json.dumps(data))
    plugin = plugins.install(fake_ll_repo, prefix=tmp_path / "ll-prefix")
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_NETCDF: ON\n"
                                         "  NGEN_WITH_SQLITE: ON")
    runner.ngen_info.cache_clear()
    run = make_ll_run(tmp_path / "run", plugin.library)
    ll = Project.from_run(run).module("fake_ll")
    cfg = ll.read_config(run.folder / "ll" / "cat-1" / "control.dat")
    assert type(cfg.inner).__name__ == "MyCodec" and cfg.get("rho") == "337"
    ll.set(rho=310)
    ll.project.validate()


def test_spec_minimal_codec_without_contains(plugins_home, fake_ll_repo, fake_ngen, tmp_path,
                                             monkeypatch):
    """A codec with only the spec's methods (read, keys, get, set, write, write_copy) works."""
    from ngen_bmi import plugins, runner
    (fake_ll_repo / "min_codec.py").write_text(
        "from bmi_setup import LabeledLinesConfig\n\n\n"
        "class MinCodec:\n"
        "    def __init__(self, inner):\n"
        "        self._c = inner\n\n"
        "    @classmethod\n"
        "    def read(cls, path):\n"
        "        return cls(LabeledLinesConfig.read(path, header_lines=1))\n\n"
        "    def keys(self):\n"
        "        return self._c.keys()\n\n"
        "    def get(self, key):\n"
        "        return self._c.get(key)\n\n"
        "    def set(self, key, value):\n"
        "        self._c.set(key, value)\n\n"
        "    def write(self, path=None):\n"
        "        return self._c.write(path)\n\n"
        "    def write_copy(self, dest, root=None):\n"
        "        return self._c.write_copy(dest, root)\n")
    data = json.loads((fake_ll_repo / "ngen-plugin.json").read_text())
    del data["parameters"]["config_format"]
    data["codec"] = "min_codec.py:MinCodec"
    (fake_ll_repo / "ngen-plugin.json").write_text(json.dumps(data))
    plugin = plugins.install(fake_ll_repo, prefix=tmp_path / "ll-prefix")
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_NETCDF: ON\n"
                                         "  NGEN_WITH_SQLITE: ON")
    runner.ngen_info.cache_clear()
    run = make_ll_run(tmp_path / "run", plugin.library)
    assert plugins.check(plugin, run) == []
    p = Project.from_run(run)
    ll = p.module("fake_ll")
    assert ll.parameters().loc["rho", "value"] == "337"
    ll.set(rho=310)
    p.validate()


def test_validate_without_subset_reads_no_nexuses(installed_ll, ll_run, monkeypatch):
    """Without a subset the plugin checks run on every catchment; no toid lookup is needed."""
    from ngen_bmi.plugins import runspec

    def boom(*a, **k):
        raise AssertionError("nexus_ids called")
    full = make_ll_run(ll_run.folder.parent / "full", installed_ll.library,
                       cats=("cat-1", "cat-2", "cat-3"))
    monkeypatch.setattr(runspec, "nexus_ids", boom)
    p = Project.load(full.realization, hydrofabric=full.catchment_data, root=full.folder)
    assert p.plugin_problems() == []
