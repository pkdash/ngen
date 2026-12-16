"""The per-run t-route config, t-route's output readers, and routing in Project/RunResult.

No ngen binary or t-route needed. The reader tests write small NetCDF files laid
out like t-route's (need netCDF4; skipped without it).
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from ngen_bmi import NgenRunError, build_routing_config, routing_timesteps, write_routing_config
from ngen_bmi import routing
from ngen_bmi.registry import REPO_ROOT
from ngen_bmi.runner import RunResult, routing_failure

GAUGE_YAML = REPO_ROOT / "data/gauge_01073000/routing_config.yaml"
TWO_DAYS = {"start_time": "2015-12-01 00:00:00", "end_time": "2015-12-02 23:00:00",
            "output_interval": 3600}


def _time(end="2015-12-02 23:00:00", interval=3600, start="2015-12-01 00:00:00"):
    return {"start_time": start, "end_time": end, "output_interval": interval}


# ------------------------------------------------------------------ nts and the time block
@pytest.mark.parametrize("time_block,dt,nts", [
    (TWO_DAYS, 300, 576),                                   # 48 outputs x 12 steps
    (_time(end="2015-12-01 00:00:00"), 300, 12),            # one output still routes one interval
    (_time(end="2015-12-01 23:00:00"), 3600, 24),
    (_time(end="2015-12-01 01:00:00", interval=60), 60, 61),
])
def test_routing_timesteps(time_block, dt, nts):
    assert routing_timesteps(time_block, dt) == nts


@pytest.mark.parametrize("time_block,dt,match", [
    (TWO_DAYS, 7, "must divide the realization's output_interval"),
    (_time(end="2015-12-01 00:30:00"), 300, "not a whole number of output intervals"),
    (_time(end="2015-11-30 00:00:00"), 300, "before start_time"),
    (TWO_DAYS, 0, "must be positive"),
    (_time(interval=0), 300, "must be positive"),
    ({"start_time": "2015-12-01 00:00:00", "output_interval": 3600}, 300, "end_time"),
])
def test_routing_timesteps_errors(time_block, dt, match):
    with pytest.raises(ValueError, match=match):
        routing_timesteps(time_block, dt)


# ------------------------------------------------------------------ the gauge example's YAML
@pytest.fixture
def gauge_yaml():
    if not GAUGE_YAML.is_file():
        pytest.skip(f"{GAUGE_YAML} is missing")
    return GAUGE_YAML


def test_gauge_config_paths_and_folders(gauge_yaml, tmp_path):
    run = tmp_path / "run"
    cfg = build_routing_config(gauge_yaml, run, REPO_ROOT, TWO_DAYS)
    topo = cfg["network_topology_parameters"]
    gpkg = str(REPO_ROOT / "data/gauge_01073000/gauge_01073000.gpkg")
    assert topo["supernetwork_parameters"]["geo_file_path"] == gpkg
    assert topo["waterbody_parameters"]["level_pool"][
        "level_pool_waterbody_parameter_file_path"] == gpkg
    assert topo["supernetwork_parameters"]["mask_file_path"] is None   # unset stays unset
    assert topo["supernetwork_parameters"]["network_type"] == "HYFeaturesNetwork"  # rest kept
    forcing = cfg["compute_parameters"]["forcing_parameters"]
    assert forcing["qlat_input_folder"] == str(run)
    assert forcing["binary_nexus_file_folder"] == str(run)
    assert forcing["qlat_file_pattern_filter"] == "nex-*"
    out = cfg["output_parameters"]
    assert out["chanobs_output"] == {"chanobs_output_directory": str(run) + "/",
                                     "chanobs_filepath": "Chanobs.nc"}
    assert out["lakeout_output"] == str(run) + "/"
    assert out["stream_output"] == {"stream_output_directory": str(run / "troute"),
                                    "stream_output_time": -1, "stream_output_type": ".nc",
                                    "stream_output_internal_frequency": 60}


def test_gauge_config_time_keys_follow_the_realization(gauge_yaml, tmp_path, monkeypatch):
    monkeypatch.setattr(routing, "_cpu_count", lambda: 4)
    cfg = build_routing_config(gauge_yaml, tmp_path / "run", REPO_ROOT, TWO_DAYS)
    compute = cfg["compute_parameters"]
    assert compute["restart_parameters"]["start_datetime"] == "2015-12-01_00:00:00"
    # The YAML says nts 8640 (30 days): the realization's 2 days win.
    assert compute["forcing_parameters"]["nts"] == 576
    assert compute["forcing_parameters"]["dt"] == 300
    assert compute["forcing_parameters"]["qts_subdivisions"] == 12
    assert compute["cpu_pool"] == 4                          # 36 in the YAML, capped
    later = build_routing_config(gauge_yaml, tmp_path / "run", REPO_ROOT,
                                 _time(start="2016-01-05 06:00:00", end="2016-01-05 11:00:00"))
    assert later["compute_parameters"]["restart_parameters"]["start_datetime"] == \
        "2016-01-05_06:00:00"
    assert later["compute_parameters"]["forcing_parameters"]["nts"] == 72


def test_gauge_config_from_a_relative_source(gauge_yaml, tmp_path):
    rel = gauge_yaml.relative_to(REPO_ROOT)
    assert build_routing_config(rel, tmp_path, REPO_ROOT, TWO_DAYS) == \
        build_routing_config(gauge_yaml, tmp_path, REPO_ROOT, TWO_DAYS)


def test_gauge_config_dt_must_divide_the_output_interval(gauge_yaml, tmp_path):
    one_output = _time(end="2015-12-01 00:00:00", interval=1000)
    with pytest.raises(ValueError, match=r"dt \(300 s\) must divide"):
        build_routing_config(gauge_yaml, tmp_path, REPO_ROOT, one_output)


# ------------------------------------------------------------------ overrides and derived keys
@pytest.fixture
def src(project_dir):
    return project_dir / "routing.yaml"                     # conftest's ROUTING_YAML


def test_dt_override_rederives_the_time_keys(src, project_dir, tmp_path):
    cfg = build_routing_config(src, tmp_path, project_dir, TWO_DAYS,
                               {"compute_parameters": {"forcing_parameters": {"dt": 60}}})
    forcing = cfg["compute_parameters"]["forcing_parameters"]
    assert (forcing["dt"], forcing["nts"], forcing["qts_subdivisions"]) == (60, 2880, 60)


def test_explicit_override_keys_win(src, project_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(routing, "_cpu_count", lambda: 3)
    cfg = build_routing_config(src, tmp_path, project_dir, TWO_DAYS, {
        "compute_parameters": {"cpu_pool": 999, "forcing_parameters": {"nts": 10}},
        "output_parameters": {"stream_output": {"stream_output_internal_frequency": 120,
                                                "stream_output_type": ".csv"}}})
    assert cfg["compute_parameters"]["forcing_parameters"]["nts"] == 10
    assert cfg["compute_parameters"]["cpu_pool"] == 3        # capped even when given
    stream = cfg["output_parameters"]["stream_output"]
    assert stream["stream_output_internal_frequency"] == 120
    assert stream["stream_output_type"] == ".csv"
    assert stream["stream_output_directory"] == str(tmp_path / "troute")


def test_override_paths_follow_the_same_rules(src, project_dir, tmp_path):
    cfg = build_routing_config(src, tmp_path / "run", project_dir, TWO_DAYS, {
        "compute_parameters": {"hybrid_parameters": {"diffusive_domain": "domain/d.yaml"}},
        "output_parameters": {"csv_output": {"csv_output_folder": "csv/"},
                              "parquet_output": {"parquet_output_folder": None},
                              "test_output": "out/unit.pkl",
                              "chanobs_output": {"chanobs_output_directory": "/elsewhere/"}}})
    run = str(tmp_path / "run")
    assert cfg["compute_parameters"]["hybrid_parameters"]["diffusive_domain"] == \
        str(project_dir / "domain/d.yaml")
    out = cfg["output_parameters"]
    assert out["csv_output"]["csv_output_folder"] == run + "/"
    assert out["parquet_output"]["parquet_output_folder"] is None
    assert out["test_output"] == run + "/unit.pkl"
    assert out["chanobs_output"]["chanobs_output_directory"] == run + "/"


@pytest.mark.parametrize("interval,minutes", [(60, 5), (90, 6), (300, 5), (900, 15), (1800, 30),
                                              (3600, 60)])
def test_stream_frequency_default(interval, minutes, src, project_dir, tmp_path):
    cfg = build_routing_config(src, tmp_path, project_dir,
                               _time(end="2015-12-01 06:00:00", interval=interval),
                               {"compute_parameters": {"forcing_parameters": {"dt": 30}}})
    assert cfg["output_parameters"]["stream_output"]["stream_output_internal_frequency"] == minutes


@pytest.mark.parametrize("minutes", [4, 7])
def test_bad_stream_frequency_override(minutes, src, project_dir, tmp_path):
    over = {"output_parameters": {"stream_output": {"stream_output_internal_frequency": minutes}}}
    with pytest.raises(ValueError, match="stream_output_internal_frequency"):
        build_routing_config(src, tmp_path, project_dir, TWO_DAYS, over)


def test_missing_sections_are_created(tmp_path):
    bare = tmp_path / "bare.yaml"
    bare.write_text("compute_parameters:\noutput_parameters:\n")
    cfg = build_routing_config(bare, tmp_path / "run", tmp_path, TWO_DAYS)
    forcing = cfg["compute_parameters"]["forcing_parameters"]
    assert (forcing["dt"], forcing["nts"]) == (300, 576)    # t-route's default dt
    assert cfg["output_parameters"]["stream_output"]["stream_output_internal_frequency"] == 60


def test_bad_sources_and_time_blocks(tmp_path):
    with pytest.raises(FileNotFoundError, match="t-route config not found"):
        build_routing_config(tmp_path / "missing.yaml", tmp_path, tmp_path, TWO_DAYS)
    listing = tmp_path / "list.yaml"
    listing.write_text("- a\n- b\n")
    with pytest.raises(ValueError, match="not a t-route config"):
        build_routing_config(listing, tmp_path, tmp_path, TWO_DAYS)
    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    with pytest.raises(ValueError, match="start_time, end_time and output_interval"):
        build_routing_config(empty, tmp_path, tmp_path, {"start_time": "2015-12-01 00:00:00"})


# ------------------------------------------------------------------ writing
def test_write_routing_config(src, project_dir, tmp_path):
    run = tmp_path / "run"
    (run / "troute").mkdir(parents=True)
    (run / "troute/troute_output_201512010000.nc").write_text("old run")
    (run / "troute/notes.txt").write_text("keep")
    path = write_routing_config(src, run, project_dir, TWO_DAYS)
    assert path == run / "routing_config.yaml"
    assert yaml.safe_load(path.read_text()) == build_routing_config(src, run, project_dir, TWO_DAYS)
    assert sorted(p.name for p in (run / "troute").iterdir()) == ["notes.txt"]
    assert list(yaml.safe_load(path.read_text())) == \
        list(yaml.safe_load(src.read_text()))               # key order kept (sort_keys=False)


# ------------------------------------------------------------------ Project
def test_write_points_the_realization_at_the_run_copy(load, project_dir, tmp_path):
    real = json.loads(load().write(tmp_path / "run").read_text())
    path = Path(real["routing"]["t_route_config_file_with_path"])
    assert path == tmp_path / "run/routing_config.yaml"
    cfg = yaml.safe_load(path.read_text())
    assert cfg["network_topology_parameters"]["supernetwork_parameters"]["geo_file_path"] == \
        str(project_dir / "hydrofabric.gpkg")
    # The fixture's time block: 00:00 to 02:00 hourly = 3 outputs of 12 steps.
    assert cfg["compute_parameters"]["forcing_parameters"]["nts"] == 36
    assert (tmp_path / "run/troute").is_dir()
    assert not (project_dir / "routing_config.yaml").exists()


def test_write_passes_routing_overrides(load, tmp_path):
    over = {"compute_parameters": {"forcing_parameters": {"dt": 600}}}
    real = json.loads(load().write(tmp_path / "run", routing_overrides=over).read_text())
    cfg = yaml.safe_load(Path(real["routing"]["t_route_config_file_with_path"]).read_text())
    assert cfg["compute_parameters"]["forcing_parameters"]["nts"] == 18


@pytest.mark.parametrize("section,key,value,expected", [
    # inputs: absolute against root
    ("network_topology_parameters.supernetwork_parameters", "flowpath_edge_list", "net/edges.json",
     "{root}/net/edges.json"),
    ("compute_parameters.data_assimilation_parameters.reservoir_da.reservoir_rfc_da",
     "reservoir_rfc_timeseries_folder", "rfc/", "{root}/rfc"),
    ("compute_parameters.data_assimilation_parameters.reservoir_da.reservoir_persistence_da",
     "gage_lakeID_crosswalk_file", "domain/x.nc", "{root}/domain/x.nc"),
    ("network_topology_parameters.supernetwork_parameters", "geo_file_path", "/abs/h.gpkg",
     "/abs/h.gpkg"),
    ("output_parameters.wrf_hydro_parity_check", "validation_files", ["a.nc", "/b.nc"],
     ["{root}/a.nc", "/b.nc"]),
    # outputs: into run_dir; log_directory gets t-route's LOG_*.log and kernelTalks.log
    ("log_parameters", "log_directory", "logs/", "{run}/"),
    ("output_parameters.lite_restart", "lite_restart_output_directory", "restart/", "{run}/"),
    # left alone: relative to qlat_input_folder (run_dir), not root
    ("compute_parameters.forcing_parameters.qlat_forcing_sets.0", "qlat_files", ["nex-1.csv"],
     ["nex-1.csv"]),
])
def test_path_keys(section, key, value, expected, src, project_dir, tmp_path):
    over = node = {}
    for part in section.split("."):
        node = node.setdefault(part, {})
    node[key] = value
    run = tmp_path / "run"
    cfg = build_routing_config(src, run, project_dir, TWO_DAYS, over)
    got = cfg
    for part in section.split("."):
        got = got[part]
    fmt = lambda v: v.format(root=project_dir, run=run)               # noqa: E731
    assert got[key] == ([fmt(v) for v in expected] if isinstance(expected, list) else fmt(expected))


def test_routing_block_without_a_config_path(load, tmp_path):
    p = load()
    p.realization["routing"] = {}
    with pytest.raises(ValueError, match="no t_route_config_file_with_path"):
        p.write(tmp_path / "run")


def test_routing_overrides_need_a_routed_run(load, tmp_path):
    over = {"compute_parameters": {"cpu_pool": 2}}
    with pytest.raises(ValueError, match="not drop_routing=True"):
        load().write(tmp_path / "a", drop_routing=True, routing_overrides=over)
    from conftest import single_realization
    with pytest.raises(ValueError, match="has no routing block"):
        load(single_realization("./cfe/{{id}}_cfe.txt")).write(tmp_path / "b",
                                                              routing_overrides=over)


def test_validate_ignores_the_routing_block(load, fake_model, project_dir):
    (project_dir / "routing.yaml").unlink()                 # validate() checks models only
    load().validate()


@pytest.fixture
def routing_ngen(fake_ngen, monkeypatch):
    monkeypatch.setenv("FAKE_NGEN_INFO", "  NGEN_WITH_BMI_C: ON\n  NGEN_WITH_BMI_FORTRAN: ON\n"
                                         "  NGEN_WITH_ROUTING: ON")
    return fake_ngen


def test_routed_run_writes_the_config(load, routing_ngen, tmp_path):
    run = load().run(tmp_path / "run", validate=False)
    assert run.routing_config.is_file()
    real = json.loads(run.realization.read_text())
    assert real["routing"]["t_route_config_file_with_path"] == str(run.routing_config)


def test_bad_routing_config_keeps_the_earlier_run(load, routing_ngen, tmp_path):
    p = load()
    first = p.run(tmp_path / "run", validate=False)
    before = {f.name: f.read_bytes() for f in first.run_dir.iterdir() if f.is_file()}
    assert {"realization.json", "routing_config.yaml", "cat-1.csv", "ngen.log"} <= set(before)
    with pytest.raises(ValueError, match="must divide"):
        p.run(tmp_path / "run", validate=False, overwrite=True,
              routing_overrides={"compute_parameters": {"forcing_parameters": {"dt": 7}}})
    assert {f.name: f.read_bytes() for f in first.run_dir.iterdir() if f.is_file()} == before


def test_routing_failure_in_the_log_raises(load, routing_ngen, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_NGEN_LOG", "FAIL: Unable to import a supported routing module.")
    with pytest.raises(NgenRunError, match="t-route failed"):
        load().run(tmp_path / "run", validate=False)
    # Not routed: the same line is not a routing failure of this run.
    load().run(tmp_path / "unrouted", validate=False, drop_routing=True)


def test_routing_failure():
    assert routing_failure("ok\nFAIL: Unable to import a supported routing module.\n") == \
        "FAIL: Unable to import a supported routing module"
    # A Python traceback alone is not a failure: t-route logs handled exceptions.
    assert routing_failure("Traceback (most recent call last):\n  ...\nKeyError: 'x'\n") is None
    assert routing_failure("") is None


# ------------------------------------------------------------------ t-route's output files
IDS = [3, 1, 2]                                             # t-route's order, not sorted
HOURS = [3600.0, 7200.0]


def _nc():
    return pytest.importorskip("netCDF4")


def write_stream_output(path, ids=IDS, hours=HOURS, flow_dims=("feature_id", "time")):
    """A file laid out like t-route's stream_output (one file, -1 stream_output_time)."""
    nc = _nc()
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("feature_id", len(ids))
        ds.createDimension("time", len(hours))
        fid = ds.createVariable("feature_id", "i8", ("feature_id",))
        fid[:] = ids
        t = ds.createVariable("time", "f8", ("time",))
        t.units = "seconds since 2015-12-01 00:00:00"
        t[:] = hours
        for k, name in enumerate(("flow", "velocity", "depth")):
            v = ds.createVariable(name, "f4", flow_dims, fill_value=-9999.0)
            data = np.array([[i * 10 + j + k / 10 for j in range(len(hours))] for i in ids],
                            dtype="f4")
            v[:] = data if flow_dims == ("feature_id", "time") else data.T
        if len(ids) > 1 and len(hours) > 1:
            ds["flow"][0, 1] = np.ma.masked                # a fill value
    return path


