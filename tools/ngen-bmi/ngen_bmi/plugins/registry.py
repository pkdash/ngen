"""Installed plugins: where they live, installing, listing, removing, and preparing runs.

A plugin folder (``plugins_dir()/<name>/``) holds a copy of the plugin file, the
files it names (catalog, codec, prep requirements), ``install.json`` (source,
prefix, library, wrapper) and the logs of its build and prep environment.
"""

from __future__ import annotations

import datetime
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Union

from .. import registry as builtin_registry
from .. import runner
from .commands import fill, fill_one, run_streaming
from .runspec import RunSpec, _ids
from .schema import PLUGIN_FILE, RUN_FILE, PluginError, PluginFile, PluginWarning, json_schema, \
    load_plugin_file

__all__ = ["INSTALL_RECORD", "NAME_PATTERN", "Plugin", "plugins_dir", "install", "installed", "get", "remove",
           "schema", "prepare", "bmi_type_problem", "builtin_names", "copied_files"]

PathLike = Union[str, Path]
INSTALL_RECORD = "install.json"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")   # as the schema's name

# ngen --info flag each BMI type needs; bmi_c++ is compiled into every ngen.
_FLAG_FOR_TYPE = dict(runner._FEATURE_FOR_FORMULATION)


def plugins_dir() -> Path:
    """``$NGEN_PLUGINS_DIR``, else ``${XDG_DATA_HOME:-~/.local/share}/ngen/plugins``."""
    explicit = os.environ.get("NGEN_PLUGINS_DIR")
    if explicit:
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or "~/.local/share"
    return Path(base).expanduser() / "ngen" / "plugins"


@dataclass(frozen=True)
class Plugin:
    """An installed plugin, as read from its plugin folder."""

    name: str
    folder: Path
    file: PluginFile
    source: Path
    prefix: Optional[Path]
    library: Path
    wrapper_class: Optional[str]

    def __repr__(self) -> str:
        return f"<Plugin {self.name} {self.file.bmi.type} {self.library}>"

    def catalog_path(self) -> Optional[Path]:
        """The plugin folder's copy of the parameter catalog, if the plugin has one."""
        params = self.file.parameters
        return self.folder / params.catalog if params is not None else None

    def codec_path(self) -> Optional[Path]:
        """The plugin folder's copy of the codec's ``.py`` file, if the plugin has one."""
        return self.folder / self.file.codec.split(":", 1)[0] if self.file.codec else None

    def match_names(self) -> Set[str]:
        """Lower-cased ``model_type_name`` and aliases: realization modules with these are ours."""
        bmi = self.file.bmi
        return {n.lower() for n in [bmi.model_type_name, *bmi.aliases]}


def copied_files(file: PluginFile) -> List[str]:
    """The files the plugin file names, relative to its folder (copied at install)."""
    names = []
    if file.parameters is not None:
        names.append(file.parameters.catalog)
    if file.codec:
        names.append(file.codec.split(":", 1)[0])
    if file.prepare is not None and file.prepare.requirements:
        names.append(file.prepare.requirements)
    return names


def builtin_names() -> Set[str]:
    """Names of ngen_bmi's built-in models (``wrappers.json`` keys); empty if it is not found."""
    try:
        return set(builtin_registry.load_registry())
    except OSError:
        return set()


def bmi_type_problem(bmi_type: str, ngen: Optional[PathLike] = None) -> Optional[str]:
    """Why ngen (``ngen``, else the one :func:`runner.find_ngen` finds) cannot load this BMI type.

    No ngen, or a failing ``ngen --info``, is a :class:`PluginWarning`, not a problem.
    """
    try:
        ngen = runner.find_ngen(ngen)
        info = runner.ngen_info(ngen)
    except Exception as e:  # no binary, not executable, --info failed or printed nothing
        warnings.warn(f"no usable ngen binary, so the BMI type {bmi_type} was not checked "
                      f"against it: {e}", PluginWarning, stacklevel=3)
        return None
    flag = _FLAG_FOR_TYPE.get(bmi_type)
    if flag is None or info.get(flag) == "ON":
        return None
    return (f"{ngen} cannot load {bmi_type} models: `ngen --info` shows {flag}: "
            f"{info.get(flag, 'missing')}; rebuild ngen with it ON")


def _plugin_file_path(path: PathLike) -> Path:
    path = Path(path).expanduser().resolve()
    return path / PLUGIN_FILE if path.is_dir() else path


