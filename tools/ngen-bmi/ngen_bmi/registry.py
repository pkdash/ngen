"""The ngen-side model registry: ``tools/bmi-wrappers/wrappers.json`` plus installed plugins.

``wrappers.json`` maps a realization's ``model_type_name`` to a registry key,
and the key to its ``bmi_setup`` model (``bmi_setup_key``). Parameter metadata
and routing rules come from the ``bmi_setup`` catalog, not from here.
:func:`model_sources` adds the installed plugins (``ngen_bmi.plugins``), whose
catalog and config format come from the plugin folder.
"""

from __future__ import annotations

import importlib
import json
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, List, Optional, Union

if TYPE_CHECKING:                                  # ngen_bmi.plugins imports this module
    from bmi_setup import Catalog

    from .plugins import Plugin
    from .plugins.schema import ConfigFileRef

__all__ = ["REPO_ROOT", "REGISTRY_PATH", "ModelSource", "load_registry", "matches_model_type",
           "keys_for_model_type", "model_sources", "plugin_codec"]

# tools/ngen-bmi/ngen_bmi/registry.py -> the ngen checkout (editable install).
REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY_PATH = REPO_ROOT / "tools" / "bmi-wrappers" / "wrappers.json"


def load_registry(path: Union[str, Path, None] = None) -> Dict[str, Dict]:
    """Registry entries by key; keys starting with ``_`` are comments."""
    path = Path(path) if path is not None else REGISTRY_PATH
    with open(path, encoding="utf-8") as fp:
        raw = json.load(fp)
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def matches_model_type(model_type_name: Optional[str], entry: Dict) -> bool:
    """Whether a realization's ``model_type_name`` names this registry entry's model.

    The comparison is exact but ignores case: the gauge_01073000 example calls
    PET ``"PET"``. ``bmi_introspect.py`` uses the same rule.
    """
    if not model_type_name:
        return False
    wanted = str(model_type_name).lower()
    return wanted in {t.lower() for t in entry.get("realization_model_types", [])}


def keys_for_model_type(model_type_name: Optional[str], registry: Dict[str, Dict]) -> List[str]:
    """Registry keys whose ``realization_model_types`` include ``model_type_name``."""
    return [key for key, entry in registry.items() if matches_model_type(model_type_name, entry)]


@dataclass(frozen=True, eq=False)
class ModelSource:
    """Where a model's catalog, config codec and Python wrapper come from.

    Built-in models (``wrappers.json``): ``codec`` is a ``bmi_setup`` codec name
    and ``wrapper`` the ``bmi_setup`` model key. Plugins: ``codec`` is a codec
    name or class, ``wrapper`` the wrapper class, or None when the plugin has no
    wrapper that imports (config-only mode).
    """

    key: str
    match_names: FrozenSet[str]
    catalog: Callable[[], "Catalog"]
    codec: Union[str, type, None]
    wrapper: Union[str, type, None]
    entry: Dict = field(default_factory=dict)
    plugin: Optional["Plugin"] = None
    format_options: Dict[str, Any] = field(default_factory=dict)
    pointer: Optional["ConfigFileRef"] = None

    def matches(self, model_type_name: Optional[str]) -> bool:
        return bool(model_type_name) and str(model_type_name).lower() in self.match_names


def _builtin_source(key: str, entry: Dict) -> ModelSource:
    bmi_setup_key = entry.get("bmi_setup_key")

    def catalog():
        from bmi_setup import get_spec, load_catalog
        if not bmi_setup_key:
            raise KeyError(f"registry entry {key!r} has no bmi_setup_key, so ngen_bmi cannot "
                           f"set its parameters")
        if not get_spec(bmi_setup_key).catalog:
            raise KeyError(f"bmi_setup has no parameter catalog for {bmi_setup_key!r}")
        return load_catalog(bmi_setup_key)

    codec = None
    if bmi_setup_key:
        from bmi_setup import get_spec
        try:
            codec = get_spec(bmi_setup_key).codec
        except KeyError:
            codec = None
    return ModelSource(key, frozenset(t.lower() for t in entry.get("realization_model_types", [])),
                       catalog, codec, bmi_setup_key, entry)


def _import_wrapper(plugin: "Plugin") -> Optional[type]:
    """The plugin's wrapper class, or None (with a warning) when it has none that imports."""
    from .plugins.schema import PluginWarning
    if not plugin.wrapper_class:
        return None
    module, _, name = plugin.wrapper_class.partition(":")
    try:
        return getattr(importlib.import_module(module), name)
    except Exception as err:                                      # noqa: BLE001
        warnings.warn(f"plugin {plugin.name}: its wrapper {plugin.wrapper_class} does not import "
                      f"({type(err).__name__}: {err}); using config-only mode", PluginWarning,
                      stacklevel=3)
        return None


def load_codec_class(plugin: "Plugin") -> type:
    """The codec class from the plugin folder's copy of its ``codec`` file (``file.py:Class``)."""
    import importlib.util
    path = plugin.codec_path()
    name = plugin.file.codec.split(":", 1)[1]
    spec = importlib.util.spec_from_file_location(f"ngen_bmi_plugin_codec_{plugin.name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, name)


def plugin_codec(plugin: "Plugin"):
    """(codec, format options, pointer) for a plugin's parameter files.

    The codec is a ``bmi_setup`` format name (``config_format``) or the class
    from the plugin's ``codec`` file; None when the plugin has no parameters,
    or (with a warning) when its codec file does not load.
    """
    from .plugins.schema import PluginWarning
    params = plugin.file.parameters
    if params is None:
        return None, {}, None
    codec: Union[str, type, None] = None
    options: Dict[str, Any] = {}
    if plugin.file.codec:
        try:
            codec = load_codec_class(plugin)
        except Exception as err:                                  # noqa: BLE001
            warnings.warn(f"plugin {plugin.name}: its codec {plugin.file.codec} does not load "
                          f"({type(err).__name__}: {err}); its parameters cannot be read",
                          PluginWarning, stacklevel=3)
    elif params.config_format is not None:
        codec = params.config_format.name
        if codec == "labeled_lines":
            options = {"header_lines": params.config_format.header_lines}
    return codec, options, params.config_file


def _plugin_source(plugin: "Plugin") -> ModelSource:
    def catalog():
        from bmi_setup import Catalog
        path = plugin.catalog_path()
        if path is None:
            raise KeyError(f"plugin {plugin.name!r} has no parameter catalog")
        return Catalog.read(path)

    codec, options, pointer = plugin_codec(plugin)
    return ModelSource(plugin.name, frozenset(plugin.match_names()), catalog, codec,
                       _import_wrapper(plugin), {}, plugin, options, pointer)


def model_sources(registry: Optional[Dict[str, Dict]] = None,
                  plugins: Optional[Dict[str, "Plugin"]] = None) -> Dict[str, ModelSource]:
    """Built-in models (``registry``, default ``wrappers.json``) plus installed plugins.

    ``plugins`` defaults to :func:`ngen_bmi.plugins.installed`. A plugin with a
    built-in's name is an error (``KeyError``).
    """
    if registry is None:
        registry = load_registry()
    if plugins is None:
        from .plugins import installed
        plugins = installed()
    sources = {key: _builtin_source(key, entry) for key, entry in registry.items()}
    for name, plugin in plugins.items():
        if name in sources:
            raise KeyError(f"plugin {name!r} has the name of a built-in model; remove it with "
                           f"'ngen-bmi plugin remove {name}' and install it under another name")
        sources[name] = _plugin_source(plugin)
    return sources