def write_chanobs(path, ids=(7, 5), hours=HOURS, time_major=True):
    nc = _nc()
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", None)
        ds.createDimension("feature_id", None)
        t = ds.createVariable("time", "f8", ("time",))
        t.units = "seconds since 2015-12-01 00:00:00"
        fid = ds.createVariable("feature_id", "i8", ("feature_id",))
        dims = ("time", "feature_id") if time_major else ("feature_id", "time")
        q = ds.createVariable("streamflow", "f4", dims, fill_value=-9999.0)
        if ids:
            t[:] = hours
            fid[:] = list(ids)
            data = np.array([[100 * i + j for i in ids] for j in range(len(hours))], dtype="f4")
            q[:] = data if time_major else data.T
    return path


def test_read_stream_output(tmp_path):
    df = routing.read_stream_output([write_stream_output(tmp_path / "troute_output_x.nc")])
    assert list(df.columns) == ["time", "feature_id", "flow", "velocity", "depth"]
    assert df["feature_id"].tolist() == [1, 1, 2, 2, 3, 3]          # sorted by segment, time
    assert df["time"].tolist() == [pd.Timestamp("2015-12-01 01:00"),
                                   pd.Timestamp("2015-12-01 02:00")] * 3
    assert df["flow"].tolist()[:4] == [10.0, 11.0, 20.0, 21.0]
    assert np.isnan(df["flow"].iloc[5])                             # segment 3, 02:00: fill value
    assert df["velocity"].iloc[0] == pytest.approx(10.1)
    assert df["depth"].iloc[0] == pytest.approx(10.2)


