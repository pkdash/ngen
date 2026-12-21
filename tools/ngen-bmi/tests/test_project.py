"""Project: module lookup, routes, and what write() puts on disk (no native code)."""

import dataclasses
import json

import numpy as np
import pytest
from bmi_setup import Parameter, load_catalog

from conftest import CATS, CFE_CONFIG, NOAH_CONFIG, module_params, read_json, single_realization
from ngen_bmi import (INIT_CONFIG, MODEL_PARAMS, NotSettable, ValidationError,
                      ValidationWarning, choose_route)
from ngen_bmi.project import _normalize
from ngen_bmi.registry import keys_for_model_type, load_registry


# ------------------------------------------------------------------ registry and lookup
def test_registry_links_the_cataloged_models_to_bmi_setup():
    keys = ("cfe", "noah", "pet", "topmodel", "smp", "sft", "lasam")
    reg = load_registry()
    assert {k: reg[k].get("bmi_setup_key") for k in keys} == {k: k for k in keys}
    assert keys_for_model_type("PET", reg) == ["pet"]          # case-insensitive
    assert keys_for_model_type("bmi_smp", reg) == ["smp"]
    assert keys_for_model_type("bmi_sft", reg) == ["sft"]
    assert keys_for_model_type("CASAM", reg) == ["lasam"]          # NGIAB's model_type_name
    assert keys_for_model_type("bmi_c++_sloth", reg) == []


def test_module_lookup(load):
    p = load()
    assert p.modules() == {"pet": "PET", "noah": "bmi_fortran_noahowp", "cfe": "bmi_c_cfe"}
    cfe = p.module("cfe")
    assert cfe.ref.location == ("formulations", 0, "params", "modules", 2, "params")
    with pytest.raises(KeyError, match="no module for 'topmodel'"):
        p.module("topmodel")


def test_duplicate_module_is_an_error(load, project_dir):
    real = json.loads((project_dir / "realization.json").read_text())
    mods = real["global"]["formulations"][0]["params"]["modules"]
    mods.append(json.loads(json.dumps(mods[2])))
    with pytest.raises(KeyError, match="matches 2 modules"):
        load(real).module("cfe")


def test_registry_entry_without_bmi_setup_key(load):
    reg = load_registry()
    del reg["cfe"]["bmi_setup_key"]
    with pytest.raises(KeyError, match="no bmi_setup_key"):
        load(registry=reg).module("cfe")


def test_existing_catchment_overrides_are_refused(load, project_dir):
    real = json.loads((project_dir / "realization.json").read_text())
    real["catchments"] = {"cat-1": real["global"]}
    with pytest.raises(NotImplementedError):
        load(real)


def test_paths_are_made_absolute(load, project_dir):
    p = load()
    g = p.realization["global"]
    assert module_params(g, "bmi_c_cfe")["init_config"] == str(project_dir / "cfe/{{id}}_cfe.txt")
    assert module_params(g, "PET")["library_file"] == str(project_dir / "lib/libPET.so")
    assert g["formulations"][0]["params"]["init_config"] == ""
    assert g["forcing"]["path"] == str(project_dir / "forcing")
    assert p.realization["routing"]["t_route_config_file_with_path"] == str(project_dir / "routing.yaml")


def test_catchment_ids_from_geojson_and_gpkg(load):
    from ngen_bmi import Hydrofabric
    from ngen_bmi.registry import REPO_ROOT
    assert load().catchment_ids() == CATS
    gpkg = REPO_ROOT / "data/gauge_01073000/gauge_01073000.gpkg"
    if gpkg.is_file():
        assert sorted(Hydrofabric.from_args(gpkg).catchment_ids()) == \
            ["cat-11223", "cat-11224", "cat-11371", "cat-11410", "cat-11509"]
    with pytest.raises(ValueError):
        Hydrofabric.from_args(gpkg, catchments=gpkg)


# ------------------------------------------------------------------ routes and values
@pytest.mark.parametrize("model,name,route", [
    ("cfe", "satdk", INIT_CONFIG),             # equivalent: a config key wins
    ("cfe", "Klf", INIT_CONFIG),               # unexercised
    ("cfe", "max_gw_storage", INIT_CONFIG),    # differs, has a config key
    ("cfe", "giuh_ordinates", INIT_CONFIG),    # config only
    ("noah", "AXAJ", MODEL_PARAMS),            # untested
    ("pet", "vegetation_height_m", INIT_CONFIG),
])
def test_default_route_from_catalog(model, name, route):
    assert choose_route(load_catalog(model)[name]) == route


