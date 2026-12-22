"""``Project``: one realization, the changes asked for, and how they reach ngen.

Each parameter change goes one of two ways:

* **init_config** (the default whenever the catalog gives a ``config_key``):
  the module's config files are copied into the run directory, edited with the
  ``bmi_setup`` codec, and ``init_config`` points at the copies. The model
  reads the value during ``initialize``, as it was written to, so no
  equivalence proof is needed; ``validate`` reads it back through BMI, which
  catches a wrong ``config_key``. A ``model_params`` entry of the input
  realization for the same name is removed, because ngen would apply it after
  ``initialize`` and undo the edit.
* **model_params**: written to the module's ``model_params``; ngen applies it
  with BMI ``SetValue`` right after ``initialize``. Used for BMI parameters
  that have no config key (Noah-OWP's), or whose key is missing from the
  config and has no ``config_default`` in the catalog. ``differs`` parameters
  never take it unless forced; ``unexercised`` and ``untested`` ones do, and
  validate warns.

Catchment-specific changes win over changes for every catchment.
"""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import warnings
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from bmi_setup import Catalog, Parameter, PointerConfig, open_config, open_model
from bmi_setup.config_files import format_number

from .hydrofabric import Hydrofabric, nexus_ids
from .localize import local_config_edits, localize_libraries
from .realization import (ID_PATTERN, ModuleRef, absolutize, catchment_override, get_at,
                          iter_modules, resolve_id)
from .registry import ModelSource, load_registry, model_sources
from .routing import build_routing_config, write_routing_config
from .runner import (RunResult, check_features, find_ngen, find_partition_generator,
                     generate_partitions, partition_count, required_features, run_ngen)

__all__ = ["MODEL_PARAMS", "INIT_CONFIG", "Change", "LocalizationWarning", "Module", "NotSettable",
           "Project", "ValidationError", "ValidationWarning", "choose_route"]

PathLike = Union[str, Path]
MODEL_PARAMS = "model_params"
INIT_CONFIG = "init_config"
_ROUTE_BY_STATUS = {"equivalent": MODEL_PARAMS, "unexercised": MODEL_PARAMS,
                    "untested": MODEL_PARAMS}
_UNPROVEN = {"unexercised": "has had no observable effect in the equivalence test",
             "untested": "has not been compared with a config edit"}


class NotSettable(ValueError):
    """The parameter cannot be set the way that was asked."""


class ValidationError(RuntimeError):
    def __init__(self, problems: Sequence[str]):
        self.problems = list(problems)
        super().__init__("validation failed:\n  " + "\n  ".join(self.problems))


class ValidationWarning(UserWarning):
    pass


class LocalizationWarning(UserWarning):
    """A path from another environment (e.g. NGIAB's /dmod) was mapped to a local one."""


def config_has(cfg, key: str) -> bool:
    """Whether codec ``cfg`` has ``key``; a plugin codec need not define ``__contains__``."""
    if hasattr(type(cfg), "__contains__"):
        return key in cfg
    return key in cfg.keys()


def choose_route(param: Parameter, route: Optional[str] = None) -> str:
    """The route for ``param``; ``route`` forces one when it is possible.

    By default a parameter with a ``config_key`` is edited in the config, and
    one without is set through ``model_params`` unless its catalog status is
    ``differs``. :meth:`Module.set` also checks that the key is in the config.
    """
    if route is None:
        if param.config_key:
            return INIT_CONFIG
        if param.set_value in _ROUTE_BY_STATUS:
            return MODEL_PARAMS
        raise NotSettable(f"{param.name}: setting it after initialize gives results that differ "
                          f"from a config edit, and the catalog gives no config key to edit")
    if route == MODEL_PARAMS:
        if not param.bmi:
            raise NotSettable(f"{param.name} is not a BMI variable; it can only be set in the "
                              f"config file (key {param.config_key!r})")
        return route
    if route == INIT_CONFIG:
        if not param.config_key:
            raise NotSettable(f"{param.name} has no config key in the catalog")
        return route
    raise ValueError(f"route must be {MODEL_PARAMS!r} or {INIT_CONFIG!r}, got {route!r}")


def _normalize(param: Parameter, value) -> Union[int, float, List]:
    """A JSON-ready number or list, checked against the catalog's dtype and length."""
    array = np.asarray(value)
    if array.dtype.kind not in "iuf" or array.ndim > 1:
        raise TypeError(f"{param.name}: expected a number or a list of numbers, got {value!r}")
    if not np.all(np.isfinite(array)):
        raise ValueError(f"{param.name}: values must be finite, got {value!r}")
    if param.dtype and np.dtype(param.dtype).kind in "iu":
        if not np.all(array == np.round(array)):
            raise TypeError(f"{param.name} is an integer ({param.dtype}); got {value!r}")
        convert = int
    else:
        convert = float
    if array.ndim == 0:
        return convert(array.item())
    items = [convert(x) for x in array.tolist()]
    if isinstance(param.length, int) and len(items) != param.length:
        raise ValueError(f"{param.name} has {param.length} element(s); got {len(items)}")
    return items