def test_read_stream_output_several_files_and_none(tmp_path):
    a = write_stream_output(tmp_path / "a.nc", ids=[1], hours=[3600.0])
    b = write_stream_output(tmp_path / "b.nc", ids=[1], hours=[7200.0])
    df = routing.read_stream_output([b, a])
    assert df["time"].dt.hour.tolist() == [1, 2]
    empty = routing.read_stream_output([])
    assert empty.empty and list(empty.columns) == ["time", "feature_id", "flow", "velocity",
                                                   "depth"]


def test_read_stream_output_rejects_another_layout(tmp_path):
    path = write_stream_output(tmp_path / "t.nc", flow_dims=("time", "feature_id"))
    with pytest.raises(ValueError, match="expected \\('feature_id', 'time'\\)"):
        routing.read_stream_output([path])


@pytest.mark.parametrize("time_major", [True, False])
def test_read_chanobs(tmp_path, time_major):
    df = routing.read_chanobs(write_chanobs(tmp_path / "Chanobs.nc", time_major=time_major))
    assert list(df.columns) == ["time", "feature_id", "streamflow"]
    assert df["feature_id"].tolist() == [7, 5, 7, 5]
    assert df["streamflow"].tolist() == [700.0, 500.0, 701.0, 501.0]
    assert df["time"].iloc[2] == pd.Timestamp("2015-12-01 02:00")


