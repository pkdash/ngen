"""Installing, listing, removing, checking and preparing plugins (the fake plugin)."""

import json
import os
import shutil
import sys
import time
import warnings

import pytest

from ngen_bmi import plugins
from ngen_bmi.plugins import PluginError, PluginWarning


def edit_plugin_file(folder, **changes):
    path = folder / "ngen-plugin.json"
    data = json.loads(path.read_text())
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    path.write_text(json.dumps(data))
    return path


def test_install_builds_and_registers(plugins_home, fake_repo, fake_ngen, tmp_path):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        plugin = plugins.install(fake_repo, prefix=tmp_path / "prefix")
    folder = plugins_home / "fake"
    assert plugin.folder == folder
    for name in ("ngen-plugin.json", "parameters.json", "install.json", "install.log"):
        assert (folder / name).is_file(), name
    assert plugin.library == tmp_path / "prefix" / "lib" / "libfake.so"
    assert plugin.library.is_file()
    assert plugin.source == fake_repo and plugin.prefix == tmp_path / "prefix"
    assert plugin.wrapper_class == "fake_wrapper:FakeBmi"
    assert plugin.catalog_path() == folder / "parameters.json"
    assert plugin.match_names() == {"fake", "bmi_c++_fake"}
    record = json.loads((folder / "install.json").read_text())
    assert record["library"] == str(plugin.library) and record["installed_at"]
    assert "built" in (folder / "install.log").read_text()
    assert set(plugins.installed()) == {"fake"}
    assert plugins.get("fake").library == plugin.library


def test_install_accepts_plugin_file_path(plugins_home, fake_repo, fake_ngen, tmp_path):
    plugin = plugins.install(fake_repo / "ngen-plugin.json", prefix=tmp_path / "prefix")
    assert plugin.source == fake_repo