def _library(file: PluginFile, prefix: Optional[Path], source: Path) -> Path:
    if prefix is None and "${prefix}" in file.bmi.library:
        raise PluginError(f"{file.name}: bmi.library {file.bmi.library!r} uses ${{prefix}}, but "
                          "the plugin has no build section; pass the install prefix "
                          "(install(prefix=...) or --prefix)")
    values = {"prefix": str(prefix) if prefix else "", "source": str(source)}
    return Path(fill_one(file.bmi.library, values, where="bmi.library")).resolve()


def _values(file: PluginFile, prefix: Optional[Path], source: Path) -> Dict[str, str]:
    """Placeholder values outside a prepare command."""
    return {"prefix": str(prefix) if prefix else "", "source": str(source),
            "library": str(_library(file, prefix, source)), "python": sys.executable}


def _missing_libraries(library: Path) -> List[str]:
    """``ldd``'s "not found" lines for the library (Linux only; empty elsewhere)."""
    ldd = shutil.which("ldd")
    if not sys.platform.startswith("linux") or ldd is None:
        return []
    out = subprocess.run([ldd, str(library)], capture_output=True, text=True)
    return [line.strip() for line in out.stdout.splitlines() if "not found" in line]


def _install_wrapper(file: PluginFile, folder: Path, values: Dict[str, str],
                     source: Path) -> Optional[str]:
    """pip-install and import the wrapper; any failure is a warning and returns None."""
    wrapper = file.wrapper
    if wrapper.requirement:
        try:
            env = {k: fill_one(v, values, where=f"wrapper.build_env.{k}")
                   for k, v in wrapper.build_env.items()}
            pip = [sys.executable, "-m", "pip", "install"]
            # pip keeps an installed wrapper ("already satisfied"), which would stay compiled
            # against the library this install may just have rebuilt: rebuild it (no cached
            # wheel), then install its dependencies as usual.
            run_streaming(pip + ["--force-reinstall", "--no-deps", "--no-cache-dir",
                                 wrapper.requirement],
                          cwd=source, log=folder / "wrapper-install.log", env=env)
            run_streaming(pip + [wrapper.requirement],
                          cwd=source, log=folder / "wrapper-deps.log", env=env)
        except PluginError as e:
            warnings.warn(f"{file.name}: its Python wrapper did not install, so Project uses it "
                          f"config-only: {e}", PluginWarning, stacklevel=3)
            return None
    module, cls = wrapper.import_.split(":")
    try:
        importlib.invalidate_caches()
        getattr(importlib.import_module(module), cls)
    except Exception as e:  # ImportError, AttributeError, or an error in the module itself
        warnings.warn(f"{file.name}: its Python wrapper {wrapper.import_} does not import "
                      f"({type(e).__name__}: {e}), so Project uses it config-only",
                      PluginWarning, stacklevel=3)
        return None
    return wrapper.import_