def test_forced_routes():
    cfe, pet, noah = load_catalog("cfe"), load_catalog("pet"), load_catalog("noah")
    assert choose_route(cfe["satdk"], INIT_CONFIG) == INIT_CONFIG
    assert choose_route(cfe["max_gw_storage"], MODEL_PARAMS) == MODEL_PARAMS
    with pytest.raises(NotSettable, match="not a BMI variable"):
        choose_route(pet["vegetation_height_m"], MODEL_PARAMS)
    with pytest.raises(NotSettable, match="no config key"):
        choose_route(noah["SMCMAX"], INIT_CONFIG)
    with pytest.raises(NotSettable, match="differ"):
        choose_route(Parameter("x", "differs", "float64"))
    with pytest.raises(ValueError):
        choose_route(cfe["satdk"], "somewhere")


def test_normalize_values():
    f = Parameter("f", "equivalent", "float64")
    i = Parameter("i", "equivalent", "int32")
    v3 = Parameter("v", "equivalent", "float32", length=3)
    assert _normalize(f, np.float32(0.5)) == 0.5 and type(_normalize(f, 2)) is float
    assert _normalize(i, 3.0) == 3 and type(_normalize(i, 3.0)) is int
    assert _normalize(v3, (1, 2, 3)) == [1.0, 2.0, 3.0]
    with pytest.raises(TypeError, match="integer"):
        _normalize(i, 1.5)
    with pytest.raises(ValueError, match="3 element"):
        _normalize(v3, [1, 2])
    with pytest.raises(ValueError, match="finite"):
        _normalize(f, float("nan"))
    for bad in ("1.0", True, [[1.0]]):
        with pytest.raises(TypeError):
            _normalize(f, bad)


def test_set_checks_names_and_catchments(load):
    cfe = load().module("cfe")
    with pytest.raises(KeyError, match="no parameter 'nope'"):
        cfe.set(nope=1.0)
    with pytest.raises(KeyError, match="cat-9"):
        cfe.set(satdk=1e-5, catchments=["cat-9"])
    with pytest.raises(NotSettable):
        load().module("pet").set(vegetation_height_m=3.0, route=MODEL_PARAMS)
    assert [c.route for c in cfe.set(satdk=1e-5, max_gw_storage=0.02).changes] == \
        [INIT_CONFIG, INIT_CONFIG]


def test_key_missing_from_the_config(load):
    """K_lf is not in the test config: a BMI parameter falls back to model_params."""
    p = load()
    cfe = p.module("cfe")
    assert cfe.route("Klf") == MODEL_PARAMS
    with pytest.raises(NotSettable, match="no 'soil_storage' line"):
        cfe.set(soil_storage=0.5)                         # config only: nowhere to go
    cfe.catalog.parameters["Klf"] = dataclasses.replace(cfe.catalog["Klf"], config_default=0.01)
    assert cfe.route("Klf") == INIT_CONFIG               # the model reads it with a default


# ------------------------------------------------------------------ write()
def test_global_model_params(load, tmp_path, project_dir):
    p = load()
    p.module("cfe").set(satdk=2e-5, b=8, route=MODEL_PARAMS)
    p.module("noah").set(SMCMAX=0.4, BEXP=[7.0, 7.0, 6.0, 6.0])     # no config key
    real = read_json(p.write(tmp_path / "run"))
    g = real["global"]
    assert module_params(g, "bmi_c_cfe")["model_params"] == \
        {"refkdt": {"source": "hydrofabric"}, "satdk": 2e-5, "b": 8.0}     # hydrofabric kept
    assert module_params(g, "bmi_fortran_noahowp")["model_params"] == \
        {"SMCMAX": [0.4] * 4, "BEXP": [7.0, 7.0, 6.0, 6.0]}                # nsoil from the config
    assert module_params(g, "bmi_c_cfe")["init_config"] == str(project_dir / "cfe/{{id}}_cfe.txt")
    assert "catchments" not in real
    assert real["output_root"] == str(tmp_path / "run") + "/"
    assert "routing" in real
    assert "routing" not in read_json(p.write(tmp_path / "run2", drop_routing=True))
    assert json.loads((tmp_path / "run/changes.json").read_text())[0]["name"] == "satdk"