def test_install_uses_default_prefix(plugins_home, fake_repo, fake_ngen, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    plugin = plugins.install(fake_repo)
    assert plugin.prefix == tmp_path / "home" / ".local" / "fake"
    assert plugin.library.is_file()


def test_install_refuses_builtin_name(plugins_home, fake_repo, fake_ngen):
    edit_plugin_file(fake_repo, name="cfe")
    with pytest.raises(PluginError, match="cfe"):
        plugins.install(fake_repo)
    assert not (plugins_home / "cfe").exists()


def test_install_bmi_fortran_needs_flag(plugins_home, fake_repo, fake_ngen, monkeypatch, tmp_path):
    data = json.loads((fake_repo / "ngen-plugin.json").read_text())
    edit_plugin_file(fake_repo, bmi=dict(data["bmi"], type="bmi_fortran"))
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_BMI_FORTRAN: OFF")
    with pytest.raises(PluginError, match="NGEN_WITH_BMI_FORTRAN"):
        plugins.install(fake_repo, prefix=tmp_path / "prefix")
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_FORTRAN: ON")
    from ngen_bmi import runner
    runner.ngen_info.cache_clear()
    plugins.install(fake_repo, prefix=tmp_path / "prefix")


def test_install_warns_without_ngen(plugins_home, fake_repo, monkeypatch, tmp_path):
    monkeypatch.setenv("NGEN_BIN", str(tmp_path / "no-ngen-here"))
    with pytest.warns(PluginWarning, match="ngen"):
        plugin = plugins.install(fake_repo, prefix=tmp_path / "prefix")
    assert plugin.library.is_file()


def test_install_build_failure_raises_with_log(plugins_home, fake_repo, fake_ngen, monkeypatch,
                                               tmp_path):
    monkeypatch.setenv("FAKE_BUILD_FAIL", "1")
    with pytest.raises(PluginError) as info:
        plugins.install(fake_repo, prefix=tmp_path / "prefix")
    msg = str(info.value)
    assert "install.log" in msg and "the fake build failed" in msg
    with pytest.warns(PluginWarning, match="failed install"):
        assert "fake" not in plugins.installed()


def test_install_no_build_needs_library(plugins_home, fake_repo, fake_ngen, tmp_path):
    with pytest.raises(PluginError, match="libfake.so"):
        plugins.install(fake_repo, prefix=tmp_path / "prefix", build=False)


def test_install_user_written_plugin_with_source(plugins_home, fake_repo, fake_ngen, tmp_path):
    mine = tmp_path / "my-plugin"
    mine.mkdir()
    (fake_repo / "ngen-plugin.json").rename(mine / "ngen-plugin.json")
    shutil.copy(fake_repo / "parameters.json", mine / "parameters.json")
    (fake_repo / "parameters.json").unlink()   # the catalog is taken from the plugin file folder
    plugin = plugins.install(mine / "ngen-plugin.json", source=fake_repo, prefix=tmp_path / "p")
    assert plugin.source == fake_repo
    assert (plugin.folder / "parameters.json").is_file()
    assert plugin.library.is_file()


def test_install_missing_catalog_fails(plugins_home, fake_repo, fake_ngen, tmp_path):
    (fake_repo / "parameters.json").unlink()
    with pytest.raises(PluginError, match="parameters.json"):
        plugins.install(fake_repo, prefix=tmp_path / "prefix")


def test_wrapper_import_failure_warns(plugins_home, fake_repo, fake_ngen, tmp_path):
    edit_plugin_file(fake_repo, wrapper={"import": "nope:X"})
    with pytest.warns(PluginWarning, match="nope"):
        plugin = plugins.install(fake_repo, prefix=tmp_path / "prefix")
    assert plugin.wrapper_class is None
    assert plugins.get("fake").wrapper_class is None


def test_wrapper_false_skips_wrapper(plugins_home, fake_repo, fake_ngen, tmp_path):
    plugin = plugins.install(fake_repo, prefix=tmp_path / "prefix", wrapper=False)
    assert plugin.wrapper_class is None


def test_install_library_prefix_without_build(plugins_home, fake_repo, fake_ngen, tmp_path):
    edit_plugin_file(fake_repo, build=None)
    with pytest.raises(PluginError, match="prefix"):
        plugins.install(fake_repo)
    lib = tmp_path / "pre" / "lib" / "libfake.so"
    lib.parent.mkdir(parents=True)
    lib.write_text("x")
    plugin = plugins.install(fake_repo, prefix=tmp_path / "pre")
    assert plugin.library == lib


def test_reinstall_replaces_record(installed_fake, fake_repo, tmp_path):
    plugin = plugins.install(fake_repo, prefix=tmp_path / "prefix2")
    assert plugins.get("fake").prefix == tmp_path / "prefix2" == plugin.prefix


def test_installed_skips_invalid_folder(installed_fake, plugins_home):
    (plugins_home / "junk").mkdir()
    (plugins_home / "junk" / "ngen-plugin.json").write_text("{bad")
    with pytest.warns(PluginWarning, match="junk"):
        found = plugins.installed()
    assert set(found) == {"fake"}


def test_installed_empty_without_folder(plugins_home):
    assert plugins.installed() == {}


def test_get_unknown_names_installed(installed_fake):
    with pytest.raises(PluginError, match="fake"):
        plugins.get("nothere")


def test_remove(installed_fake, plugins_home, tmp_path):
    plugins.remove("fake")
    assert not (plugins_home / "fake").exists()
    assert (tmp_path / "prefix" / "lib" / "libfake.so").is_file()   # library is kept
    with pytest.raises(PluginError):
        plugins.remove("fake")


def test_schema_is_json_schema():
    assert plugins.schema()["title"] == "PluginFile"


def test_plugins_dir_default(monkeypatch, tmp_path):
    monkeypatch.delenv("NGEN_PLUGINS_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert plugins.plugins_dir() == tmp_path / "xdg" / "ngen" / "plugins"
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    assert plugins.plugins_dir() == tmp_path / "h" / ".local" / "share" / "ngen" / "plugins"


# --- prepare -------------------------------------------------------------------------------------

def test_prepare_writes_runspec(prepared_fake, tmp_path, installed_fake):
    run = prepared_fake
    assert run.folder == tmp_path / "run"
    assert run.catchments == ["cat-1", "cat-2"]
    assert run.nexus == ["nex-1", "nex-2"]
    assert run.realization == tmp_path / "run" / "realization.json"
    assert run.catchment_data == run.nexus_data == tmp_path / "run" / "config" / "hf.gpkg"
    args = json.loads((tmp_path / "run" / "prep-args.json").read_text())
    assert args["cwd"] == str(tmp_path / "run")
    assert args["args"]["library"] == str(installed_fake.library)
    assert (tmp_path / "run" / "prepare.log").is_file()


def test_prepare_without_ids_is_all(installed_fake, hf_gpkg, tmp_path):
    run = plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b",
                          out=tmp_path / "run")
    assert run.catchments is None and run.nexus is None
    args = json.loads((tmp_path / "run" / "prep-args.json").read_text())
    assert args["args"]["ids"] is None


def test_prepare_rejects_stale_run_file(installed_fake, hf_gpkg, tmp_path):
    out = tmp_path / "run"
    out.mkdir()
    (out / "ngen-run.json").write_text(json.dumps({
        "schema_version": 1, "realization": "old.json", "catchment_data": "x.gpkg",
        "nexus_data": "x.gpkg"}))
    old = time.time() - 3600
    os.utime(out / "ngen-run.json", (old, old))
    with pytest.raises(PluginError, match="ngen-run.json"):
        plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b", out=out,
                        extra=["--no-run-file"])


