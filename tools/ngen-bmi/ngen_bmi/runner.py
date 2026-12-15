"""Running the ngen binary and reading what it writes."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Union

import pandas as pd

from .registry import REPO_ROOT

__all__ = ["NgenRunError", "find_ngen", "find_partition_generator", "find_mpirun", "ngen_info",
           "required_features", "check_features", "scan_log", "partition_count",
           "generate_partitions", "run_ngen", "RunResult"]

PathLike = Union[str, Path]

# Formulation name -> the `ngen --info` flag the binary needs for it.
_FEATURE_FOR_FORMULATION = {
    "bmi_c": "NGEN_WITH_BMI_C",
    "bmi_fortran": "NGEN_WITH_BMI_FORTRAN",
    "bmi_python": "NGEN_WITH_PYTHON",
}

# ngen catches SetValue failures and only logs these (Bmi_Module_Formulation.cpp,
# set_initial_bmi_parameters); left alone, the run would silently use the default.
_SKIPPED = re.compile(r"Skipping parameter: *(\S+)|Cannot pass .*?, skipping *(\S+)")


class NgenRunError(RuntimeError):
    """ngen failed, or ran but ignored a parameter it was given."""

    def __init__(self, message: str, log: Optional[Path] = None):
        super().__init__(message)
        self.log = log


def _usable(p) -> bool:
    return bool(p) and Path(p).is_file() and os.access(p, os.X_OK)


def _find(what: str, explicit, candidates, hint: str) -> Path:
    """The first explicit ``(label, value)`` that is set (it must be usable), else a candidate."""
    for label, value in explicit:
        if value:
            if not _usable(value):
                raise FileNotFoundError(f"{what} from {label} not found or not executable: {value}")
            return Path(value).resolve()
    for c in candidates:
        if _usable(c):
            return Path(c).resolve()
    raise FileNotFoundError(f"no {what}: {hint}")


def find_ngen(ngen: Optional[PathLike] = None) -> Path:
    """The binary: ``ngen`` argument, then ``$NGEN_BIN``, ``cmake_build/ngen``, ``PATH``."""
    return _find("ngen binary", [("ngen=", ngen), ("NGEN_BIN", os.environ.get("NGEN_BIN"))],
                 [REPO_ROOT / "cmake_build" / "ngen", shutil.which("ngen")],
                 "pass ngen=, set NGEN_BIN, build cmake_build/ngen, or put ngen on PATH")


def find_partition_generator(ngen: Path) -> Path:
    """``$NGEN_PARTITION_GENERATOR``, then ``partitionGenerator`` next to ``ngen``, then ``PATH``.

    CMake builds it in the same directory as ngen (target ``partitionGenerator``).
    """
    return _find("partitionGenerator",
                 [("NGEN_PARTITION_GENERATOR", os.environ.get("NGEN_PARTITION_GENERATOR"))],
                 [Path(ngen).parent / "partitionGenerator", shutil.which("partitionGenerator")],
                 "set NGEN_PARTITION_GENERATOR, build it next to ngen (make -C commands build "
                 "TARGETS=\"ngen partitionGenerator\"), put it on PATH, or pass partition=")


def find_mpirun(mpirun: Optional[PathLike] = None) -> Path:
    """``mpirun`` argument, then ``$NGEN_MPIRUN``, then ``mpirun`` or ``mpiexec`` on ``PATH``."""
    return _find("MPI launcher", [("mpirun=", mpirun), ("NGEN_MPIRUN", os.environ.get("NGEN_MPIRUN"))],
                 [shutil.which("mpirun"), shutil.which("mpiexec")],
                 "install MPI (openmpi-bin), pass mpirun= or set NGEN_MPIRUN")


@lru_cache(maxsize=None)
def ngen_info(ngen: Path) -> Dict[str, str]:
    """The ``NAME: VALUE`` lines of ``ngen --info`` (e.g. ``NGEN_WITH_BMI_C: ON``)."""
    out = subprocess.run([str(ngen), "--info"], capture_output=True, text=True, timeout=60)
    info = {}
    for line in (out.stdout + out.stderr).splitlines():
        m = re.match(r"\s*(NGEN_\w+):\s*(\S+)", line)
        if m:
            info[m.group(1)] = m.group(2)
    if not info:
        raise NgenRunError(f"`{ngen} --info` printed no build flags; is it an ngen binary?")
    return info


def required_features(realization: Dict, hydrofabric_paths: Iterable[Path]) -> List[str]:
    """The ``ngen --info`` flags this realization and hydrofabric need."""
    need = set()

    def visit(formulations):
        for form in formulations:
            if form.get("name") == "bmi_multi":
                visit(form.get("params", {}).get("modules", []))
            elif form.get("name") in _FEATURE_FOR_FORMULATION:
                need.add(_FEATURE_FOR_FORMULATION[form["name"]])

    blocks = [realization.get("global", {})] + list(realization.get("catchments", {}).values())
    for block in blocks:
        visit(block.get("formulations", []))
        if (block.get("forcing") or {}).get("provider") == "NetCDF":
            need.add("NGEN_WITH_NETCDF")
    if "routing" in realization:
        need.add("NGEN_WITH_ROUTING")
    if any(Path(p).suffix.lower() == ".gpkg" for p in hydrofabric_paths):
        need.add("NGEN_WITH_SQLITE")
    return sorted(need)


def check_features(ngen: Path, needed: Sequence[str]) -> None:
    info = ngen_info(ngen)
    missing = [f for f in needed if info.get(f, "OFF").upper() != "ON"]
    if not missing:
        return
    msg = f"{ngen} was built without {', '.join(missing)}, which this realization needs"
    if "NGEN_WITH_ROUTING" in missing:
        msg += "; run(drop_routing=True) runs without the realization's routing block"
    raise NgenRunError(msg)


def scan_log(text: str) -> List[str]:
    """Parameter names ngen logged as skipped."""
    return [a or b for a, b in _SKIPPED.findall(text)]


def _tail(path: Path, n: int = 50) -> str:
    with open(path, errors="replace") as fh:
        return "".join(deque(fh, maxlen=n))


def partition_count(path: PathLike) -> int:
    """How many partitions (and so MPI ranks) a partition config defines."""
    try:
        with open(path) as fh:
            parts = json.load(fh)["partitions"]
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise ValueError(f"{path} is not an ngen partition config: {err}") from err
    if not isinstance(parts, list) or not parts:
        raise ValueError(f"{path} has no partitions")
    return len(parts)


def generate_partitions(generator: Path, hydrofabric, out_path: Path, nprocs: int,
                        log_path: Path, timeout: Optional[float] = None) -> Path:
    """Split the whole hydrofabric into ``nprocs`` partitions with ngen's partitionGenerator."""
    cmd = [str(generator), str(hydrofabric.catchments), str(hydrofabric.nexus), str(out_path),
           str(nprocs), "", ""]
    with open(log_path, "w") as log:
        log.write("$ " + " ".join(cmd) + "\n")
        log.flush()
        proc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    if proc.returncode != 0 or not Path(out_path).is_file():
        raise NgenRunError(f"partitionGenerator exited with status {proc.returncode}; last lines "
                           f"of {log_path}:\n" + _tail(log_path), log_path)
    return Path(out_path)