def test_layer_count_must_agree_across_catchments(load, project_dir, tmp_path):
    (project_dir / "noah/cat-2.input").write_text(NOAH_CONFIG.format(nsoil=3))
    p = load()
    p.module("noah").set(SMCMAX=0.4)
    with pytest.raises(ValueError, match="differs between catchments"):
        p.write(tmp_path / "run")
    p.clear_changes()
    p.module("noah").set(SMCMAX=0.4, catchments=["cat-2"])
    real = read_json(p.write(tmp_path / "run"))
    assert module_params(real["catchments"]["cat-2"], "bmi_fortran_noahowp")["model_params"] == \
        {"SMCMAX": [0.4] * 3}


def test_config_route_with_id_template(load, tmp_path, project_dir):
    p = load()
    p.module("cfe").set(max_gw_storage=0.02)
    p.module("cfe").set(max_gw_storage=0.03, gw_storage=0.5, catchments=["cat-2"])
    p.module("pet").set(vegetation_height_m=12.0)
    run = tmp_path / "run"
    real = read_json(p.write(run))
    assert "catchments" not in real          # per-catchment config edits need no override
    assert module_params(real["global"], "bmi_c_cfe")["init_config"] == \
        str(run / "configs/cfe/{{id}}_cfe.txt")
    for cat, gw_max, gw in (("cat-1", "0.02", "0.35"), ("cat-2", "0.03", "0.5"),
                            ("cat-3", "0.02", "0.35")):
        text = (run / f"configs/cfe/{cat}_cfe.txt").read_text()
        assert f"max_gw_storage={gw_max}[m]\n" in text and f"gw_storage={gw}[m/m]\n" in text
    assert (run / "configs/pet/cat-3_pet.txt").read_text() == \
        "verbose=0\nvegetation_height_m=12.0\nsite_elevation_m=100.0\n"
    assert (project_dir / "cfe/cat-1_cfe.txt").read_text() == CFE_CONFIG   # inputs untouched


def test_unchanged_catchments_are_copied_byte_for_byte(load, tmp_path, project_dir):
    p = load()
    p.module("cfe").set(max_gw_storage=0.03, catchments=["cat-1"])
    run = tmp_path / "run"
    p.write(run)
    assert (run / "configs/cfe/cat-3_cfe.txt").read_bytes() == \
        (project_dir / "cfe/cat-3_cfe.txt").read_bytes()


def test_id_in_directory_part_of_template(load, project_dir, tmp_path):
    for c in CATS:
        (project_dir / "cfe" / c).mkdir()
        (project_dir / "cfe" / c / "cfe.txt").write_text(CFE_CONFIG)
    real = json.loads((project_dir / "realization.json").read_text())
    real["global"]["formulations"][0]["params"]["modules"][2]["params"]["init_config"] = \
        "./cfe/{{id}}/cfe.txt"
    p = load(real)
    p.module("cfe").set(max_gw_storage=0.02)
    run = tmp_path / "run"
    out = read_json(p.write(run))
    assert module_params(out["global"], "bmi_c_cfe")["init_config"] == \
        str(run / "configs/cfe/{{id}}/cfe.txt")
    assert "max_gw_storage=0.02[m]" in (run / "configs/cfe/cat-2/cfe.txt").read_text()


def test_catchment_model_params_become_an_override(load, tmp_path):
    p = load()
    p.module("cfe").set(satdk=2e-5, route=MODEL_PARAMS)
    p.module("cfe").set(refkdt=4.0, catchments=["cat-3"], route=MODEL_PARAMS)
    p.module("pet").set(vegetation_height_m=12.0)
    real = read_json(p.write(tmp_path / "run"))
    assert list(real["catchments"]) == ["cat-3"]
    ovr = real["catchments"]["cat-3"]
    assert ovr["forcing"] == real["global"]["forcing"]               # ngen needs its own forcing
    assert module_params(ovr, "bmi_c_cfe")["model_params"] == \
        {"refkdt": 4.0, "satdk": 2e-5}                               # global change included
    # bmi_multi modules keep {{id}}: ngen substitutes it there itself.
    assert module_params(ovr, "PET")["init_config"].endswith("configs/pet/{{id}}_pet.txt")
    assert "refkdt" not in module_params(real["global"], "bmi_c_cfe")["model_params"] or \
        module_params(real["global"], "bmi_c_cfe")["model_params"]["refkdt"] == \
        {"source": "hydrofabric"}


