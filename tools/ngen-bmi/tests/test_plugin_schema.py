"""The plugin file (``ngen-plugin.json``) and run file (``ngen-run.json``) schemas."""

import json
from pathlib import Path

import pytest

from ngen_bmi.plugins.schema import (PluginError, RunFile, json_schema, load_plugin_file)

FAKE_DIR = Path(__file__).parent / "plugins" / "fake"
SCHEMA_COPY = Path(__file__).resolve().parents[1] / "ngen_bmi" / "plugins" / "ngen-plugin.schema.json"

MINIMAL = {
    "schema_version": 1,
    "name": "mini",
    "bmi": {"type": "bmi_c++", "model_type_name": "MINI", "library": "/opt/mini/libmini.so"},
}

# The example in the design document, §5.2.
UEB_EXAMPLE = {
    "$schema": "https://.../ngen-plugin.schema.json",
    "schema_version": 1,
    "name": "ueb",
    "description": "Utah Energy Balance snow model",
    "bmi": {
        "type": "bmi_c++",
        "model_type_name": "UEB",
        "aliases": ["bmi_c++_ueb"],
        "library": "${prefix}/lib/libbmiuebcxx.so",
    },
    "build": {
        "command": ["scripts/build_for_ngen.sh"],
        "prefix": "~/.local/ueb",
        "env": {"PREFIX": "${prefix}"},
    },
    "prepare": {
        "python": "3.10",
        "requirements": "ngen_data_prep/requirements.txt",
        "command": ["${python}", "${source}/ngen_data_prep/ueb_ngen_prep.py",
                    "--gpkg", "${gpkg}", "--forcing", "${forcing}",
                    "--ueb-lib", "${library}", "--start", "${start}", "--end", "${end}",
                    "--global", "--tminmax-output", "${out}/forcings_tminmax.nc",
                    ["--ids", "${ids}"]],
    },
    "parameters": {
        "catalog": "ngen_plugin/parameters.json",
        "config_format": {"name": "labeled_lines", "header_lines": 1},
        "config_file": {"line": 2},
    },
    "codec": None,
    "wrapper": {
        "import": "pymt_ueb:UEB",
        "requirement": "pymt_ueb @ git+https://github.com/pkdash/BMI.git@<ref>#subdirectory=UEB/pymt_ueb",
        "build_env": {"UEB_INCLUDE_DIR": "${prefix}/include", "UEB_LIB_DIR": "${prefix}/lib",
                      "UEB_ROOT": "${source}"},
    },
}


def write(tmp_path, data):
    path = tmp_path / "ngen-plugin.json"
    path.write_text(json.dumps(data))
    return path


def with_changes(base, **sections):
    data = json.loads(json.dumps(base))
    data.update(sections)
    return data


def test_minimal_plugin_valid(tmp_path):
    plugin = load_plugin_file(write(tmp_path, MINIMAL))
    assert plugin.name == "mini"
    assert plugin.bmi.aliases == []
    assert plugin.build is None and plugin.prepare is None and plugin.wrapper is None


def test_missing_bmi_names_field(tmp_path):
    data = {k: v for k, v in MINIMAL.items() if k != "bmi"}
    with pytest.raises(PluginError, match="bmi"):
        load_plugin_file(write(tmp_path, data))


def test_unknown_key_rejected(tmp_path):
    data = with_changes(MINIMAL, build={"comand": ["make"], "prefix": "/opt"})
    with pytest.raises(PluginError, match="comand"):
        load_plugin_file(write(tmp_path, data))


def test_unknown_placeholder_rejected(tmp_path):
    data = with_changes(MINIMAL, build={"command": ["make", "${foo}"], "prefix": "/opt"})
    with pytest.raises(PluginError, match=r"\$\{foo\}"):
        load_plugin_file(write(tmp_path, data))


def test_prepare_placeholder_rejected_in_build(tmp_path):
    data = with_changes(MINIMAL, build={"command": ["make", "${gpkg}"], "prefix": "/opt"})
    with pytest.raises(PluginError, match=r"\$\{gpkg\}"):
        load_plugin_file(write(tmp_path, data))


def test_bad_bmi_type_rejected(tmp_path):
    data = with_changes(MINIMAL, bmi=dict(MINIMAL["bmi"], type="bmi_java"))
    with pytest.raises(PluginError, match="type"):
        load_plugin_file(write(tmp_path, data))


def test_bad_name_rejected(tmp_path):
    with pytest.raises(PluginError, match="name"):
        load_plugin_file(write(tmp_path, with_changes(MINIMAL, name="My-Model")))


def test_parameters_needs_format_or_codec(tmp_path):
    data = with_changes(MINIMAL, parameters={"catalog": "parameters.json"})
    with pytest.raises(PluginError, match="config_format"):
        load_plugin_file(write(tmp_path, data))
    data["codec"] = "codec.py:MyCodec"
    assert load_plugin_file(write(tmp_path, data)).codec == "codec.py:MyCodec"


def test_config_file_line_xor_key(tmp_path):
    params = {"catalog": "p.json", "config_format": {"name": "key_value"}}
    for ref in ({"line": 2, "key": "params"}, {}):
        data = with_changes(MINIMAL, parameters=dict(params, config_file=ref))
        with pytest.raises(PluginError, match="config_file"):
            load_plugin_file(write(tmp_path, data))
    for ref in ({"line": 2}, {"key": "params"}):
        data = with_changes(MINIMAL, parameters=dict(params, config_file=ref))
        load_plugin_file(write(tmp_path, data))
    data = with_changes(MINIMAL, parameters=dict(params, config_file={"line": 0}))
    with pytest.raises(PluginError, match="line"):
        load_plugin_file(write(tmp_path, data))


def test_not_json_is_plugin_error(tmp_path):
    path = tmp_path / "ngen-plugin.json"
    path.write_text("{not json")
    with pytest.raises(PluginError, match="ngen-plugin.json"):
        load_plugin_file(path)


def test_run_file_defaults():
    run = RunFile.parse_obj({"schema_version": 1, "realization": "r.json",
                             "catchment_data": "h.gpkg", "nexus_data": "h.gpkg"})
    assert run.catchments == "all"
    assert run.nexus is None


def test_run_file_lists_and_unknown_key():
    run = RunFile.parse_obj({"schema_version": 1, "realization": "r.json",
                             "catchment_data": "h.gpkg", "nexus_data": "h.gpkg",
                             "catchments": ["cat-1"], "nexus": "all"})
    assert run.catchments == ["cat-1"] and run.nexus == "all"
    with pytest.raises(Exception, match="extra"):
        RunFile.parse_obj({"schema_version": 1, "realization": "r.json",
                           "catchment_data": "h.gpkg", "nexus_data": "h.gpkg", "ids": []})


def test_json_schema_has_required():
    schema = json_schema()
    assert {"schema_version", "name", "bmi"} <= set(schema["required"])
    assert "$schema" in schema["properties"]


def test_ueb_example_from_spec_valid(tmp_path):
    plugin = load_plugin_file(write(tmp_path, UEB_EXAMPLE))
    assert plugin.wrapper.import_ == "pymt_ueb:UEB"
    assert plugin.parameters.config_file.line == 2
    assert plugin.prepare.command[-1] == ["--ids", "${ids}"]


def test_fake_fixture_valid():
    assert load_plugin_file(FAKE_DIR / "ngen-plugin.json").name == "fake"


def test_schema_copy_current():
    assert json.loads(SCHEMA_COPY.read_text()) == json_schema()