def _python_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """``env`` (default: this process's) with the running venv made visible to ngen.

    A Python-enabled ngen (embedded Python, t-route routing) finds its packages
    only through ``VIRTUAL_ENV``, whose site-packages it adds to ``sys.path``,
    and through ``PATH``, where the venv's ``bin/`` must come first so the
    embedded interpreter starts as the venv's python. A script started as
    ``.venv-linux/bin/python script.py``, without activating the venv, has neither,
    and ngen would abort at startup (``No module named 'numpy'``). A ``VIRTUAL_ENV``
    that is already set is kept,
    as it is by the image's ``ngen`` wrapper.
    """
    env = dict(os.environ if env is None else env)
    if not env.get("VIRTUAL_ENV") and sys.prefix != sys.base_prefix:
        env["VIRTUAL_ENV"] = sys.prefix
        env["PATH"] = os.pathsep.join(p for p in (str(Path(sys.prefix) / "bin"), env.get("PATH")) if p)
    return env


def _mpi_env(nprocs: int) -> Dict[str, str]:
    """Open MPI settings a container run needs; other MPI implementations ignore them."""
    env = dict(os.environ)
    if hasattr(os, "geteuid") and os.geteuid() == 0:     # the devcontainer runs as root
        env.setdefault("OMPI_ALLOW_RUN_AS_ROOT", "1")
        env.setdefault("OMPI_ALLOW_RUN_AS_ROOT_CONFIRM", "1")
    if nprocs > (os.cpu_count() or 1):
        env.setdefault("OMPI_MCA_rmaps_base_oversubscribe", "1")
    return env