def test_catchment_change_wins_over_a_later_global_one(load, tmp_path):
    p = load()
    p.module("cfe").set(satdk=1e-5, catchments=["cat-1"], route=MODEL_PARAMS)
    p.module("cfe").set(satdk=2e-5, route=MODEL_PARAMS)
    real = read_json(p.write(tmp_path / "run"))
    assert module_params(real["catchments"]["cat-1"], "bmi_c_cfe")["model_params"]["satdk"] == 1e-5
    assert module_params(real["global"], "bmi_c_cfe")["model_params"]["satdk"] == 2e-5


def test_catchment_config_edit_is_not_undone_by_global_model_params(load, tmp_path):
    p = load()
    p.module("cfe").set(satdk=2e-5, route=MODEL_PARAMS)
    p.module("cfe").set(satdk=3e-5, catchments=["cat-2"])
    run = tmp_path / "run"
    real = read_json(p.write(run))
    assert "satdk" not in module_params(real["catchments"]["cat-2"], "bmi_c_cfe")["model_params"]
    assert "soil_params.satdk=3e-05[m s-1]" in (run / "configs/cfe/cat-2_cfe.txt").read_text()


def test_config_edit_replaces_input_model_params(load, tmp_path):
    """The input realization sets refkdt from the hydrofabric; ngen would apply that after
    initialize and undo the config edit, so the written realization leaves it out."""
    p = load()
    p.module("cfe").set(refkdt=4.0)
    run = tmp_path / "run"
    with pytest.warns(ValidationWarning, match="sets refkdt in model_params"):
        real = read_json(p.write(run))
    assert "model_params" not in module_params(real["global"], "bmi_c_cfe")
    assert "refkdt=4.0\n" in (run / "configs/cfe/cat-1_cfe.txt").read_text()
    change = json.loads((run / "changes.json").read_text())[0]
    assert change["route"] == INIT_CONFIG
    assert change["replaced_model_params"] == {"source": "hydrofabric"}


def test_catchment_config_edit_replaces_input_model_params(load, tmp_path):
    p = load()
    p.module("cfe").set(refkdt=4.0, catchments=["cat-2"])
    with pytest.warns(ValidationWarning):
        real = read_json(p.write(tmp_path / "run"))
    assert module_params(real["global"], "bmi_c_cfe")["model_params"] == \
        {"refkdt": {"source": "hydrofabric"}}                       # other catchments keep it
    assert "model_params" not in module_params(real["catchments"]["cat-2"], "bmi_c_cfe")


def test_config_default_appends_a_missing_key(load, tmp_path):
    p = load()
    cfe = p.module("cfe")
    cfe.catalog.parameters["Klf"] = dataclasses.replace(cfe.catalog["Klf"], config_default=0.01)
    cfe.set(Klf=0.05)
    run = tmp_path / "run"
    p.write(run)
    assert (run / "configs/cfe/cat-3_cfe.txt").read_text().endswith("giuh_ordinates=0.6,0.4\nK_lf=0.05\n")


