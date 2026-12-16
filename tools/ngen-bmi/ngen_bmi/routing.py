"""The per-run t-route configuration, and reading what t-route writes.

ngen runs t-route after the catchment simulation (on MPI rank 0), from the
YAML file the realization's ``routing.t_route_config_file_with_path`` names.
:func:`write_routing_config` writes a copy of that YAML for one run:

- input paths (hydrofabric, level-pool file, DA folders, ...) are made
  absolute against the project root, because ngen runs with ``root`` as its
  working directory;
- t-route reads the nexus outputs from the run directory, and the output
  folders t-route's config schema defines (Chanobs, lakeout, CSV, parquet,
  restart, log, ...) are moved there, so t-route writes nothing to ``root``, which
  may be read-only. A key t-route adds later is not known here;
- ``start_datetime``, ``nts`` and ``qts_subdivisions`` come from the
  realization's ``time`` block, so they cannot disagree with the simulation;
- a ``stream_output`` block makes t-route write flow, velocity and depth for
  every segment into one NetCDF file under ``<run_dir>/troute``.
"""

from __future__ import annotations

import copy
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

import numpy as np
import pandas as pd

__all__ = ["ROUTING_CONFIG", "STREAM_OUTPUT_DIR", "routing_timesteps", "build_routing_config",
           "write_routing_config", "read_stream_output", "chanobs_path", "read_chanobs"]

PathLike = Union[str, Path]

ROUTING_CONFIG = "routing_config.yaml"      # the per-run copy, in run_dir
STREAM_OUTPUT_DIR = "troute"                # stream_output_directory, under run_dir

# Input files and folders in t-route's config schema (troute/config/*.py),
# relative to where ngen starts. Other keys are left alone: chanobs_filepath,
# for one, is relative to chanobs_output_directory, and qlat_files to
# qlat_input_folder (run_dir).
_INPUT_PATH_KEYS = frozenset({
    # network_topology_parameters
    "geo_file_path", "mask_file_path", "level_pool_waterbody_parameter_file_path",
    "preprocess_source_file", "flowpath_edge_list",
    # compute_parameters: restart, hybrid, forcing, data assimilation
    "lite_channel_restart_file", "lite_waterbody_restart_file", "wrf_hydro_channel_restart_file",
    "wrf_hydro_channel_ID_crosswalk_file", "wrf_hydro_waterbody_restart_file",
    "wrf_hydro_waterbody_ID_crosswalk_file", "wrf_hydro_waterbody_crosswalk_filter_file",
    "diffusive_domain", "topobathy_domain", "refactored_domain", "refactored_topobathy_domain",
    "coastal_boundary_domain", "coastal_boundary_input_file", "gage_segID_crosswalk_file",
    "lastobs_file", "da_from_feather", "reservoir_rfc_forecasts_time_series_path",
    "reservoir_parameter_file", "usgs_timeslices_folder", "usace_timeslices_folder",
    "canada_timeslices_folder", "LakeOntario_outflow", "reservoir_rfc_timeseries_folder",
    "gage_lakeID_crosswalk_file",
    # output_parameters: inputs that live there
    "wrf_hydro_channel_output_source_folder", "wrf_hydro_channel_restart_source_directory",
    "parity_check_input_folder", "validation_files", "mask_output",
})
# Output folders in t-route's config schema: moved to run_dir when set.
# log_directory (log_parameters) gets LOG_<time>.log and kernelTalks.log.
_OUTPUT_DIR_KEYS = frozenset({
    "chanobs_output_directory", "lakeout_output", "lastobs_output", "csv_output_folder",
    "parquet_output_folder", "lite_restart_output_directory", "wrf_hydro_restart_dir",
    "preprocess_output_folder", "log_directory",
})
# Output files: moved to run_dir (same file name) when set.
_OUTPUT_FILE_KEYS = frozenset({"test_output"})

_NGEN_TIME = "%Y-%m-%d %H:%M:%S"            # realization time block
_TROUTE_TIME = "%Y-%m-%d_%H:%M:%S"          # restart_parameters.start_datetime


def _yaml():
    try:
        import yaml
    except ImportError as err:                              # pragma: no cover
        raise ImportError("a routed run needs PyYAML (pip install pyyaml)") from err
    return yaml


def _netcdf4():
    try:
        import netCDF4
    except ImportError as err:                              # pragma: no cover
        raise ImportError("reading t-route output needs netCDF4 (make -C commands "
                          "install-troute installs it)") from err
    return netCDF4


def _time(time_block: Mapping[str, Any]) -> Tuple[datetime, datetime, int]:
    """``start_time``, ``end_time`` and ``output_interval`` of a realization's time block."""
    try:
        start = datetime.strptime(str(time_block["start_time"]), _NGEN_TIME)
        end = datetime.strptime(str(time_block["end_time"]), _NGEN_TIME)
        interval = int(time_block["output_interval"])
    except (KeyError, TypeError) as err:
        raise ValueError(f"a routed run needs the realization's time block to have start_time, "
                         f"end_time and output_interval ({type(err).__name__}: {err})") from err
    return start, end, interval