def test_prepare_command_failure_names_log(installed_fake, hf_gpkg, tmp_path):
    with pytest.raises(PluginError, match="prepare.log"):
        plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b",
                        out=tmp_path / "run", extra=["--fail"])


def test_prepare_passes_extra_args(installed_fake, hf_gpkg, tmp_path):
    plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b",
                    out=tmp_path / "run", extra=["--synthetic", "a b"])
    args = json.loads((tmp_path / "run" / "prep-args.json").read_text())
    assert args["extra"] == ["--synthetic", "a b"]


def test_prepare_resolves_relative_paths(installed_fake, hf_gpkg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path / "data")
    run = plugins.prepare("fake", gpkg="hf.gpkg", forcing="hf.gpkg", start="a", end="b",
                          out="../My Run", ids="cat-3")
    assert run.folder == tmp_path / "My Run"
    assert run.catchments == ["cat-3"] and run.nexus == ["nex-2"]
    args = json.loads((tmp_path / "My Run" / "prep-args.json").read_text())
    assert args["args"]["gpkg"] == str(hf_gpkg)
    assert args["args"]["out"] == str(tmp_path / "My Run")


def test_prepare_needs_prepare_section(installed_fake, fake_repo, hf_gpkg, tmp_path):
    edit_plugin_file(fake_repo, prepare=None)
    plugins.install(fake_repo, prefix=tmp_path / "prefix")
    with pytest.raises(PluginError, match="prepare"):
        plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b",
                        out=tmp_path / "run")


# --- check ---------------------------------------------------------------------------------------

def test_check_clean_run_has_no_problems(installed_fake, prepared_fake):
    assert plugins.check("fake", prepared_fake) == []
    assert plugins.check(installed_fake) == []


def test_check_reports_missing_init_config_and_library(installed_fake, prepared_fake):
    (prepared_fake.folder / "config" / "fake_cat-2.ini").unlink()
    installed_fake.library.unlink()
    problems = plugins.check(installed_fake, prepared_fake)
    text = "\n".join(problems)
    assert "init_config" in text and "fake_cat-2.ini" in text
    assert "library" in text and "libfake.so" in text
    assert "fake_cat-1.ini" not in text


def test_check_reports_realization_without_plugin_module(installed_fake, prepared_fake):
    real = prepared_fake.realization
    data = json.loads(real.read_text())
    data["global"]["formulations"][0]["params"]["model_type_name"] = "OTHER"
    real.write_text(json.dumps(data))
    problems = plugins.check(installed_fake, prepared_fake)
    assert any("FAKE" in p for p in problems)


def test_check_plugin_file_path_reports_schema_error(tmp_path):
    bad = tmp_path / "ngen-plugin.json"
    bad.write_text(json.dumps({"schema_version": 1, "name": "x"}))
    problems = plugins.check(bad)
    assert len(problems) == 1 and "bmi" in problems[0]