def test_read_chanobs_without_gages(tmp_path):
    df = routing.read_chanobs(write_chanobs(tmp_path / "Chanobs.nc", ids=()))
    assert df.empty
    assert df.dtypes.to_dict() == {"time": np.dtype("datetime64[ns]"),
                                   "feature_id": np.dtype("int64"),
                                   "streamflow": np.dtype("float64")}


def test_chanobs_path(tmp_path):
    cfg = tmp_path / "routing_config.yaml"
    cfg.write_text(yaml.safe_dump({"output_parameters": {"chanobs_output": {
        "chanobs_output_directory": "/runs/a/", "chanobs_filepath": "gages.nc"}}}))
    assert routing.chanobs_path(cfg) == Path("/runs/a/gages.nc")
    cfg.write_text(yaml.safe_dump({"output_parameters": {"chanobs_output": None}}))
    assert routing.chanobs_path(cfg) is None
    cfg.write_text("compute_parameters: {}\n")
    assert routing.chanobs_path(cfg) is None


# ------------------------------------------------------------------ RunResult
@pytest.fixture
def routed_run(tmp_path):
    run = tmp_path / "run"
    (run / "troute").mkdir(parents=True)
    write_stream_output(run / "troute/troute_output_201512010000.nc")
    write_chanobs(run / "Chanobs.nc")
    (run / "routing_config.yaml").write_text(yaml.safe_dump({"output_parameters": {
        "chanobs_output": {"chanobs_output_directory": str(run) + "/",
                           "chanobs_filepath": "Chanobs.nc"}}}))
    return RunResult(run)