def test_smp_and_sft_parameters_edit_their_configs(load, tmp_path, project_dir):
    from conftest import _module
    (project_dir / "smp").mkdir()
    (project_dir / "sft").mkdir()
    for c in CATS:
        (project_dir / "smp" / f"{c}.txt").write_text(
            "soil_params.smcmax=0.45,0.47,0.46\nsoil_params.b=5.25\nsoil_params.satpsi=0.355\n"
            "soil_z=0.1,0.3,1.0\nsoil_storage_model=layered\n")
        (project_dir / "sft" / f"{c}.txt").write_text(
            "soil_params.smcmax=0.439[m/m]\nsoil_params.b=5.25[]\nsoil_params.satpsi=0.355[m]\n"
            "soil_params.quartz=0.4[]\nsoil_z=0.1,0.4,1.0,2.0[m]\n")
    real = json.loads((project_dir / "realization.json").read_text())
    real["global"]["formulations"][0]["params"]["modules"] += [
        _module("bmi_c++", "bmi_smp", "./smp/{{id}}.txt"),
        _module("bmi_c++", "bmi_sft", "./sft/{{id}}.txt")]
    p = load(real)
    smp, sft = p.module("smp"), p.module("sft")
    smp.set(smcmax=[0.40, 0.41, 0.42], satpsi=0.3)
    sft.set(quartz=0.6, b=4.5, catchments=["cat-2"])
    assert {c.route for m in (smp, sft) for c in m.changes} == {INIT_CONFIG}
    run = tmp_path / "run"
    out = read_json(p.write(run))
    assert "model_params" not in module_params(out["global"], "bmi_smp")
    assert (run / "configs/smp/cat-1.txt").read_text().startswith(
        "soil_params.smcmax=0.4,0.41,0.42\nsoil_params.b=5.25\nsoil_params.satpsi=0.3\n")
    sft2 = (run / "configs/sft/cat-2.txt").read_text()
    assert "soil_params.b=4.5[]\n" in sft2 and "soil_params.quartz=0.6[]\n" in sft2
    assert (run / "configs/sft/cat-1.txt").read_text() == (project_dir / "sft/cat-1.txt").read_text()
    sft.set(bottom_boundary_temp=273.0)                    # absent: appended from config_default
    p.write(tmp_path / "run2")
    assert (tmp_path / "run2/configs/sft/cat-1.txt").read_text().endswith("bottom_boundary_temp=273.0\n")


# NGIAB's CASAM template (ngiab-data-preprocess 5.0.0), shortened
CASAM_CONFIG = ("soil_params_file=/dmod/datasets/static/vG_default_params.dat\n"
                "layer_thickness=18.0,76.0,135.0[cm]\ninitial_psi=2000.0[cm]\n"
                "ponded_depth_max=0.0[cm]\nwilting_point_psi=15495.0[cm]\n"
                "field_capacity_psi=340.8999938964844[cm]\nadaptive_timestep=true\n")


def test_lasam_parameters_edit_ngiab_casam_configs(load, fake_repo, tmp_path, project_dir):
    from conftest import _module
    from ngen_bmi import LocalizationWarning
    soil = fake_repo / "extern/lgar-c/LGAR-C/data/vG_default_params.dat"
    soil.parent.mkdir(parents=True)
    soil.write_text("")
    (project_dir / "casam").mkdir()
    for c in CATS:
        (project_dir / "casam" / f"{c}.input").write_text(CASAM_CONFIG)
    real = json.loads((project_dir / "realization.json").read_text())
    real["global"]["formulations"][0]["params"]["modules"].append(
        _module("bmi_c++", "CASAM", "./casam/{{id}}.input"))
    p = load(real)
    lasam = p.module("lasam")
    lasam.set(field_capacity=103.3)
    lasam.set(a_con_res=0.01, b_con_res=1.5, frac_to_CR=0.2, catchments=["cat-2"])
    assert {c.route for c in lasam.changes} == {INIT_CONFIG}
    run = tmp_path / "run"
    with pytest.warns(LocalizationWarning, match="soil_params_file"):
        p.write(run)
    text = (run / "configs/lasam/cat-2.input").read_text()
    assert text.startswith(f"soil_params_file={soil}\n")          # a file: no trailing slash
    assert "field_capacity_psi=103.3[cm]\n" in text
    assert text.endswith("a_con_res=0.01\nb_con_res=1.5\nfrac_to_CR=0.2\n")   # appended
    other = (run / "configs/lasam/cat-1.input").read_text()
    assert "a_con_res" not in other and "field_capacity_psi=103.3[cm]\n" in other
    assert (project_dir / "casam/cat-2.input").read_text() == CASAM_CONFIG     # input untouched


def _smp_project(load, project_dir, layers):
    """A realization with one SMP module; ``layers`` maps catchment -> smcmax values."""
    from conftest import _module
    (project_dir / "smp").mkdir()
    for c in CATS:
        values = ",".join(str(v) for v in layers[c])
        (project_dir / "smp" / f"{c}.txt").write_text(
            f"soil_params.smcmax={values}\nsoil_params.b=5.25\nsoil_params.satpsi=0.355\n")
    real = json.loads((project_dir / "realization.json").read_text())
    real["global"]["formulations"][0]["params"]["modules"].append(
        _module("bmi_c++", "bmi_smp", "./smp/{{id}}.txt"))
    return load(real)