def test_check_uninstalled_repo(fake_repo, fake_ngen, plugins_home):
    problems = plugins.check(fake_repo)
    assert any("libfake.so" in p for p in problems)   # not built yet


def test_install_rejects_paths_outside_plugin_file_folder(plugins_home, fake_repo, fake_ngen,
                                                          tmp_path):
    (tmp_path / "outside.json").write_text((fake_repo / "parameters.json").read_text())
    edit_plugin_file(fake_repo, parameters={"catalog": "../outside.json",
                                            "config_format": {"name": "key_value"}})
    with pytest.raises(PluginError, match="outside.json"):
        plugins.install(fake_repo, prefix=tmp_path / "prefix")
    assert not (plugins_home / "outside.json").exists()


# --- review fixes --------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["", ".", "..", "../x", "fake/..", "Fake"])
def test_remove_and_get_reject_bad_names(installed_fake, plugins_home, name):
    with pytest.raises(PluginError, match="name"):
        plugins.remove(name)
    with pytest.raises(PluginError, match="name"):
        plugins.get(name)
    assert (plugins_home / "fake" / "install.json").is_file()


def test_prepare_fresh_run_file_with_lagging_clock(installed_fake, hf_gpkg, tmp_path, monkeypatch):
    # NFS homes: the server's mtime can be behind the kernel clock.
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 120)
    run = plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b",
                          out=tmp_path / "run")
    assert run.folder == tmp_path / "run"


def test_check_name_wins_over_same_named_folder(installed_fake, tmp_path, monkeypatch):
    (tmp_path / "cwd" / "fake").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "cwd")
    assert plugins.check("fake") == []


def test_wrapper_build_env_without_value_warns(plugins_home, fake_repo, fake_ngen, tmp_path):
    lib = tmp_path / "lib" / "libfake.so"
    lib.parent.mkdir()
    lib.write_text("x")
    data = json.loads((fake_repo / "ngen-plugin.json").read_text())
    edit_plugin_file(fake_repo, build=None, bmi=dict(data["bmi"], library=str(lib)),
                     wrapper={"import": "fake_wrapper:FakeBmi", "requirement": "fake-wrapper",
                              "build_env": {"X": "${prefix}/include"}})
    with pytest.warns(PluginWarning, match="prefix"):
        plugin = plugins.install(fake_repo)
    assert plugin.wrapper_class is None


def test_prep_env_rebuilt_when_python_changes(installed_fake, hf_gpkg, tmp_path):
    folder = installed_fake.folder
    def set_python(version):
        data = json.loads((folder / "ngen-plugin.json").read_text())
        data["prepare"]["python"] = version
        (folder / "ngen-plugin.json").write_text(json.dumps(data))
    set_python("3.0")
    plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b", out=tmp_path / "r1")
    marker = folder / "venv" / ".ngen-ready"
    first = marker.stat().st_ino, marker.read_text()
    set_python("3.1")
    plugins.prepare("fake", gpkg=hf_gpkg, forcing=hf_gpkg, start="a", end="b", out=tmp_path / "r2")
    assert (marker.stat().st_ino, marker.read_text()) != first


def test_wrapper_rebuilt_on_reinstall(plugins_home, fake_repo, fake_ngen, tmp_path, monkeypatch):
    """pip treats an installed wrapper as satisfied, so a reinstall (after the model was rebuilt)
    would keep a wrapper compiled against the old library: it is force-reinstalled, without
    pip's wheel cache, and then its dependencies are installed as usual."""
    from ngen_bmi.plugins import registry
    req = "fake-wrapper @ file:///nowhere/fake-wrapper"
    edit_plugin_file(fake_repo, wrapper={"import": "fake_wrapper:FakeBmi", "requirement": req})
    real = registry.run_streaming
    pip_calls = []

    def record(cmd, **kw):
        if cmd[1:3] == ["-m", "pip"]:
            pip_calls.append(cmd[3:])
            return None
        return real(cmd, **kw)

    monkeypatch.setattr(registry, "run_streaming", record)
    plugins.install(fake_repo, prefix=tmp_path / "prefix")
    assert pip_calls == [["install", "--force-reinstall", "--no-deps", "--no-cache-dir", req],
                         ["install", req]]
