"""The plugin file (``ngen-plugin.json``) and run file (``ngen-run.json``).

Written against the ``pydantic.v1`` API, which pydantic 1.10.17+ and 2.x both
provide: t-route's ``troute.config`` pins pydantic 1.10 in the same environment.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

from pydantic.v1 import BaseModel, Extra, Field, ValidationError, conint, constr, root_validator

try:  # Python 3.8+ has typing.Literal; keep the import in one place.
    from typing import Literal
except ImportError:  # pragma: no cover
    from typing_extensions import Literal

__all__ = ["PLUGIN_FILE", "RUN_FILE", "PLACEHOLDERS", "PREPARE_PLACEHOLDERS", "PluginError",
           "PluginWarning", "BmiSection", "BuildSection", "PrepareSection", "ConfigFormat",
           "ConfigFileRef", "ParametersSection", "WrapperSection", "PluginFile", "RunFile",
           "load_plugin_file", "load_run_file", "json_schema", "placeholders_in"]

PLUGIN_FILE = "ngen-plugin.json"
RUN_FILE = "ngen-run.json"

#: Every placeholder a plugin file may use.
PLACEHOLDERS = frozenset({"prefix", "source", "library", "python",
                          "out", "gpkg", "forcing", "start", "end", "ids"})
#: The ones that only have a value while a run folder is being prepared.
PREPARE_PLACEHOLDERS = frozenset({"out", "gpkg", "forcing", "start", "end", "ids"})

_PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")


class PluginError(Exception):
    """A plugin file, install, prepare command or run folder is not usable."""


class PluginWarning(UserWarning):
    """Something optional about a plugin did not work (its wrapper, the ngen check, ...)."""


class _Model(BaseModel):
    class Config:
        extra = Extra.forbid
        allow_population_by_field_name = True


class BmiSection(_Model):
    """How ngen loads the model and how realization modules are matched to it."""

    type: Literal["bmi_c", "bmi_c++", "bmi_fortran", "bmi_python"]
    model_type_name: str
    aliases: List[str] = []
    library: str


class BuildSection(_Model):
    """A command run from the source folder that installs the model under ``prefix``."""

    command: List[str]
    prefix: str
    env: Dict[str, str] = {}


class PrepareSection(_Model):
    """A command, run in the run folder, that writes the model's inputs and ``ngen-run.json``."""

    python: Optional[constr(regex=r"^\d+(\.\d+)*$")] = None
    requirements: Optional[str] = None
    command: List[Union[str, List[str]]]


class ConfigFormat(_Model):
    name: Literal["key_value", "namelist", "labeled_lines"]
    header_lines: conint(ge=0) = 0


class ConfigFileRef(_Model):
    """Where the parameter file is: the file named on ``line`` N or by ``key`` K of init_config."""

    line: Optional[conint(ge=1)] = None
    key: Optional[str] = None

    @root_validator(skip_on_failure=True)
    def _one_of(cls, values):
        if (values.get("line") is None) == (values.get("key") is None):
            raise ValueError("config_file needs exactly one of 'line' or 'key'")
        return values


class ParametersSection(_Model):
    catalog: str
    config_format: Optional[ConfigFormat] = None
    config_file: Optional[ConfigFileRef] = None


class WrapperSection(_Model):
    """The model's Python BMI wrapper (normally from pkdash/BMI); optional."""

    import_: constr(regex=r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$") = Field(..., alias="import")
    requirement: Optional[str] = None
    build_env: Dict[str, str] = {}


class PluginFile(_Model):
    """``ngen-plugin.json``: what a model is and how to build, prepare and parameterize it."""

    schema_url: Optional[str] = Field(None, alias="$schema")
    schema_version: Literal[1]
    name: constr(regex=r"^[a-z][a-z0-9_]*$")
    description: str = ""
    bmi: BmiSection
    build: Optional[BuildSection] = None
    prepare: Optional[PrepareSection] = None
    parameters: Optional[ParametersSection] = None
    codec: Optional[constr(regex=r"^[^:]+\.py:[A-Za-z_]\w*$")] = None
    wrapper: Optional[WrapperSection] = None

    @root_validator(skip_on_failure=True)
    def _check(cls, values):
        params = values.get("parameters")
        if params is not None and params.config_format is None and values.get("codec") is None:
            raise ValueError("parameters needs a config_format, or a top-level codec")
        problems = []
        for where, text, allowed in _templated(values):
            for name in _PLACEHOLDER.findall(text):
                if name not in allowed:
                    hint = " (only in prepare.command)" if name in PREPARE_PLACEHOLDERS else ""
                    problems.append(f"{where}: unknown placeholder ${{{name}}}{hint}")
        if problems:
            raise ValueError("; ".join(problems))
        return values


def _templated(values: Dict[str, Any]) -> Iterator[tuple]:
    """``(where, text, allowed placeholders)`` for every string that is filled in."""
    general = PLACEHOLDERS - PREPARE_PLACEHOLDERS
    yield "bmi.library", values["bmi"].library, general - {"library", "python"}
    build = values.get("build")
    if build is not None:
        for i, arg in enumerate(build.command):
            yield f"build.command[{i}]", arg, general
        yield "build.prefix", build.prefix, frozenset()
        for k, v in build.env.items():
            yield f"build.env.{k}", v, general
    prepare = values.get("prepare")
    if prepare is not None:
        for i, arg in enumerate(prepare.command):
            for j, part in enumerate(arg if isinstance(arg, list) else [arg]):
                yield f"prepare.command[{i}]" + (f"[{j}]" if isinstance(arg, list) else ""), \
                    part, PLACEHOLDERS
    wrapper = values.get("wrapper")
    if wrapper is not None:
        for k, v in wrapper.build_env.items():
            yield f"wrapper.build_env.{k}", v, general - {"python"}


def placeholders_in(text: str) -> List[str]:
    """The ``${name}`` placeholder names in ``text``, in order."""
    return _PLACEHOLDER.findall(text)


class RunFile(_Model):
    """``ngen-run.json``: how to run ngen on a run folder (paths relative to it, or absolute)."""

    schema_url: Optional[str] = Field(None, alias="$schema")
    schema_version: Literal[1]
    realization: str
    catchment_data: str
    nexus_data: str
    catchments: Union[Literal["all"], List[str]] = "all"
    nexus: Union[Literal["all"], List[str], None] = None


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PluginError(f"{what} not found: {path}") from None
    except (OSError, ValueError) as e:
        raise PluginError(f"{path}: not a readable JSON {what}: {e}") from None


def _parse(model, path: Path, what: str):
    try:
        return model.parse_obj(_read_json(path, what))
    except ValidationError as e:
        raise PluginError(f"{path}: invalid {what}:\n{e}") from None


def load_plugin_file(path: Union[str, Path]) -> PluginFile:
    """Read and validate a plugin file; errors name the file and the bad fields."""
    return _parse(PluginFile, Path(path), "plugin file")


def load_run_file(path: Union[str, Path]) -> RunFile:
    """Read and validate a run file."""
    return _parse(RunFile, Path(path), "run file")


def json_schema() -> Dict[str, Any]:
    """The JSON Schema of the plugin file (a copy is kept as ``ngen-plugin.schema.json``)."""
    schema = PluginFile.schema(by_alias=True)
    schema["$id"] = "ngen-plugin.schema.json"
    return schema
