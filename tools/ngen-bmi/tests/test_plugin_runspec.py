"""RunSpec: the run file ngen-run.json, and the same run built from files the user has."""

import json

import pytest

from conftest import make_gpkg
from ngen_bmi.hydrofabric import nexus_ids
from ngen_bmi.plugins import PluginError
from ngen_bmi.plugins.runspec import RunSpec


def write_run(folder, **fields):
    folder.mkdir(parents=True, exist_ok=True)
    data = {"schema_version": 1, "realization": "real.json", "catchment_data": "hf.gpkg",
            "nexus_data": "hf.gpkg", **fields}
    (folder / "ngen-run.json").write_text(json.dumps(data))
    return folder


def test_load_folder_or_file(tmp_path):
    folder = write_run(tmp_path / "run")
    make_gpkg(folder / "hf.gpkg")
    for arg in (folder, folder / "ngen-run.json", str(folder)):
        run = RunSpec.load(arg)
        assert run.folder == folder
        assert run.realization == folder / "real.json"
        assert run.catchments is None and run.nexus is None


def test_load_all_maps_to_none_and_lists_kept(tmp_path):
    folder = write_run(tmp_path / "run", catchments=["cat-1"], nexus=["nex-9"])
    run = RunSpec.load(folder)
    assert run.catchments == ["cat-1"] and run.nexus == ["nex-9"]
    folder = write_run(tmp_path / "run2", catchments="all", nexus="all")
    assert RunSpec.load(folder).nexus is None


def test_load_derives_nexus_for_listed_catchments(tmp_path):
    folder = write_run(tmp_path / "run", catchments=["cat-3", "cat-1"])
    make_gpkg(folder / "hf.gpkg")
    assert RunSpec.load(folder).nexus == ["nex-1", "nex-2"]


def test_load_keeps_absolute_paths(tmp_path):
    gpkg = make_gpkg(tmp_path / "elsewhere" / "hf.gpkg")
    folder = write_run(tmp_path / "run", catchment_data=str(gpkg), nexus_data=str(gpkg))
    assert RunSpec.load(folder).catchment_data == gpkg


def test_load_missing_or_invalid(tmp_path):
    with pytest.raises(PluginError, match="ngen-run.json"):
        RunSpec.load(tmp_path)
    write_run(tmp_path / "bad", catchments=5)
    with pytest.raises(PluginError, match="catchments"):
        RunSpec.load(tmp_path / "bad")


def test_runspec_from_files_root_defaults_to_realization_folder(tmp_path):
    real = tmp_path / "r" / "real.json"
    real.parent.mkdir()
    real.write_text("{}")
    gpkg = make_gpkg(tmp_path / "hf.gpkg")
    run = RunSpec.from_files(realization=real, gpkg=gpkg)
    assert run.folder == tmp_path / "r"
    assert run.catchment_data == run.nexus_data == gpkg
    assert run.catchments is None and run.nexus is None
    run = RunSpec.from_files(realization=real, gpkg=gpkg, root=tmp_path)
    assert run.folder == tmp_path


def test_runspec_derives_nexus_for_subset(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}")
    gpkg = make_gpkg(tmp_path / "hf.gpkg")
    run = RunSpec.from_files(realization=real, gpkg=gpkg, ids=["cat-2", "cat-3"])
    assert run.catchments == ["cat-2", "cat-3"] and run.nexus == ["nex-2"]
    run = RunSpec.from_files(realization=real, gpkg=gpkg, ids="cat-1,cat-2", nexus=["nex-7"])
    assert run.catchments == ["cat-1", "cat-2"] and run.nexus == ["nex-7"]


def test_from_files_needs_hydrofabric(tmp_path):
    with pytest.raises(ValueError):
        RunSpec.from_files(realization=tmp_path / "r.json")
    with pytest.raises(ValueError):
        RunSpec.from_files(realization=tmp_path / "r.json", gpkg="a", catchment_data="b")