def routing_timesteps(time_block: Mapping[str, Any], dt: int) -> int:
    """t-route's ``nts``: routing steps of ``dt`` seconds over the realization's period.

    ngen's ``end_time`` is inclusive: 00:00 to 23:00 hourly gives 24 outputs, so
    the period t-route routes is ``outputs * output_interval`` seconds.
    """
    start, end, interval = _time(time_block)
    dt = int(dt)
    span = int((end - start).total_seconds())
    if interval <= 0 or dt <= 0:
        raise ValueError(f"output_interval ({interval}) and t-route dt ({dt}) must be positive")
    if span < 0:
        raise ValueError(f"end_time {time_block['end_time']} is before start_time "
                         f"{time_block['start_time']}")
    if span % interval:
        raise ValueError(f"the period {time_block['start_time']} to {time_block['end_time']} is "
                         f"not a whole number of output intervals ({interval} s)")
    if interval % dt:
        raise ValueError(f"t-route dt ({dt} s) must divide the realization's output_interval "
                         f"({interval} s): each ngen output is routed in whole t-route steps")
    return (span // interval + 1) * interval // dt


def _stream_frequency(interval: int) -> int:
    """Minutes between stream_output values: a multiple of the ngen output
    interval, and at least 5 (t-route's minimum)."""
    step = interval // math.gcd(interval, 60)           # minutes in lcm(interval, 60 s)
    return step * math.ceil(5 / step)


def _cpu_count() -> int:
    if hasattr(os, "sched_getaffinity"):                # honours affinity and container limits
        return len(os.sched_getaffinity(0)) or 1
    return os.cpu_count() or 1


def _absolute(value: Any, root: Path) -> Any:
    if isinstance(value, list):
        return [_absolute(v, root) for v in value]
    if not isinstance(value, str) or not value.strip():
        return value
    p = Path(value.strip())
    return str(p) if p.is_absolute() else str((root / p).resolve())


def _relocate(node: Any, root: Path, run_dir: Path) -> None:
    """Input paths absolute against ``root``; output folders and files into ``run_dir``."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _INPUT_PATH_KEYS:
                node[key] = _absolute(value, root)
            elif key in _OUTPUT_DIR_KEYS and isinstance(value, str) and value.strip():
                node[key] = str(run_dir) + "/"
            elif key in _OUTPUT_FILE_KEYS and isinstance(value, str) and value.strip():
                node[key] = str(run_dir / Path(value.strip()).name)
            else:
                _relocate(value, root, run_dir)
    elif isinstance(node, list):
        for item in node:
            _relocate(item, root, run_dir)


def _merge(base: Dict, extra: Mapping) -> Dict:
    """``extra`` merged into ``base`` (nested dicts merged, everything else replaced)."""
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def _section(parent: Dict, key: str) -> Dict:
    """``parent[key]`` as a dict, created if missing or empty (YAML ``key:`` is None)."""
    if not isinstance(parent.get(key), dict):
        parent[key] = {}
    return parent[key]


def build_routing_config(src: PathLike, run_dir: PathLike, root: PathLike,
                         time_block: Mapping[str, Any],
                         overrides: Optional[Mapping[str, Any]] = None) -> Dict:
    """t-route's config for one run in ``run_dir``, without writing anything.

    ``src`` (relative paths: against ``root``) is the realization's t-route
    YAML. ``overrides`` is merged in as nested dicts (e.g.
    ``{"compute_parameters": {"cpu_pool": 2}}``). The derived keys are worked
    out from the merged config, so an override of ``dt`` gives a matching
    ``nts``; a key given in ``overrides`` is kept as given, derived or not.
    ``cpu_pool`` is capped at the CPUs this process may use.
    """
    yaml = _yaml()
    root = Path(root).resolve()
    run_dir = Path(run_dir).resolve()
    src = Path(src)
    if not src.is_absolute():
        src = root / src
    if not src.is_file():
        raise FileNotFoundError(f"t-route config not found: {src}")
    cfg = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"{src} is not a t-route config (a YAML mapping)")
    overrides = copy.deepcopy(dict(overrides or {}))
    _relocate(overrides, root, run_dir)                     # same path rules for overrides
    _merge(cfg, overrides)
    _relocate(cfg, root, run_dir)
    start, _, interval = _time(time_block)

    compute = _section(cfg, "compute_parameters")
    forcing = _section(compute, "forcing_parameters")
    restart = _section(compute, "restart_parameters")
    dt = int(forcing.get("dt") or 300)
    forcing["dt"] = dt
    forcing["nts"] = routing_timesteps(time_block, dt)
    forcing["qts_subdivisions"] = interval // dt            # t-route steps per ngen output
    restart["start_datetime"] = start.strftime(_TROUTE_TIME)
    # ngen writes the nexus outputs to output_root, which is run_dir.
    forcing["qlat_input_folder"] = str(run_dir)
    forcing["binary_nexus_file_folder"] = str(run_dir)
    forcing.setdefault("qlat_file_pattern_filter", "nex-*")

    out = _section(cfg, "output_parameters")
    stream = _section(out, "stream_output")
    stream["stream_output_directory"] = str(run_dir / STREAM_OUTPUT_DIR)
    stream.setdefault("stream_output_time", -1)                 # one file for the whole run
    stream.setdefault("stream_output_type", ".nc")
    stream["stream_output_internal_frequency"] = _stream_frequency(interval)

    _merge(cfg, overrides)                                      # what was asked for wins
    if compute.get("cpu_pool"):
        compute["cpu_pool"] = max(1, min(int(compute["cpu_pool"]), _cpu_count()))
    dt = int(forcing.get("dt") or 300)
    freq = int(stream["stream_output_internal_frequency"])
    if freq < 5 or (freq * 60) % dt:
        raise ValueError(f"stream_output_internal_frequency is {freq} minutes; t-route needs at "
                         f"least 5 and a multiple of dt ({dt} s)")
    return cfg


def write_routing_config(src: PathLike, run_dir: PathLike, root: PathLike,
                         time_block: Mapping[str, Any],
                         overrides: Optional[Mapping[str, Any]] = None) -> Path:
    """Write :func:`build_routing_config` to ``<run_dir>/routing_config.yaml``; return its path.

    Old t-route stream output in ``<run_dir>/troute`` is removed, so a reused
    run directory does not mix two runs.
    """
    cfg = build_routing_config(src, run_dir, root, time_block, overrides)
    run_dir = Path(run_dir).resolve()
    stream_dir = run_dir / STREAM_OUTPUT_DIR
    stream_dir.mkdir(parents=True, exist_ok=True)
    for old in stream_dir.iterdir():
        if old.is_file() and old.name.startswith("troute_output_"):
            old.unlink()
    path = run_dir / ROUTING_CONFIG
    path.write_text(_yaml().safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _times(var, netCDF4) -> pd.DatetimeIndex:
    values = netCDF4.num2date(np.ma.filled(var[:], np.nan), var.units,
                              only_use_cftime_datetimes=False, only_use_python_datetimes=True)
    return pd.DatetimeIndex(pd.to_datetime(list(values)))


def _float_values(var) -> np.ndarray:
    """A variable as float64, with fill values as NaN."""
    return np.ma.filled(np.ma.asarray(var[:], dtype="float64"), np.nan)


def read_stream_output(paths: List[Path]) -> pd.DataFrame:
    """t-route ``stream_output`` NetCDF files as one long table.

    Columns ``time, feature_id, flow, velocity, depth``. t-route labels each
    value with the end of its interval (the first is ``start_time + interval``).
    """
    netCDF4 = _netcdf4()
    frames = []
    for path in paths:
        with netCDF4.Dataset(path) as ds:
            times = _times(ds["time"], netCDF4)
            ids = np.asarray(ds["feature_id"][:], dtype="int64")
            data = {"time": np.tile(times.values, len(ids)),        # feature-major, as stored
                    "feature_id": np.repeat(ids, len(times))}
            for name in ("flow", "velocity", "depth"):
                if ds[name].dimensions != ("feature_id", "time"):
                    raise ValueError(f"{path}: {name} has dimensions {ds[name].dimensions}, "
                                     f"expected ('feature_id', 'time')")
                data[name] = _float_values(ds[name]).reshape(-1)
            frames.append(pd.DataFrame(data))
    if not frames:
        return pd.DataFrame(columns=["time", "feature_id", "flow", "velocity", "depth"])
    df = pd.concat(frames, ignore_index=True)
    return df.sort_values(["feature_id", "time"], ignore_index=True)


def chanobs_path(routing_config: PathLike) -> Optional[Path]:
    """Where a t-route config sends its Chanobs file, or ``None`` if it writes none."""
    cfg = _yaml().safe_load(Path(routing_config).read_text(encoding="utf-8")) or {}
    chanobs = (cfg.get("output_parameters") or {}).get("chanobs_output")
    if not isinstance(chanobs, dict) or not chanobs.get("chanobs_output_directory"):
        return None
    return Path(chanobs["chanobs_output_directory"]) / (chanobs.get("chanobs_filepath")
                                                        or "Chanobs.nc")


def read_chanobs(path: Path) -> pd.DataFrame:
    """t-route's ``Chanobs.nc`` (flow at gaged segments): ``time, feature_id, streamflow``.

    Empty when the hydrofabric has no gages (``rl_gages``) in the routed network.
    """
    netCDF4 = _netcdf4()
    with netCDF4.Dataset(path) as ds:
        if not len(ds.dimensions["feature_id"]):
            return pd.DataFrame({"time": pd.Series(dtype="datetime64[ns]"),
                                 "feature_id": pd.Series(dtype="int64"),
                                 "streamflow": pd.Series(dtype="float64")})
        ids = np.asarray(ds["feature_id"][:], dtype="int64")
        times = _times(ds["time"], netCDF4)
        flow = ds["streamflow"]
        values = _float_values(flow)
        if flow.dimensions[0] == "feature_id":
            values = values.T                                      # to time-major
        return pd.DataFrame({"time": np.repeat(times.values, len(ids)),
                             "feature_id": np.tile(ids, len(times)),
                             "streamflow": values.reshape(-1)})