def run_ngen(ngen: Path, hydrofabric, realization_path: Path, log_path: Path, cwd: Path,
             timeout: Optional[float] = None, *, nprocs: Optional[int] = None,
             partition: Optional[Path] = None, mpirun: Optional[PathLike] = None) -> None:
    """Run ngen on every catchment and nexus; output and errors go to ``log_path``.

    With ``nprocs > 1`` ngen runs under ``mpirun -n nprocs`` with the partition
    config ``partition``; the output of every rank goes to the same log.
    """
    cmd = [str(ngen), str(hydrofabric.catchments), "all", str(hydrofabric.nexus), "all",
           str(realization_path)]
    env = _python_env()
    if nprocs is not None and nprocs > 1:
        if partition is None:
            raise ValueError("a parallel run needs a partition config")
        cmd = [str(find_mpirun(mpirun)), "-n", str(nprocs)] + cmd + [str(partition)]
        env = _python_env(_mpi_env(nprocs))
    with open(log_path, "w") as log:
        log.write("$ " + " ".join(cmd) + f"\n# cwd: {cwd}\n")
        log.flush()
        proc = subprocess.run(cmd, cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT,
                              timeout=timeout, env=env)
    if proc.returncode != 0:
        raise NgenRunError(f"ngen exited with status {proc.returncode}; last lines of {log_path}:\n"
                           + _tail(log_path), log_path)
    skipped = scan_log(log_path.read_text(errors="replace"))
    if skipped:
        raise NgenRunError(f"ngen skipped parameter(s) {', '.join(sorted(set(skipped)))}: their "
                           f"values were not applied, so the results are not what was asked for. "
                           f"See {log_path}", log_path)


class RunResult:
    """The outputs of one run in ``run_dir``, read when asked for."""

    def __init__(self, run_dir: PathLike):
        self.run_dir = Path(run_dir)
        self.realization = self.run_dir / "realization.json"
        self.log = self.run_dir / "ngen.log"

    def __repr__(self) -> str:
        return f"<RunResult {self.run_dir}>"

    def catchment_ids(self) -> List[str]:
        return sorted(p.stem for p in self.run_dir.glob("cat-*.csv"))

    def nexus_ids(self) -> List[str]:
        return sorted(p.name[: -len("_output.csv")] for p in self.run_dir.glob("nex-*_output.csv"))

    def catchment(self, catchment_id: str) -> pd.DataFrame:
        """``<id>.csv``: a header row, then ``Time Step, Time`` and the output variables."""
        path = self.run_dir / f"{catchment_id}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"no output for {catchment_id} in {self.run_dir}")
        df = pd.read_csv(path)
        df.columns = [c.strip() for c in df.columns]
        if "Time" in df.columns:
            df["Time"] = pd.to_datetime(df["Time"])
        return df

    def nexus(self, nexus_id: str) -> pd.DataFrame:
        """``<id>_output.csv``: no header; ``time_index, time, flow`` (SurfaceLayer.cpp)."""
        path = self.run_dir / f"{nexus_id}_output.csv"
        if not path.is_file():
            raise FileNotFoundError(f"no output for {nexus_id} in {self.run_dir}")
        df = pd.read_csv(path, header=None, names=["time_index", "time", "flow"],
                         skipinitialspace=True)
        df["time"] = pd.to_datetime(df["time"])
        return df