def test_nexus_ids_gpkg_legacy_id_and_unknown(tmp_path):
    legacy = make_gpkg(tmp_path / "legacy.gpkg", id_column="id")
    assert nexus_ids(legacy, ["cat-2", "cat-3"]) == ["nex-2"]
    with pytest.raises(ValueError, match="cat-9"):
        nexus_ids(legacy, ["cat-1", "cat-9"])


def test_nexus_ids_geojson(tmp_path):
    path = tmp_path / "catchments.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"id": "cat-1", "properties": {"toid": "nex-5"}},
        {"properties": {"id": "cat-2", "toid": "nex-4"}},
        {"id": "cat-3", "properties": {"toid": "nex-5"}}]}))
    assert nexus_ids(path, ["cat-1", "cat-2"]) == ["nex-4", "nex-5"]


def test_nexus_ids_many_catchments(tmp_path):
    rows = [(f"cat-{i}", f"nex-{i % 7}") for i in range(2500)]
    gpkg = make_gpkg(tmp_path / "big.gpkg", rows=rows)
    assert len(nexus_ids(gpkg, [r[0] for r in rows])) == 7


def test_not_a_geopackage_is_value_error(tmp_path):
    bad = tmp_path / "bad.gpkg"
    bad.write_text("not sqlite at all, but long enough to not be an empty database file")
    with pytest.raises(ValueError, match="bad.gpkg"):
        nexus_ids(bad, ["cat-1"])
    real = tmp_path / "real.json"
    real.write_text("{}")
    with pytest.raises(ValueError):
        RunSpec.from_files(realization=real, gpkg=bad, ids=["cat-1"])
    folder = write_run(tmp_path / "run", catchments=["cat-1"], catchment_data=str(bad),
                       nexus_data=str(bad))
    with pytest.raises(PluginError, match="bad.gpkg"):
        RunSpec.load(folder)


def test_empty_ids(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}")
    gpkg = make_gpkg(tmp_path / "hf.gpkg")
    assert RunSpec.from_files(realization=real, gpkg=gpkg, ids="").catchments is None
    with pytest.raises(ValueError, match="empty"):
        RunSpec.from_files(realization=real, gpkg=gpkg, ids=[])


def test_nexus_ids_path_with_uri_characters(tmp_path):
    gpkg = make_gpkg(tmp_path / "runs #2?x%41" / "hf.gpkg")
    assert nexus_ids(gpkg, ["cat-1"]) == ["nex-1"]
    from ngen_bmi.hydrofabric import Hydrofabric
    assert Hydrofabric(gpkg, gpkg).catchment_ids() == ["cat-1", "cat-2", "cat-3"]


def test_nexus_list_without_catchment_list_rejected(tmp_path):
    """A nexus-only subset is not defined (ngen would get every catchment), so it is refused."""
    gpkg = make_gpkg(tmp_path / "run" / "hf.gpkg")
    folder = write_run(tmp_path / "run", nexus=["nex-1"])
    with pytest.raises(PluginError, match="nexus.*catchments"):
        RunSpec.load(folder)
    folder = write_run(tmp_path / "run2", catchments="all", nexus=["nex-1"])
    with pytest.raises(PluginError, match="nexus.*catchments"):
        RunSpec.load(folder)
    real = tmp_path / "run" / "real.json"
    real.write_text("{}")
    with pytest.raises(ValueError, match="nexus.*catchments"):
        RunSpec.from_files(realization=real, gpkg=gpkg, nexus=["nex-1"])
    with pytest.raises(ValueError, match="nexus.*catchments"):
        RunSpec(tmp_path, real, gpkg, gpkg, catchments=None, nexus=["nex-1"])
    # still fine: a catchment list with its nexuses, or "all" for both
    assert RunSpec.load(write_run(tmp_path / "run3", catchments=["cat-1"],
                                  nexus=["nex-1"])).nexus == ["nex-1"]
    assert RunSpec.load(write_run(tmp_path / "run4", nexus="all")).nexus is None