def test_run_result_routing(routed_run):
    assert routed_run.routing_config == routed_run.run_dir / "routing_config.yaml"
    assert len(routed_run.routing()) == 6
    assert len(routed_run.chanobs()) == 4


@pytest.mark.parametrize("seg", [2, "2", "wb-2", "cat-2", "WB-2", " wb-2 "])
def test_run_result_segment(routed_run, seg):
    df = routed_run.segment(seg)
    assert df["feature_id"].tolist() == [2, 2]
    assert df.index.tolist() == [0, 1]


@pytest.mark.parametrize("seg", ["nex-2", "2x", "wb-", ""])
def test_run_result_segment_bad_id(routed_run, seg):
    with pytest.raises(ValueError, match="not a segment id"):
        routed_run.segment(seg)


def test_run_result_segment_not_routed(routed_run):
    with pytest.raises(KeyError, match="segments: \\[1, 2, 3\\]"):
        routed_run.segment("wb-99")


def test_run_result_without_routing(tmp_path):
    run = RunResult(tmp_path)
    with pytest.raises(FileNotFoundError, match="was the run routed"):
        run.routing()
    with pytest.raises(FileNotFoundError, match="Chanobs"):
        run.chanobs()
    (tmp_path / "troute").mkdir()
    (tmp_path / "troute/troute_output_x.csv").write_text("")
    with pytest.raises(FileNotFoundError, match="only stream_output_type '.nc'"):
        run.routing()
