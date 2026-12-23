"""Checks of a plugin, and of a run folder against it, before ngen is started.

Every problem found is returned, so one report names all of them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Set, Union

from ..hydrofabric import Hydrofabric
from ..realization import get_at, iter_modules, resolve_id
from .registry import (NAME_PATTERN, Plugin, _library, _plugin_file_path, bmi_type_problem,
                       builtin_names, copied_files, get, plugins_dir)
from .runspec import RunSpec
from .schema import PLUGIN_FILE, PluginError, PluginFile, load_plugin_file

__all__ = ["check"]

PathLike = Union[str, Path]
_SHOWN = 5   # paths listed per problem; the rest are counted


def _some(paths: List[str]) -> str:
    shown = ", ".join(paths[:_SHOWN])
    return shown + (f" and {len(paths) - _SHOWN} more" if len(paths) > _SHOWN else "")


def _names(file: PluginFile) -> Set[str]:
    return {n.lower() for n in [file.bmi.model_type_name, *file.bmi.aliases]}


def _resolve(value: str, folder: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else folder / path


def _parameter_file(init_config: Path, file: PluginFile, folder: Path) -> Union[Path, str]:
    """The parameter file ``config_file`` points at, or why it cannot be found."""
    ref = file.parameters.config_file
    if ref is None:
        return init_config
    lines = init_config.read_text(encoding="utf-8", errors="replace").splitlines()
    if ref.line is not None:
        if len(lines) < ref.line:
            return f"{init_config} has no line {ref.line}"
        name = lines[ref.line - 1].strip()
    else:
        pairs = dict(l.split("=", 1) for l in lines if "=" in l)
        pairs = {k.strip(): v.strip() for k, v in pairs.items()}
        if ref.key not in pairs:
            return f"{init_config} has no key {ref.key!r}"
        name = pairs[ref.key]
    if not name:
        return f"{init_config}: the parameter file name is empty"
    return _resolve(name, folder)


def _codec_setup(plugin: Plugin):
    """``(codec, options, pointer, keys)`` for opening this plugin's ``init_config`` the way
    ``Project`` does; None when the plugin has no config format.

    ``keys`` are the catalog config keys that must be in the file (those with a
    ``config_default`` may be missing: the model has a default). Raises if the catalog cannot
    be read.
    """
    from bmi_setup import Catalog

    from ..registry import plugin_codec
    codec, options, pointer = plugin_codec(plugin)
    if codec is None:
        return None
    keys = [p.config_key for p in Catalog.read(plugin.catalog_path())
            if p.config_key and p.config_default is None]
    return codec, options, pointer, keys


def _codec_problems(plugin: Plugin, setup, init_config: Path, folder: Path) -> List[str]:
    """Open ``init_config`` as ``_codec_setup`` says; every key it lists must be there."""
    from bmi_setup import PointerConfig, open_config

    from ..project import config_has
    codec, options, pointer, keys = setup
    try:
        if pointer is not None:
            cfg = PointerConfig.read(init_config, codec, folder, line=pointer.line,
                                     key=pointer.key, **options)
            where = cfg.inner_path
        else:
            cfg = open_config(codec, init_config, folder, **options)
            where = init_config
    except Exception as e:                                    # noqa: BLE001
        return [f"{init_config}: cannot read the parameters ({type(e).__name__}: {e})"]
    missing = [k for k in keys if not config_has(cfg, k)]
    if missing:
        return [f"{where} has no {', '.join(missing)} (config keys in {plugin.catalog_path()})"]
    return []


def _run_problems(file: PluginFile, run: RunSpec, plugin: Optional[Plugin] = None) -> List[str]:
    try:
        realization = json.loads(run.realization.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"realization {run.realization}: {e}"]
    try:
        catchments = run.catchments or Hydrofabric(run.catchment_data,
                                                   run.nexus_data).catchment_ids()
    except (OSError, ValueError) as e:
        return [f"hydrofabric {run.catchment_data}: {e}"]
    names = _names(file)
    per_catchment = realization.get("catchments", {}) or {}
    libraries: Dict[str, Path] = {}
    missing_init: List[str] = []
    param_problems: List[str] = []
    # Every distinct parameter file is opened: a model that reads it by position (UEB) would
    # take shifted values from a file that lacks a key, in any catchment.
    codec_problems: List[str] = []
    setup = None
    if plugin is not None and file.parameters:
        try:
            setup = _codec_setup(plugin)
        except Exception as e:                                # noqa: BLE001
            codec_problems.append(f"{plugin.catalog_path()}: cannot read the catalog "
                                  f"({type(e).__name__}: {e})")
    opened: Set[Path] = set()
    matched = 0
    for cat in catchments:
        block = per_catchment.get(cat) or {}
        if not block.get("formulations"):
            block = realization.get("global", {})
        for ref in iter_modules(block):
            if str(ref.model_type_name).lower() not in names:
                continue
            matched += 1
            params = get_at(block, ref.location)
            lib = params.get("library_file")
            if lib:
                libraries[lib] = _resolve(resolve_id(lib, cat), run.folder)
            init = params.get("init_config")
            if not init:
                param_problems.append(f"{cat}: module {ref.model_type_name} has no init_config")
                continue
            init_path = _resolve(resolve_id(init, cat), run.folder)
            if not init_path.is_file():
                missing_init.append(str(init_path))
            elif file.parameters is not None:
                found = _parameter_file(init_path, file, run.folder)
                if isinstance(found, str):
                    param_problems.append(found)
                elif not found.is_file():
                    param_problems.append(f"parameter file not found: {found} "
                                          f"(from {init_path})")
                elif setup is not None and found.resolve() not in opened:
                    opened.add(found.resolve())
                    codec_problems.extend(_codec_problems(plugin, setup, init_path, run.folder))
    problems = []
    if matched == 0:
        problems.append(f"realization {run.realization} has no module for this plugin "
                        f"(model_type_name {file.bmi.model_type_name}"
                        + (f" or {', '.join(file.bmi.aliases)}" if file.bmi.aliases else "")
                        + f") in the {len(catchments)} run catchment(s)")
    for lib, path in sorted(libraries.items()):
        if not path.is_file():
            problems.append(f"library_file {lib!r} in the realization: {path} not found")
    if missing_init:
        problems.append(f"init_config not found for {len(missing_init)} module(s) (paths are "
                        f"taken from the run folder {run.folder}): {_some(missing_init)}")
    if param_problems:
        problems.append(f"{len(param_problems)} parameter file problem(s): {_some(param_problems)}")
    if len(codec_problems) == 1:
        problems.extend(codec_problems)
    elif codec_problems:
        problems.append(f"{len(codec_problems)} parameter file(s) cannot be used: "
                        + _some(codec_problems))
    return problems


def check(plugin_or_path: Union[Plugin, PathLike], run: Optional[RunSpec] = None, *,
          ngen: Optional[PathLike] = None) -> List[str]:
    """Problems with a plugin, and with ``run`` when given; empty when there are none.

    ``plugin_or_path`` is an installed :class:`Plugin`, the name of one, or a
    plugin file or model repo that is not installed. Nothing is built or run.
    For an installed plugin, the run checks also open every catchment's
    parameter file with the plugin's config format and check that every
    catalog ``config_key`` is in it. ``ngen`` is the binary to check the BMI
    type against (default: as :func:`ngen_bmi.runner.find_ngen` finds it).
    """
    problems: List[str] = []
    if isinstance(plugin_or_path, Plugin):
        plugin: Optional[Plugin] = plugin_or_path
    else:
        text = os.fspath(plugin_or_path)
        # A plugin name wins over a same-named folder in the current directory.
        as_name = isinstance(plugin_or_path, str) and bool(NAME_PATTERN.match(text))
        if as_name and ((plugins_dir() / text / PLUGIN_FILE).is_file()
                        or not Path(text).expanduser().exists()):
            try:
                plugin = get(text)
            except PluginError as e:
                return [str(e)]
        else:
            plugin = None
    if plugin is not None:
        file, library = plugin.file, plugin.library
        for rel in copied_files(file):
            if not (plugin.folder / rel).is_file():
                problems.append(f"{plugin.folder}: {rel} is missing; re-install the plugin")
    else:
        file_path = _plugin_file_path(plugin_or_path)
        try:
            file = load_plugin_file(file_path)
        except PluginError as e:
            return [str(e)]
        for rel in copied_files(file):
            if not (file_path.parent / rel).is_file():
                problems.append(f"{file_path}: names {rel}, which is not in {file_path.parent}")
        prefix = Path(file.build.prefix).expanduser().resolve() if file.build else None
        try:
            library = _library(file, prefix, file_path.parent)
        except PluginError as e:
            library = None
            problems.append(str(e))
    if file.name in builtin_names():
        problems.append(f"plugin name {file.name!r} is a built-in ngen_bmi model")
    problem = bmi_type_problem(file.bmi.type, ngen)
    if problem:
        problems.append(problem)
    if library is not None and not library.is_file():
        problems.append(f"library not found: {library}"
                        + ("" if plugin is not None else " (not built or installed yet?)"))
    if run is not None:
        problems.extend(_run_problems(file, run, plugin))
    return problems