def test_counted_length_fills_each_catchments_layers(load, tmp_path, project_dir):
    p = _smp_project(load, project_dir,
                     {"cat-1": [0.45, 0.47, 0.46], "cat-2": [0.45, 0.47, 0.46], "cat-3": [0.439]})
    assert load_catalog("smp")["smcmax"].length == "soil_params.smcmax"
    p.module("smp").set(smcmax=0.4)
    run = tmp_path / "run"
    p.write(run)
    assert (run / "configs/smp/cat-1.txt").read_text().startswith("soil_params.smcmax=0.4,0.4,0.4\n")
    assert (run / "configs/smp/cat-3.txt").read_text().startswith("soil_params.smcmax=0.4\n")


def test_counted_length_rejects_a_list_of_the_wrong_length(load, tmp_path, project_dir):
    p = _smp_project(load, project_dir,
                     {"cat-1": [0.45, 0.47, 0.46], "cat-2": [0.45, 0.47, 0.46], "cat-3": [0.439]})
    p.module("smp").set(smcmax=[0.40, 0.41, 0.42], catchments=["cat-1"])
    p.write(tmp_path / "ok")
    p.module("smp").set(smcmax=[0.40, 0.41])
    with pytest.raises(ValueError, match="smcmax has 3 element\\(s\\); got 2"):
        p.write(tmp_path / "bad")


def test_single_module_shared_config(load, tmp_path, project_dir):
    p = load(single_realization("./cfe/shared.txt"))
    p.module("cfe").set(max_gw_storage=0.02)
    p.module("cfe").set(max_gw_storage=0.05, catchments=["cat-3"])
    run = tmp_path / "run"
    real = read_json(p.write(run))
    assert real["global"]["formulations"][0]["params"]["init_config"] == \
        str(run / "configs/cfe/shared.txt")
    ovr = real["catchments"]["cat-3"]["formulations"][0]["params"]
    assert ovr["init_config"] == str(run / "configs/cfe/cat-3/shared.txt")
    assert "max_gw_storage=0.05[m]" in (run / "configs/cfe/cat-3/shared.txt").read_text()
    assert "max_gw_storage=0.02[m]" in (run / "configs/cfe/shared.txt").read_text()


def test_single_module_override_resolves_id(load, tmp_path, project_dir):
    p = load(single_realization("./cfe/{{id}}_cfe.txt"))
    p.module("cfe").set(satdk=2e-5, catchments=["cat-2"], route=MODEL_PARAMS)
    real = read_json(p.write(tmp_path / "run"))
    ovr = real["catchments"]["cat-2"]["formulations"][0]["params"]
    assert ovr["init_config"] == str(project_dir / "cfe/cat-2_cfe.txt")
    assert real["global"]["formulations"][0]["params"]["init_config"].endswith("{{id}}_cfe.txt")


def test_missing_config_key_is_reported(load, tmp_path, project_dir):
    p = load()
    p.module("cfe").set(Klf=0.05, route=INIT_CONFIG)      # forced; this config has no K_lf
    with pytest.raises(KeyError, match="no 'K_lf' line.*route='model_params'"):
        p.write(tmp_path / "run")