@dataclass(frozen=True)
class Change:
    module: str
    name: str
    value: Any
    catchments: Optional[Tuple[str, ...]]   # None: every catchment
    route: str
    param: Parameter = field(repr=False, compare=False)

    def as_dict(self) -> Dict:
        return {"module": self.module, "name": self.name, "value": self.value,
                "catchments": list(self.catchments) if self.catchments else "all",
                "route": self.route, "catalog_status": self.param.set_value,
                "config_key": self.param.config_key}


@dataclass
class _Check:
    """One wrapper instance to open during validation."""
    module: "Module"
    catchment: str
    config: Path
    model_params: Dict[str, Any]
    config_changes: List[Change]


class Module:
    """One BMI module of the realization, found through its model source.

    The source (:class:`~ngen_bmi.registry.ModelSource`) is a built-in model of
    ``wrappers.json`` or an installed plugin; it gives the catalog, the config
    codec and the Python wrapper.

    :attr:`mode` is ``"live"`` when the source has a Python wrapper that
    imports: values are read from the initialized model and ``validate`` reads
    each change back through it. Otherwise it is ``"config"`` (config only):
    values come from the config file, only parameters with a ``config_key`` can
    be set, and ``validate`` re-reads each written config copy.
    """

    def __init__(self, project: "Project", key: str, ref: ModuleRef, source: ModelSource):
        self.project = project
        self.key = key
        self.ref = ref
        self.source = source
        self.entry = source.entry
        self._local_edits: Optional[Dict[str, str]] = None
        self._first_config = None
        self.catalog: Catalog = source.catalog()

    def __repr__(self) -> str:
        return f"<Module {self.key} ({self.ref.model_type_name}, {self.mode}) at {self.ref.location}>"

    @property
    def mode(self) -> str:
        """``"live"`` (a Python wrapper is available) or ``"config"`` (config files only)."""
        return "live" if self.source.wrapper is not None else "config"

    def _no_wrapper(self, what: str) -> NotSettable:
        plugin = self.source.plugin
        hint = (f"the plugin {plugin.name!r} has no Python wrapper that imports"
                if plugin is not None else "it has no Python wrapper")
        return NotSettable(f"{self.key}: {what} needs the model's Python wrapper, and {hint}; "
                           f"only parameters with a config_key can be set")

    @property
    def params(self) -> Dict:
        """The module's params dict in the project's (absolute-path) realization."""
        return get_at(self.project.realization["global"], self.ref.location)

    @property
    def init_config(self) -> str:
        value = self.params.get("init_config")
        if not isinstance(value, str) or value in ("", "/dev/null"):
            raise ValueError(f"{self.key}: the realization gives no init_config")
        return value

    def config_for(self, catchment: str) -> Path:
        return Path(resolve_id(self.init_config, catchment))

    def read_config(self, path: PathLike):
        src = self.source
        if src.codec is None:
            raise ValueError(f"{self.key}: no config format is known for this model")
        if src.pointer is not None:
            return PointerConfig.read(path, src.codec, self.project.root, line=src.pointer.line,
                                      key=src.pointer.key, **src.format_options)
        return open_config(src.codec, path, self.project.root, **src.format_options)

    def open_model(self, config: PathLike):
        """The model's Python wrapper, initialized with ``config`` (a context manager)."""
        return open_model(self.source.wrapper, config, workdir=self.project.root,
                          catalog=self.catalog)

    @property
    def local_edits(self) -> Dict[str, str]:
        """Config edits that point missing data directories and files at this checkout.

        Found from the first catchment's config, using the registry entry's
        ``local_config_dirs`` (for Noah, ``parameter_dir``) and
        ``local_config_files`` (for LASAM, ``soil_params_file``); see
        :func:`ngen_bmi.localize.local_config_edits`. ``Project`` applies them
        to the config copies it writes, never to the input files.
        """
        if self._local_edits is None:
            self._local_edits = {}
            if self.entry.get("local_config_dirs") or self.entry.get("local_config_files"):
                try:
                    config = self.config_for(self.project.catchment_ids()[0])
                except ValueError:                        # no init_config
                    config = None
                if config is not None and config.is_file():
                    cfg = self.read_config(config)
                    self._local_edits = local_config_edits(
                        self.entry, lambda key: cfg.get(key) if config_has(cfg, key) else None,
                        self.project.root)
                    if self._local_edits:
                        warnings.warn(f"{self.key}: {config} names paths that do not exist; "
                                      f"the configs written for ngen use "
                                      f"{self._local_edits}", LocalizationWarning, stacklevel=3)
        return self._local_edits

    def _config_has(self, key: str) -> Optional[bool]:
        """Whether the first catchment's config has ``key``; None when it cannot be read."""
        if self._first_config is None:
            try:
                config = self.config_for(self.project.catchment_ids()[0])
                if not config.is_file():
                    return None
                self._first_config = self.read_config(config)
            except (ValueError, OSError):
                return None
        return config_has(self._first_config, key)

    def default_route(self, param: Parameter) -> str:
        """:func:`choose_route`, falling back to ``model_params`` when the config lacks the key.

        A config key that the first catchment's config leaves out can only be
        added when the catalog gives a ``config_default`` (the model reads the
        key with a default). Otherwise a BMI parameter goes through
        ``model_params`` as before; a config-only one cannot be set. In config
        mode only the config route exists.
        """
        if self.mode == "config":
            if not param.config_key:
                raise self._no_wrapper(f"{param.name} (no config_key in the catalog)")
            if param.config_default is None and self._config_has(param.config_key) is False:
                raise NotSettable(f"{self.key}: {param.name}: the config has no "
                                  f"{param.config_key!r} entry")
            return INIT_CONFIG
        chosen = choose_route(param)
        if chosen != INIT_CONFIG or param.config_default is not None:
            return chosen
        if self._config_has(param.config_key) is not False:
            return chosen
        if param.set_value in _ROUTE_BY_STATUS:
            return MODEL_PARAMS
        raise NotSettable(f"{self.key}: {param.name}: the config has no {param.config_key!r} "
                          f"line and the catalog gives no config_default, so ngen_bmi cannot "
                          f"add one")

    def route(self, name: str) -> str:
        return self.default_route(self.catalog[name])

    @property
    def changes(self) -> List[Change]:
        return [c for c in self.project.changes if c.module == self.key]

    def set(self, catchments: Optional[Iterable[str]] = None, route: Optional[str] = None,
            **values) -> "Module":
        """Change parameters, for every catchment or only ``catchments``.

        Names are catalog names (BMI names, or config keys for config-only
        entries). A scalar for a multi-element parameter is broadcast when
        written. ``route`` forces ``"model_params"`` or ``"init_config"``.
        """
        if not values:
            raise TypeError("set() needs at least one name=value")
        cats = self.project._check_catchments(catchments)
        new = []
        for name, value in values.items():
            param = self.catalog[name]
            if self.mode == "config" and route == MODEL_PARAMS:
                raise self._no_wrapper(f"route='model_params' for {name}")
            chosen = self.default_route(param) if route is None else choose_route(param, route)
            new.append(Change(self.key, name, _normalize(param, value), cats, chosen, param))
        self.project._changes.extend(new)
        return self

    def parameters(self, catchment: Optional[str] = None) -> pd.DataFrame:
        """The catalog with current values, read live for BMI parameters.

        Values come from ``catchment``'s config (the first catchment by
        default), before any pending change.
        """
        catchment = catchment or self.project.catchment_ids()[0]
        config = self.config_for(catchment)
        rows = OrderedDict()
        if self.mode == "config":                          # no wrapper: the catalog's rows
            rows.update((p.name, p.as_dict()) for p in self.catalog)
            return self._parameter_frame(rows, self.read_config(config))
        with tempfile.TemporaryDirectory(prefix="ngen_bmi_params_") as tmp:
            opened = config
            if self.local_edits:
                opened = self.project._rewrite(self, config, Path(tmp) / config.name,
                                               self.local_edits)
            with self.open_model(opened) as m:
                for name, row in m.parameters().items():
                    rows[name] = row
        return self._parameter_frame(rows, self.read_config(config))

    def _parameter_frame(self, rows: Dict[str, Dict], cfg) -> pd.DataFrame:
        """``rows`` with config values filled in where the model gave none, and routes."""
        for name, row in rows.items():
            param = self.catalog[name]
            if "value" not in row and param.config_key and config_has(cfg, param.config_key):
                row["value"] = cfg.get(param.config_key).strip()
            value = row.get("value")
            if isinstance(value, np.ndarray) and value.size == 1:
                row["value"] = value.item()
            try:
                row["route"] = self.default_route(param)
            except NotSettable:
                row["route"] = None
        df = pd.DataFrame.from_dict(rows, orient="index")
        df.index.name = "name"
        return df.drop(columns=["name"], errors="ignore")