def install(path: PathLike, *, prefix: Optional[PathLike] = None, source: Optional[PathLike] = None,
            build: bool = True, wrapper: bool = True) -> Plugin:
    """Build a model and register its plugin in :func:`plugins_dir`.

    ``path`` is a model repo holding ``ngen-plugin.json``, or a plugin file.
    ``source`` is the model checkout the build runs in (default: the plugin
    file's folder); ``prefix`` overrides ``build.prefix``. ``build=False`` skips
    the build command, so the library must already exist. ``wrapper=False``
    skips the Python wrapper. Re-installing replaces the plugin folder's record.
    """
    file_path = _plugin_file_path(path)
    file = load_plugin_file(file_path)
    file_dir = file_path.parent
    src = Path(source).expanduser().resolve() if source is not None else file_dir
    if not src.is_dir():
        raise PluginError(f"source folder not found: {src}")
    if file.name in builtin_names():
        raise PluginError(f"plugin name {file.name!r} is a built-in ngen_bmi model; "
                          "choose another name")
    problem = bmi_type_problem(file.bmi.type)
    if problem:
        raise PluginError(problem)
    for rel in copied_files(file):
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise PluginError(f"{file_path}: {rel} must be a path inside {file_dir} (it is "
                              "copied into the plugin folder)")
        if not (file_dir / rel).is_file():
            raise PluginError(f"{file_path}: names {rel}, which is not in {file_dir}")

    if prefix is not None:
        pre: Optional[Path] = Path(prefix).expanduser().resolve()
    elif file.build is not None:
        pre = Path(file.build.prefix).expanduser().resolve()
    else:
        pre = None
    values = _values(file, pre, src)
    library = Path(values["library"])

    folder = plugins_dir() / file.name
    folder.mkdir(parents=True, exist_ok=True)
    if file.build is not None and build:
        cmd = fill(file.build.command, values)
        env = {k: fill_one(v, values, where=f"build.env.{k}") for k, v in file.build.env.items()}
        print(f"Building {file.name} in {src} (prefix {pre}); log: {folder / 'install.log'}",
              flush=True)
        run_streaming(cmd, cwd=src, log=folder / "install.log", env=env)
    if not library.is_file():
        raise PluginError(f"{file.name}: library not found after install: {library}"
                          + ("" if build and file.build else
                             " (build it first, or install with the build)"))
    missing = _missing_libraries(library)
    if missing:
        raise PluginError(f"{library} needs libraries the loader cannot find:\n  "
                          + "\n  ".join(missing))

    old_requirements = _read_bytes(folder / file.prepare.requirements) \
        if file.prepare is not None and file.prepare.requirements else None
    shutil.copy2(file_path, folder / PLUGIN_FILE)
    for rel in copied_files(file):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file_dir / rel, folder / rel)
    if file.prepare is not None and file.prepare.requirements and \
            _read_bytes(folder / file.prepare.requirements) != old_requirements:
        shutil.rmtree(folder / "venv", ignore_errors=True)   # rebuilt by the next prepare

    wrapper_class = None
    if wrapper and file.wrapper is not None:
        wrapper_class = _install_wrapper(file, folder, values, src)
    record = {"source": str(src), "prefix": str(pre) if pre else None, "library": str(library),
              "wrapper_class": wrapper_class,
              "installed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    (folder / INSTALL_RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return _load(folder)


def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _load(folder: Path) -> Plugin:
    file = load_plugin_file(folder / PLUGIN_FILE)
    if file.name != folder.name:
        raise PluginError(f"{folder}: holds plugin {file.name!r}, not {folder.name!r}")
    try:
        record = json.loads((folder / INSTALL_RECORD).read_text(encoding="utf-8"))
        prefix = record["prefix"]
        return Plugin(name=file.name, folder=folder, file=file, source=Path(record["source"]),
                      prefix=Path(prefix) if prefix else None, library=Path(record["library"]),
                      wrapper_class=record.get("wrapper_class"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise PluginError(f"{folder}: no usable {INSTALL_RECORD} ({e}); re-install the plugin") \
            from None


def installed() -> Dict[str, Plugin]:
    """Every installed plugin by name; an unusable folder is a warning and is skipped."""
    root = plugins_dir()
    if not root.is_dir():
        return {}
    builtins = builtin_names()
    found: Dict[str, Plugin] = {}
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            if not (folder / PLUGIN_FILE).is_file():
                raise PluginError(f"{folder}: not an installed plugin (no {PLUGIN_FILE}; "
                                  "a failed install leaves only its log)")
            plugin = _load(folder)
            if plugin.name in builtins:
                raise PluginError(f"{folder}: plugin name {plugin.name!r} is a built-in model")
        except PluginError as e:
            warnings.warn(f"skipping plugin folder {folder.name}: {e}", PluginWarning,
                          stacklevel=2)
            continue
        found[plugin.name] = plugin
    return found


def _folder(name: str) -> Path:
    """The plugin folder for ``name``; a name that is not a plugin name is an error."""
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise PluginError(f"{name!r} is not a plugin name (lowercase letters, digits and _, "
                          "starting with a letter)")
    return plugins_dir() / name


def get(name: str) -> Plugin:
    """The installed plugin ``name``."""
    folder = _folder(name)
    if not (folder / PLUGIN_FILE).is_file():
        have = ", ".join(sorted(installed())) or "none"
        raise PluginError(f"no installed plugin {name!r} in {plugins_dir()} (installed: {have})")
    return _load(folder)


def remove(name: str) -> None:
    """Delete the plugin folder (not the model's source or its built library)."""
    folder = _folder(name)
    if not folder.is_dir():
        raise PluginError(f"no installed plugin {name!r} in {plugins_dir()}")
    shutil.rmtree(folder)


def schema() -> dict:
    """The JSON Schema of the plugin file."""
    return json_schema()


# --- prepare -------------------------------------------------------------------------------------

def _version(text: str) -> tuple:
    return tuple(int(p) for p in text.strip().split("."))


def _python_version(python: str) -> tuple:
    out = subprocess.run([python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                         capture_output=True, text=True)
    return _version(out.stdout) if out.returncode == 0 and out.stdout.strip() else ()


def _prep_python(plugin: Plugin) -> str:
    """The interpreter of the plugin's prep environment, made once in ``<plugin folder>/venv``."""
    prep = plugin.file.prepare
    venv = plugin.folder / "venv"
    python = venv / "bin" / "python"
    ready = venv / ".ngen-ready"
    req = plugin.folder / prep.requirements if prep.requirements else None
    # What the environment was made for: a changed python or requirements file remakes it.
    key = json.dumps({"python": prep.python,
                      "requirements": req.read_text(encoding="utf-8") if req else None})
    if ready.is_file() and python.exists() and ready.read_text(encoding="utf-8") == key:
        return str(python)
    shutil.rmtree(venv, ignore_errors=True)
    uv = shutil.which("uv")
    print(f"Making the {plugin.name} prep environment in {venv}", flush=True)
    try:
        if uv:
            cmd = [uv, "venv", str(venv)] + (["--python", prep.python] if prep.python else [])
            run_streaming(cmd, cwd=plugin.folder, log=plugin.folder / "venv-create.log")
            if req:
                run_streaming([uv, "pip", "install", "--python", str(python), "-r", str(req)],
                              cwd=plugin.folder, log=plugin.folder / "venv-install.log")
        else:
            base = (shutil.which(f"python{prep.python}") if prep.python else None) \
                or shutil.which("python3") or sys.executable
            if prep.python and _python_version(base) < _version(prep.python):
                raise PluginError(f"{plugin.name}'s prepare needs Python >= {prep.python}; "
                                  f"{base} is older and uv is not installed")
            run_streaming([base, "-m", "venv", str(venv)], cwd=plugin.folder,
                          log=plugin.folder / "venv-create.log")
            if req:
                run_streaming([str(python), "-m", "pip", "install", "-r", str(req)],
                              cwd=plugin.folder, log=plugin.folder / "venv-install.log")
    except BaseException:
        shutil.rmtree(venv, ignore_errors=True)
        raise
    ready.write_text(key, encoding="utf-8")
    return str(python)


def prepare(name: str, *, gpkg: PathLike, forcing: PathLike, start: str, end: str, out: PathLike,
            ids: Union[str, Sequence[str], None] = None, extra: Iterable[str] = ()) -> RunSpec:
    """Run plugin ``name``'s prepare command in ``out`` and return the run it wrote.

    Relative ``gpkg``, ``forcing`` and ``out`` are taken from the current
    directory (the command itself runs in ``out``). ``ids`` limits it to some
    catchments; ``extra`` arguments are appended unchanged. The command must
    write ``ngen-run.json`` in ``out``; an older one left there is an error.
    """
    plugin = get(name)
    prep = plugin.file.prepare
    if prep is None:
        raise PluginError(f"plugin {name!r} has no prepare command; make the run folder yourself "
                          "and use RunSpec.from_files or an ngen-run.json")
    out_dir = Path(out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    python = _prep_python(plugin) if (prep.python or prep.requirements) else sys.executable
    id_list = _ids(ids)
    values = {"prefix": str(plugin.prefix) if plugin.prefix else "", "source": str(plugin.source),
              "library": str(plugin.library), "python": python, "out": str(out_dir),
              "gpkg": str(Path(gpkg).expanduser().resolve()),
              "forcing": str(Path(forcing).expanduser().resolve()),
              "start": str(start), "end": str(end), "ids": ",".join(id_list) if id_list else ""}
    cmd = fill(prep.command, values) + [str(a) for a in extra]
    run_file = out_dir / RUN_FILE
    before = _stat(run_file)
    run_streaming(cmd, cwd=out_dir, log=out_dir / "prepare.log")
    after = _stat(run_file)
    if after is None:
        raise PluginError(f"{name}'s prepare command finished but wrote no {RUN_FILE} in "
                          f"{out_dir}; see {out_dir / 'prepare.log'}")
    if after == before:   # left over from an earlier prepare
        raise PluginError(f"{run_file} was not written by this prepare (it is unchanged since "
                          f"before the command); see {out_dir / 'prepare.log'}")
    return RunSpec.load(out_dir)


def _stat(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
    except OSError:
        return None
    # No comparison with the clock: on NFS homes the server's mtime can lag the kernel's.
    return st.st_mtime_ns, st.st_ino, st.st_size