def test_topmodel_shared_run_file(tmp_path):
    from ngen_bmi import Hydrofabric, Project
    root = tmp_path / "tm"
    (root / "data").mkdir(parents=True)
    (root / "data/topmod.run").write_text("0\nTitle\ndata/inputs.dat\ndata/subcat.dat\n"
                                          "data/params.dat\ntopmod.out\nhyd.out\n")
    (root / "data/params.dat").write_text("Title\n0.032  5.0  50.  3600.0  3600.0  0.05  "
                                          "0.0000328  0.002  0  1.0  0.02  0.1\n")
    feats = [{"type": "Feature", "id": "cat-1", "properties": {}, "geometry": None}]
    (root / "c.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    real = single_realization("./data/topmod.run")
    real["global"]["formulations"][0]["params"]["model_type_name"] = "bmi_c_topmodel"
    p = Project(real, Hydrofabric(root / "c.geojson", root / "c.geojson"), root)
    p.module("topmodel").set(Q0=0.00005)                  # config only
    run = tmp_path / "run"
    p.write(run)
    run_lines = (run / "configs/topmodel/topmod.run").read_text().splitlines()
    assert run_lines[4] == str(run / "configs/topmodel/params.dat")   # outside root: absolute
    assert run_lines[2] == "data/inputs.dat"
    assert "5e-05" in (run / "configs/topmodel/params.dat").read_text()


# ------------------------------------------------------------------ validate()
def test_validate_opens_one_instance_per_distinct_config(load, fake_model, project_dir):
    p = load()
    p.module("cfe").set(satdk=2e-5, route=MODEL_PARAMS)
    p.module("cfe").set(max_gw_storage=0.02)
    p.module("cfe").set(refkdt=4.0, catchments=["cat-3"], route=MODEL_PARAMS)
    assert p.validate() == []
    opened = [(m.key, m.config.name) for m in fake_model.opened]
    assert opened == [("cfe", "cat-1_cfe.txt"), ("cfe", "cat-3_cfe.txt")]
    assert all(m.workdir == project_dir for m in fake_model.opened)
    assert fake_model.opened[1].values.keys() == {"satdk", "refkdt"}


def test_validate_reports_readback_mismatch(load, fake_model):
    p = load()
    p.module("cfe").set(satdk=2e-5)
    fake_model.readback_scale = 0.5
    with pytest.raises(ValidationError, match="reads back"):
        p.validate()


def test_validate_checks_config_route_through_bmi(load, fake_model, monkeypatch):
    p = load()
    p.module("cfe").set(max_gw_storage=0.02)
    assert p.validate() == []
    from ngen_bmi import project
    real_rewrite = project.Project._rewrite
    monkeypatch.setattr(project.Project, "_rewrite",
                        lambda self, m, src, dest, edits, creatable=(): real_rewrite(self, m, src, dest, {}))
    with pytest.raises(ValidationError, match="config max_gw_storage"):
        p.validate()


def test_validate_warns_for_unproven_parameters(load, fake_model):
    p = load()
    p.module("cfe").set(Klf=0.05)
    with pytest.warns(ValidationWarning, match="no observable effect"):
        notes = p.validate()
    assert notes == ["cfe.Klf has had no observable effect in the equivalence test"]


# ------------------------------------------------------------------ paths from other environments
NOAH_PARAMS = "extern/noah-owp-modular/noah-owp-modular/parameters"


@pytest.fixture
def fake_repo(tmp_path, monkeypatch):
    """A repo root holding a built CFE library and Noah's parameter tables."""
    from ngen_bmi import localize
    repo = tmp_path / "repo"
    (repo / "extern/cfe/cmake_build").mkdir(parents=True)
    (repo / "extern/cfe/cmake_build/libcfebmi.so.1.0.0").write_text("")
    (repo / NOAH_PARAMS).mkdir(parents=True)
    monkeypatch.setattr(localize, "REPO_ROOT", repo)
    # find_library also searches $NGEN_BMI_LIBRARY_PATH and ~/.local/*/lib: keep the
    # developer's own add-on builds out of these tests.
    monkeypatch.delenv(localize.LIBRARY_PATH_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return repo


def _ngiab_noah(project_dir, parameter_dir="/dmod/datasets/static/"):
    """Noah configs as NGIAB_data_preprocess writes them: parameter_dir points into its image."""
    text = NOAH_CONFIG.format(nsoil=4).replace(
        "&structure", f'&structure\n  parameter_dir    = "{parameter_dir}"   ! tables')
    for c in CATS:
        (project_dir / "noah" / f"{c}.input").write_text(text)
    return text


def test_missing_library_is_mapped_to_local_build(load, fake_repo, project_dir):
    from ngen_bmi import LocalizationWarning
    real = json.loads((project_dir / "realization.json").read_text())
    module_params(real["global"], "bmi_c_cfe")["library_file"] = "/dmod/shared_libs/libcfebmi.so.1.0.0"
    with pytest.warns(LocalizationWarning, match="/dmod/shared_libs/libcfebmi.so.1.0.0 -> "):
        p = load(real)
    g = p.realization["global"]
    local = str(fake_repo / "extern/cfe/cmake_build/libcfebmi.so.1.0.0")
    assert module_params(g, "bmi_c_cfe")["library_file"] == local
    assert p.localized == {"/dmod/shared_libs/libcfebmi.so.1.0.0": local}
    # relative paths with no local build of that name are left for ngen to report
    assert module_params(g, "PET")["library_file"] == str(project_dir / "lib/libPET.so")


def test_existing_library_is_kept(load, fake_repo, project_dir):
    lib = project_dir / "libcfebmi.so.1.0.0"
    lib.write_text("")
    real = json.loads((project_dir / "realization.json").read_text())
    module_params(real["global"], "bmi_c_cfe")["library_file"] = str(lib)
    p = load(real)
    assert module_params(p.realization["global"], "bmi_c_cfe")["library_file"] == str(lib)
    assert p.localized == {}


def test_missing_parameter_dir_is_replaced_in_written_configs(load, fake_repo, project_dir,
                                                              tmp_path):
    from ngen_bmi import LocalizationWarning
    original = _ngiab_noah(project_dir)
    p = load()
    with pytest.warns(LocalizationWarning, match="parameter_dir"):
        path = p.write(tmp_path / "run")                  # no changes asked for
    noah = module_params(read_json(path)["global"], "bmi_fortran_noahowp")
    assert noah["init_config"] == str(tmp_path / "run/configs/noah/{{id}}.input")
    for c in CATS:
        written = (tmp_path / "run/configs/noah" / f"{c}.input").read_text()
        assert f'parameter_dir    = "{fake_repo / NOAH_PARAMS}/"' in written
        assert (project_dir / "noah" / f"{c}.input").read_text() == original   # input untouched
    assert not (tmp_path / "run/configs/cfe").exists()   # nothing to localize there


def test_parameter_dir_edit_combines_with_parameter_changes(load, fake_repo, project_dir,
                                                            tmp_path):
    _ngiab_noah(project_dir)
    p = load()
    p.module("noah").set(**{"forcing.rain_snow_thresh": 2.5})
    p.module("noah").set(**{"forcing.rain_snow_thresh": 0.5}, catchments=["cat-3"])
    with pytest.warns(Warning):
        p.write(tmp_path / "run")
    for cat, thresh in (("cat-2", "2.5"), ("cat-3", "0.5")):
        written = (tmp_path / "run/configs/noah" / f"{cat}.input").read_text()
        assert f'"{fake_repo / NOAH_PARAMS}/"' in written
        assert f"rain_snow_thresh   = {thresh}" in written


def test_existing_parameter_dir_is_kept(load, fake_repo, project_dir, tmp_path):
    (project_dir / "tables").mkdir()
    _ngiab_noah(project_dir, "./tables/")
    p = load()
    assert p.module("noah").local_edits == {}
    path = p.write(tmp_path / "run")
    noah = module_params(read_json(path)["global"], "bmi_fortran_noahowp")
    assert noah["init_config"] == str(project_dir / "noah/{{id}}.input")


def test_missing_config_file_is_mapped_to_local_file(fake_repo, tmp_path):
    from ngen_bmi.localize import local_config_edits
    soil = "extern/lgar-c/LGAR-C/data/vG_default_params.dat"
    (fake_repo / soil).parent.mkdir(parents=True)
    (fake_repo / soil).write_text("")
    entry = {"local_config_files": {"soil_params_file": soil, "absent_key": soil}}

    def edits(value):
        return local_config_edits(entry, {"soil_params_file": value}.get, tmp_path)

    # NGIAB's path into its image is replaced; the file has no trailing slash
    assert edits("/dmod/datasets/static/vG_default_params.dat") == {
        "soil_params_file": str(fake_repo / soil)}
    # a file that exists, relative to ngen's working directory, is kept
    (tmp_path / "soil.dat").write_text("")
    assert edits("./soil.dat") == {}
    # a directory is not a file
    (tmp_path / "soil_dir").mkdir()
    assert edits("soil_dir") == {"soil_params_file": str(fake_repo / soil)}
    # no local file to map to: left for the model to report
    (fake_repo / soil).unlink()
    assert edits("/dmod/datasets/static/vG_default_params.dat") == {}


def test_parameters_opens_a_localized_copy(load, fake_repo, project_dir, monkeypatch):
    from ngen_bmi import project
    _ngiab_noah(project_dir)
    seen = {}

    class Model:
        def __init__(self, key, config, workdir=None, **_):
            seen["text"] = open(config).read()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def parameters(self):
            return {}

    monkeypatch.setattr(project, "open_model", Model)
    with pytest.warns(Warning):
        p = load()
        p.module("noah").parameters()
    assert f'"{fake_repo / NOAH_PARAMS}/"' in seen["text"]