class Project:
    """A realization to change and run. The input files are never written."""

    def __init__(self, realization: Dict, hydrofabric: Hydrofabric, root: PathLike,
                 registry: Optional[Dict[str, Dict]] = None, source: Optional[Path] = None,
                 subset: Optional[Iterable[str]] = None):
        if "catchments" in realization and realization["catchments"]:
            raise NotImplementedError("realizations with a 'catchments' block are not supported "
                                      "yet; ngen_bmi writes catchment overrides itself")
        self.root = Path(root).resolve()
        self.realization = absolutize(realization, self.root)
        self.localized = localize_libraries(self.realization)
        if self.localized:
            warnings.warn("library_file not found, using the local build: " + "; ".join(
                f"{old} -> {new}" for old, new in self.localized.items()),
                LocalizationWarning, stacklevel=3)
        self.hydrofabric = hydrofabric
        self.registry = registry if registry is not None else load_registry()
        self.source = source
        self._changes: List[Change] = []
        self._catchment_ids: Optional[List[str]] = None
        if isinstance(subset, str):
            subset = [subset]
        self.subset: Optional[List[str]] = (list(dict.fromkeys(subset))
                                            if subset is not None else None)
        if self.subset is not None and not self.subset:
            raise ValueError("subset is empty; pass None for every catchment")
        # The nexuses ngen gets with the subset; None derives them from the hydrofabric.
        self.nexus_subset: Optional[List[str]] = None
        self._sources: Optional[Dict[str, ModelSource]] = None

    @classmethod
    def load(cls, realization: PathLike, hydrofabric: Optional[PathLike] = None, *,
             catchments: Optional[PathLike] = None, nexus: Optional[PathLike] = None,
             root: Optional[PathLike] = None, registry: Optional[Dict[str, Dict]] = None,
             subset: Optional[Iterable[str]] = None) -> "Project":
        """Load a realization file.

        ``root`` is the directory its relative paths are relative to, i.e. where
        ngen would be started (default: the current directory). ngen runs there,
        because model configs hold paths relative to it too.

        ``subset`` limits the run to these catchments of the hydrofabric (and
        the nexuses they drain to); ``catchments=`` is the catchment data file.
        """
        path = Path(realization).resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(data, Hydrofabric.from_args(hydrofabric, catchments, nexus),
                   root if root is not None else Path.cwd(), registry, path, subset)

    @classmethod
    def from_run(cls, run, **kw) -> "Project":
        """Load a run file (:class:`~ngen_bmi.plugins.RunSpec`, its folder or its path).

        The same as :meth:`load` with the run's realization, hydrofabric and
        folder (as ``root``), limited to the run's catchments and nexuses.
        """
        from .plugins.runspec import RunSpec
        if not isinstance(run, RunSpec):
            run = RunSpec.load(run)
        project = cls.load(run.realization, catchments=run.catchment_data, nexus=run.nexus_data,
                           root=run.folder, subset=run.catchments, **kw)
        project.nexus_subset = list(run.nexus) if run.nexus is not None else None
        return project

    def __repr__(self) -> str:
        return f"<Project {self.source or '(dict)'} changes={len(self._changes)}>"

    # ------------------------------------------------------------ modules
    def catchment_ids(self) -> List[str]:
        """The catchments ngen runs: the subset when there is one, else the hydrofabric's."""
        if self._catchment_ids is None:
            ids = self.hydrofabric.catchment_ids()
            if not ids:
                raise ValueError(f"no catchments in {self.hydrofabric.catchments}")
            if self.subset is not None:
                known = set(ids)
                missing = [c for c in self.subset if c not in known]
                if missing:
                    raise ValueError(f"subset catchments not in {self.hydrofabric.catchments}: "
                                     f"{', '.join(missing)}")
                ids = list(self.subset)
            self._catchment_ids = ids
        return list(self._catchment_ids)

    def nexus_ids(self) -> Optional[List[str]]:
        """The nexuses ngen gets with the subset; None (all of them) without a subset."""
        if self.subset is None:
            return None
        if self.nexus_subset is None:
            self.nexus_subset = nexus_ids(self.hydrofabric.catchments, self.catchment_ids())
        return list(self.nexus_subset)

    def _check_catchments(self, catchments) -> Optional[Tuple[str, ...]]:
        if catchments is None:
            return None
        if isinstance(catchments, str):
            catchments = [catchments]
        cats = tuple(dict.fromkeys(catchments))
        known = set(self.catchment_ids())
        unknown = [c for c in cats if c not in known]
        if unknown:
            where = "the run's catchments" if self.subset is not None else "the hydrofabric"
            raise KeyError(f"not in {where}: {', '.join(unknown)}")
        if not cats:
            raise ValueError("catchments is empty")
        return cats

    def model_sources(self) -> Dict[str, ModelSource]:
        """Built-in models and installed plugins, read once per project."""
        if self._sources is None:
            self._sources = model_sources(self.registry)
        return self._sources

    def _matches(self) -> List[Tuple[str, ModuleRef]]:
        sources = self.model_sources()
        out = []
        for ref in iter_modules(self.realization["global"]):
            for key, source in sources.items():
                if source.matches(ref.model_type_name):
                    out.append((key, ref))
        return out

    def modules(self) -> Dict[str, str]:
        """Registry key -> model_type_name for every recognized module."""
        return {key: ref.model_type_name for key, ref in self._matches()}

    def module_modes(self) -> Dict[str, str]:
        """Registry key -> ``"live"`` or ``"config"`` for every recognized module."""
        sources = self.model_sources()
        return {key: "live" if sources[key].wrapper is not None else "config"
                for key in self.modules()}

    def module(self, key: str) -> Module:
        found = [ref for k, ref in self._matches() if k == key]
        if not found:
            raise KeyError(f"no module for {key!r} in the realization; found "
                           f"{self.modules() or 'none'}")
        if len(found) > 1:
            raise KeyError(f"{key!r} matches {len(found)} modules; ngen_bmi needs exactly one")
        return Module(self, key, found[0], self.model_sources()[key])

    @property
    def changes(self) -> List[Change]:
        return list(self._changes)

    def clear_changes(self) -> None:
        self._changes.clear()

    # ------------------------------------------------------------ writing
    def _changed_modules(self) -> List[Module]:
        return [self.module(key) for key in dict.fromkeys(c.module for c in self._changes)]

    def _modules_to_write(self) -> List[Module]:
        """Changed modules, plus unchanged ones whose configs need local paths."""
        modules = self._changed_modules()
        seen = {m.key for m in modules}
        for key in dict.fromkeys(k for k, _ in self._matches()):
            if key in seen:
                continue
            try:
                module = self.module(key)
            except KeyError:                  # ambiguous, or no catalog
                continue
            if module.local_edits:
                modules.append(module)
        return modules

    def _effective(self, module: Module):
        """(changes for every catchment, {catchment: changes}) by name; later wins."""
        glob: Dict[str, Change] = OrderedDict()
        per: Dict[str, Dict[str, Change]] = {}
        for c in module.changes:
            if c.catchments is None:
                glob[c.name] = c
            else:
                for cat in c.catchments:
                    per.setdefault(cat, OrderedDict())[c.name] = c
        return glob, per

    def _length(self, module: Module, param: Parameter, configs: Sequence[Path]) -> Optional[int]:
        """The parameter's length in ``configs``, or None for any length.

        A string ``length`` names a config key. Usually its value is the count
        (Noah's ``nsoil``). When it is the parameter's own ``config_key`` (SMP's
        per-layer ``soil_params.smcmax``), the count is the number of values
        already there, since the model takes its layer count from that list.
        """
        if param.length is None or isinstance(param.length, int):
            return param.length

        def count(path: Path) -> int:
            text = module.read_config(path).get(param.length)
            if param.length == param.config_key:
                return len([x for x in text.split(",") if x.strip()])
            return int(float(text))
        lengths = {count(p) for p in configs}
        if len(lengths) != 1:
            raise ValueError(f"{module.key}: {param.name} has length {param.length!r}, which "
                             f"differs between catchments ({sorted(lengths)}); set it per catchment")
        return lengths.pop()

    def _expand(self, module: Module, change: Change, configs: Sequence[Path]):
        """The model_params value: a full-length list when the parameter has length > 1."""
        return self._fit(module, change.param, change.value, configs)

    def _fit(self, module: Module, param: Parameter, value, configs: Sequence[Path]):
        """``value`` at the parameter's length in ``configs``: a number fills every element."""
        n = self._length(module, param, configs)
        if n is None or (n == 1 and not isinstance(value, list)):
            return value
        if isinstance(value, list):
            if len(value) != n:
                raise ValueError(f"{module.key}: {param.name} has {n} element(s); got {len(value)}")
            return value
        return [value] * n

    def _rewrite(self, module: Module, src: Path, dest: Path, edits: Dict[str, Any],
                 creatable: Iterable[str] = ()) -> Path:
        """Copy ``src`` to ``dest`` with ``edits``; keys in ``creatable`` may be appended.

        A parameter whose length is counted from its own config value (SMP's
        ``smcmax``) is fitted to ``src`` first, so the layer count never changes.
        """
        if not src.is_file():
            raise FileNotFoundError(f"{module.key}: config file not found: {src}")
        cfg = module.read_config(src)
        creatable = set(creatable)
        counted = {p.config_key: p for p in module.catalog
                   if p.config_key and p.length == p.config_key}
        for key, value in edits.items():
            if key in counted and config_has(cfg, key):
                value = self._fit(module, counted[key], value, [src])
            if key in creatable and not config_has(cfg, key):
                cfg.set(key, value, create=True)
                continue
            try:
                cfg.set(key, value)
            except KeyError:
                raise KeyError(f"{module.key}: {src} has no {key!r} line, and the catalog gives "
                               f"no config_default to add it with; for a BMI parameter, pass "
                               f"route='model_params'") from None
        dest.parent.mkdir(parents=True, exist_ok=True)
        # TOPMODEL's params.dat and a pointed-to parameter file go next to dest.
        return cfg.write_copy(dest, self.root)

    def _check_routing_overrides(self, drop_routing: bool,
                                 routing_overrides: Optional[Dict]) -> None:
        if routing_overrides and (drop_routing or "routing" not in self.realization):
            raise ValueError("routing_overrides needs a routed run: the realization has no "
                             "routing block" if "routing" not in self.realization else
                             "routing_overrides needs a routed run, not drop_routing=True")

    def _routing_source(self) -> str:
        """The realization's t-route YAML (absolute, see :func:`absolutize`)."""
        src = (self.realization.get("routing") or {}).get("t_route_config_file_with_path")
        if not src:
            raise ValueError("the realization's routing block has no t_route_config_file_with_path")
        return src

    def _build(self, run_dir: Path, drop_routing: bool,
               routing_overrides: Optional[Dict] = None) -> Tuple[Path, Dict, List[_Check]]:
        """Write configs and realization.json into ``run_dir``; return what to validate."""
        self._check_routing_overrides(drop_routing, routing_overrides)
        run_dir.mkdir(parents=True, exist_ok=True)
        real = copy.deepcopy(self.realization)
        glob_block = real["global"]
        cats = self.catchment_ids()
        overrides: Dict[str, List[Tuple[ModuleRef, Dict, Optional[str], List[str]]]] = {}
        checks: List[_Check] = []
        replaced: Dict[Tuple[str, str], Any] = {}             # input model_params removed

        for module in self._modules_to_write():
            params = get_at(glob_block, module.ref.location)
            glob, per = self._effective(module)
            cfg_glob = {**module.local_edits,
                        **{c.param.config_key: c.value for c in glob.values()
                           if c.route == INIT_CONFIG}}
            cfg_per = {cat: {c.param.config_key: c.value for c in d.values() if c.route == INIT_CONFIG}
                       for cat, d in per.items()}
            cfg_per = {cat: e for cat, e in cfg_per.items() if e}
            creatable = {c.param.config_key for c in module.changes
                         if c.route == INIT_CONFIG and c.param.config_default is not None}
            # ngen applies model_params after initialize, so an input model_params
            # value for a name edited in the config would undo the edit.
            existing_mp = params.get("model_params") or {}
            config_names = {c.name for c in module.changes if c.route == INIT_CONFIG}
            for name in sorted(config_names & set(existing_mp)):
                replaced[(module.key, name)] = existing_mp[name]
                warnings.warn(f"{module.key}: the realization sets {name} in model_params, which "
                              f"would undo the config edit; it is removed from the realization "
                              f"written for ngen", ValidationWarning, stacklevel=4)
            if any(c.route == INIT_CONFIG for c in glob.values()):
                for name in [c.name for c in glob.values() if c.route == INIT_CONFIG]:
                    existing_mp.pop(name, None)
                if "model_params" in params and not params["model_params"]:
                    del params["model_params"]
            template = module.init_config
            config_of = {cat: Path(resolve_id(template, cat)) for cat in cats}
            cat_config: Dict[str, str] = {}                    # override init_config paths

            if cfg_glob or cfg_per:
                dest_dir = run_dir / "configs" / module.key
                if ID_PATTERN in template:
                    name = Path(template).name
                    # A pointed-to parameter file is written next to its init config,
                    # so modules with a pointer get one folder per catchment.
                    own_dir = ID_PATTERN in name and module.source.pointer is None
                    new_template = str(dest_dir / (name if own_dir else f"{ID_PATTERN}/{name}"))
                    for cat in cats:
                        dest = Path(resolve_id(new_template, cat))
                        self._rewrite(module, Path(resolve_id(template, cat)), dest,
                                      {**cfg_glob, **cfg_per.get(cat, {})}, creatable)
                        config_of[cat] = dest
                    params["init_config"] = new_template
                else:
                    if cfg_glob:
                        dest = self._rewrite(module, Path(template), dest_dir / Path(template).name,
                                             cfg_glob, creatable)
                        params["init_config"] = str(dest)
                        config_of = {cat: dest for cat in cats}
                    for cat, edits in cfg_per.items():
                        dest = self._rewrite(module, Path(template),
                                             dest_dir / cat / Path(template).name,
                                             {**cfg_glob, **edits}, creatable)
                        cat_config[cat] = str(dest)
                        config_of[cat] = dest

            mp_glob = {n: c for n, c in glob.items() if c.route == MODEL_PARAMS}
            if mp_glob:
                mp = params.setdefault("model_params", {})
                for name, c in mp_glob.items():
                    mp[name] = self._expand(module, c, list(config_of.values()))

            for cat in sorted(set(per) | set(cat_config)):
                changes = per.get(cat, {})
                mp_cat = {n: self._expand(module, c, [config_of[cat]])
                          for n, c in changes.items() if c.route == MODEL_PARAMS}
                # A catchment's config edit must not be undone by a model_params value
                # for every catchment, which ngen applies after initialize.
                drop = [n for n, c in changes.items()
                        if c.route == INIT_CONFIG and (n in mp_glob or n in existing_mp)]
                if mp_cat or drop or cat in cat_config:
                    overrides.setdefault(cat, []).append(
                        (module.ref, mp_cat, cat_config.get(cat), drop))

            check_cats = ([cats[0]] if glob else []) + sorted(per)
            for cat in dict.fromkeys(check_cats):
                changes = OrderedDict(glob)
                changes.update(per.get(cat, {}))
                mp_values = {n: self._expand(module, c, [config_of[cat]])
                             for n, c in changes.items() if c.route == MODEL_PARAMS}
                checks.append(_Check(module, cat, config_of[cat], mp_values,
                                     [c for c in changes.values() if c.route == INIT_CONFIG]))

        if overrides:
            real["catchments"] = {}
            for cat in sorted(overrides):
                entry = catchment_override(glob_block, cat)
                for ref, mp_cat, init_config, drop in overrides[cat]:
                    p = get_at(entry, ref.location)
                    if init_config:
                        p["init_config"] = init_config
                    mp = p.setdefault("model_params", {})
                    for n in drop:
                        mp.pop(n, None)
                    mp.update(mp_cat)
                    if not mp:
                        del p["model_params"]
                real["catchments"][cat] = entry

        real["output_root"] = str(run_dir) + "/"
        if drop_routing:
            real.pop("routing", None)
        elif "routing" in real:
            # t-route gets its own copy of the YAML: input paths absolute, all its
            # files in run_dir, start_datetime and nts from the time block.
            real["routing"]["t_route_config_file_with_path"] = str(write_routing_config(
                self._routing_source(), run_dir, self.root, real["time"], routing_overrides))
        path = run_dir / "realization.json"
        path.write_text(json.dumps(real, indent=2) + "\n", encoding="utf-8")
        rows = []
        for c in self._changes:
            row = c.as_dict()
            if c.route == INIT_CONFIG and (c.module, c.name) in replaced:
                row["replaced_model_params"] = replaced[(c.module, c.name)]
            rows.append(row)
        (run_dir / "changes.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        return path, real, checks

    def write(self, run_dir: PathLike, drop_routing: bool = False,
              routing_overrides: Optional[Dict] = None) -> Path:
        """Write ``realization.json`` and edited configs into ``run_dir``; return the realization.

        With a ``routing`` block (and not ``drop_routing``) it also writes
        ``routing_config.yaml``, t-route's config for this run (see :meth:`run`).
        """
        return self._build(Path(run_dir).resolve(), drop_routing, routing_overrides)[0]

    # ------------------------------------------------------------ validation
    def _validate_checks(self, checks: List[_Check]) -> List[str]:
        problems, notes = [], []
        for c in self._changes:
            if c.route == MODEL_PARAMS and c.param.set_value in _UNPROVEN:
                notes.append(f"{c.module}.{c.name} {_UNPROVEN[c.param.set_value]}")
            if c.route == MODEL_PARAMS and c.param.set_value == "differs":
                notes.append(f"{c.module}.{c.name}: model_params was forced, but setting it after "
                             f"initialize is known to differ from a config edit")
        for chk in checks:
            where = f"{chk.module.key} ({chk.catchment}, {chk.config})"
            if chk.module.mode == "config":
                self._check_config_copy(chk, where, problems)
                continue
            try:
                with chk.module.open_model(chk.config) as m:
                    for name, value in chk.model_params.items():
                        m.set(name, value)
                        self._compare(m, name, value, f"{where}: model_params {name}", problems)
                    for c in chk.config_changes:
                        if c.param.bmi:
                            self._compare(m, c.name, c.value, f"{where}: config {c.param.config_key}",
                                          problems)
            except Exception as err:                      # noqa: BLE001
                problems.append(f"{where}: {type(err).__name__}: {err}")
        if problems:
            raise ValidationError(problems)
        for note in dict.fromkeys(notes):
            warnings.warn(note, ValidationWarning, stacklevel=3)
        return list(dict.fromkeys(notes))

    @staticmethod
    def _check_config_copy(chk: _Check, where: str, problems: List[str]) -> None:
        """Config mode: the written copy, read with the same codec, holds every new value."""
        try:
            cfg = chk.module.read_config(chk.config)
            for c in chk.config_changes:
                key = c.param.config_key
                want = (",".join(format_number(v) for v in c.value) if isinstance(c.value, list)
                        else format_number(c.value))
                got = cfg.get(key).strip() if config_has(cfg, key) else None
                if got != want:
                    problems.append(f"{where}: config {key}: wrote {want}, the copy has {got}")
        except Exception as err:                          # noqa: BLE001
            problems.append(f"{where}: {type(err).__name__}: {err}")

    def plugin_problems(self, ngen: Optional[PathLike] = None) -> List[str]:
        """The run checks of :func:`ngen_bmi.plugins.check` for every plugin module."""
        from .plugins import check
        from .plugins.runspec import RunSpec
        plugins = [self.model_sources()[key].plugin for key in dict.fromkeys(self.modules())]
        plugins = [pl for pl in plugins if pl is not None]
        if not plugins:
            return []
        problems: List[str] = []
        with tempfile.TemporaryDirectory(prefix="ngen_bmi_check_") as tmp:
            realization = Path(tmp) / "realization.json"
            realization.write_text(json.dumps(self.realization), encoding="utf-8")
            # Without a subset: None (every catchment), so no nexus lookup is needed.
            subset = self.catchment_ids() if self.subset is not None else None
            run = RunSpec(self.root, realization, self.hydrofabric.catchments,
                          self.hydrofabric.nexus, subset, self.nexus_ids() if subset else None)
            for plugin in plugins:
                problems += [f"plugin {plugin.name}: {p}" for p in check(plugin, run, ngen=ngen)]
        return problems

    @staticmethod
    def _compare(m, name: str, value, what: str, problems: List[str]) -> None:
        got = m.get(name)
        want = np.broadcast_to(np.asarray(value, dtype=got.dtype), got.shape)
        if not np.array_equal(got, want):
            problems.append(f"{what}: wrote {value!r}, the model reads back {got.tolist()!r}")

    def validate(self) -> List[str]:
        """Check the run before ngen starts, and that every change reaches the model.

        First the plugin run checks (:meth:`plugin_problems`: library,
        init_config and parameter files of every plugin module). Then, for a
        module in live mode, its wrapper is opened and each change read back;
        in config mode each written config copy is re-read with the same codec.
        Opens one instance per distinct config: the first catchment's for changes
        to every catchment, plus each catchment with its own changes. Raises
        :class:`ValidationError`; returns (and warns) the notes for parameters
        whose effect is unproven.
        """
        problems = self.plugin_problems()
        if problems:
            raise ValidationError(problems)
        with tempfile.TemporaryDirectory(prefix="ngen_bmi_validate_") as tmp:
            _, _, checks = self._build(Path(tmp), drop_routing=True)     # checks models only
            return self._validate_checks(checks)

    # ------------------------------------------------------------ running
    def run(self, run_dir: PathLike, *, validate: bool = True, drop_routing: bool = False,
            ngen: Optional[PathLike] = None, overwrite: bool = False,
            timeout: Optional[float] = None, nprocs: Optional[int] = None,
            partition: Optional[PathLike] = None,
            mpirun: Optional[PathLike] = None,
            routing_overrides: Optional[Dict] = None) -> RunResult:
        """Write the run into ``run_dir``, validate it, and run ngen.

        ngen runs with :attr:`root` as its working directory; its output and
        ``ngen.log`` go to ``run_dir``. ``overwrite=True`` replaces an earlier run
        there (a directory holding ``realization.json``).

        ``nprocs > 1`` runs ngen under ``mpirun -n nprocs``; the binary must be
        built with ``NGEN_WITH_MPI``. The partition config is ``partition`` when
        given (``nprocs`` defaults to its partition count), otherwise
        ``partitionGenerator`` writes one. Either way it is kept in ``run_dir``
        as ``partitions_<nprocs>.json``. ``nprocs`` of ``None`` or 1 is a serial run.

        A realization with a ``routing`` block runs t-route after the
        simulation (the binary needs ``NGEN_WITH_ROUTING``; ``drop_routing=True``
        runs without it). t-route gets ``run_dir/routing_config.yaml``, a copy of
        the realization's YAML with its input paths made absolute, the output
        folders t-route's config defines moved to ``run_dir`` (routed flow per
        segment in ``run_dir/troute``), and ``start_datetime``, ``nts`` and
        ``qts_subdivisions`` taken from the realization's ``time`` block.
        ``routing_overrides`` is merged into that YAML as nested dicts, e.g.
        ``{"compute_parameters": {"cpu_pool": 2}}`` (see
        :func:`~ngen_bmi.routing.build_routing_config`); this is a feature of this
        fork, not of upstream ngen or t-route, which only take the YAML's path
        (README, "routing_overrides"). The config is checked
        before an earlier run in ``run_dir`` is removed. Read the routed flow
        with :meth:`RunResult.routing`.
        """
        self._check_routing_overrides(drop_routing, routing_overrides)
        nprocs = self._resolve_nprocs(nprocs, partition)
        if nprocs > 1 and self.subset is not None:
            raise NotImplementedError("a parallel run of a catchment subset is not supported: "
                                      "the partition config covers the whole hydrofabric")
        # Read it now: with overwrite=True the file may live in run_dir, which is removed below.
        partition_bytes = Path(partition).read_bytes() if partition is not None else None
        run_dir = Path(run_dir).resolve()
        binary = find_ngen(ngen)
        if validate:
            # Before anything is written: a hand-made folder with wrong paths fails here.
            problems = self.plugin_problems(binary)
            if problems:
                raise ValidationError(problems)
        if not drop_routing and "routing" in self.realization:
            # Before an earlier run is removed: a bad t-route config must not cost it.
            build_routing_config(self._routing_source(), run_dir, self.root,
                                 self.realization.get("time", {}), routing_overrides)
        if run_dir.exists() and any(run_dir.iterdir()):
            if not overwrite:
                raise FileExistsError(f"{run_dir} is not empty; pass overwrite=True to replace "
                                      f"an earlier run")
            if not (run_dir / "realization.json").is_file():
                raise FileExistsError(f"{run_dir} does not look like an ngen_bmi run "
                                      f"(no realization.json); not removing it")
            shutil.rmtree(run_dir)
        path, real, checks = self._build(run_dir, drop_routing, routing_overrides)
        needed = required_features(real, {self.hydrofabric.catchments, self.hydrofabric.nexus})
        if nprocs > 1:
            needed.append("NGEN_WITH_MPI")
        check_features(binary, needed)
        if validate:
            self._validate_checks(checks)
        parts = None
        if nprocs > 1:
            parts = run_dir / f"partitions_{nprocs}.json"
            if partition is not None:
                parts.write_bytes(partition_bytes)
            else:
                generate_partitions(find_partition_generator(binary), self.hydrofabric, parts,
                                    nprocs, run_dir / "partition.log", timeout)
        run_ngen(binary, self.hydrofabric, path, run_dir / "ngen.log", self.root, timeout,
                 nprocs=nprocs, partition=parts, mpirun=mpirun, routing="routing" in real,
                 catchments=self.catchment_ids() if self.subset is not None else None,
                 nexus=self.nexus_ids())
        return RunResult(run_dir)

    def _resolve_nprocs(self, nprocs: Optional[int], partition: Optional[PathLike]) -> int:
        """The number of MPI ranks: ``nprocs``, else the partition file's count, else 1."""
        if partition is not None:
            count = partition_count(partition)
            if nprocs is not None and nprocs != count:
                raise ValueError(f"nprocs={nprocs} but {partition} has {count} partitions")
            nprocs = count
        if nprocs is None:
            return 1
        if isinstance(nprocs, bool) or not isinstance(nprocs, int) or nprocs < 1:
            raise ValueError(f"nprocs must be a positive integer, not {nprocs!r}")
        n_cats = len(self.catchment_ids())
        if nprocs > n_cats:
            raise ValueError(f"nprocs={nprocs} is more than the {n_cats} catchments; ngen "
                             f"needs at least one catchment per rank")
        return nprocs
