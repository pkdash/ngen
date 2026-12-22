"""``ngen-bmi``: the plugin functions from a terminal (scripts, Makefile, VS Code tasks).

    ngen-bmi plugin install <path> [--prefix P] [--source DIR] [--no-build] [--no-wrapper]
    ngen-bmi plugin list
    ngen-bmi plugin check <name or file> [RUN_FOLDER]
    ngen-bmi plugin prepare <name> --gpkg G --forcing F --start S --end E --out DIR [--ids ...] [-- extra]
    ngen-bmi plugin run [RUN_FOLDER] [--run-dir OUT] | --realization R --gpkg G [--ids ...] [--root DIR]
    ngen-bmi plugin schema
    ngen-bmi plugin remove <name>
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import registry
from .checks import check
from .runspec import RunSpec
from .schema import PluginError

__all__ = ["main"]


def _ids(values: Optional[List[str]]) -> Optional[List[str]]:
    """``--ids a b`` and ``--ids a,b`` both give ``[a, b]``."""
    if not values:
        return None
    return [v for value in values for v in value.split(",") if v]


def _install(args) -> int:
    plugin = registry.install(args.path, prefix=args.prefix, source=args.source,
                              build=not args.no_build, wrapper=not args.no_wrapper)
    print(f"Installed {plugin.name} in {plugin.folder}\n  library: {plugin.library}\n  wrapper: "
          f"{plugin.wrapper_class or 'none (config-only)'}")
    return 0


def _list(args) -> int:
    found = registry.installed()
    if not found:
        print(f"No plugins installed in {registry.plugins_dir()}")
        return 0
    for name, plugin in found.items():
        file = plugin.file
        sections = [s for s in ("build", "prepare", "parameters", "codec", "wrapper")
                    if getattr(file, s) is not None]
        state = "" if plugin.library.is_file() else "  (MISSING)"
        print(f"{name}  {file.bmi.type}  {file.bmi.model_type_name}\n"
              f"  library: {plugin.library}{state}\n"
              f"  sections: {', '.join(sections) or 'none'}\n"
              f"  wrapper: {plugin.wrapper_class or 'none (config-only)'}")
    return 0


def _check(args) -> int:
    run = RunSpec.load(args.run) if args.run else None
    problems = check(args.plugin, run)
    for p in problems:
        print(f"PROBLEM: {p}")
    if not problems:
        print("OK" + (f": {args.plugin} and run folder {run.folder}" if run else f": {args.plugin}"))
    return 1 if problems else 0


def _prepare(args) -> int:
    run = registry.prepare(args.name, gpkg=args.gpkg, forcing=args.forcing, start=args.start,
                           end=args.end, out=args.out, ids=_ids(args.ids), extra=args.extra)
    count = "all" if run.catchments is None else str(len(run.catchments))
    print(f"Prepared {run.folder} ({count} catchments)\n  realization: {run.realization}\n"
          f"Run it with: ngen-bmi plugin run {run.folder}")
    return 0


def _run(args) -> int:
    if args.realization:
        if args.folder:
            raise PluginError("give a run folder or --realization, not both")
        if not args.gpkg:
            raise PluginError("--realization needs --gpkg")
        run = RunSpec.from_files(realization=args.realization, gpkg=args.gpkg,
                                 ids=_ids(args.ids), root=args.root)
    else:
        run = RunSpec.load(args.folder or ".")
    run_dir = Path(args.run_dir) if args.run_dir else \
        run.folder / "runs" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    from ..project import Project
    result = Project.from_run(run).run(run_dir, ngen=args.ngen)
    print(f"Ran ngen in {run.folder}; outputs in {result.run_dir}")
    return 0


def _schema(args) -> int:
    print(json.dumps(registry.schema(), indent=2))
    return 0


def _remove(args) -> int:
    registry.remove(args.name)
    print(f"Removed plugin {args.name} (its source and built library are kept)")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ngen-bmi", description="Set up and run ngen models.")
    top = parser.add_subparsers(dest="group", required=True)
    plugin = top.add_parser("plugin", help="install, prepare and run model plugins")
    sub = plugin.add_subparsers(dest="command", required=True)

    p = sub.add_parser("install", help="build a model and register its plugin")
    p.add_argument("path", help="model repo holding ngen-plugin.json, or a plugin file")
    p.add_argument("--prefix", help="install prefix (default: the plugin's build.prefix)")
    p.add_argument("--source", help="model checkout, for a plugin file kept outside it")
    p.add_argument("--no-build", action="store_true", help="the library is already built")
    p.add_argument("--no-wrapper", action="store_true", help="skip the Python wrapper")
    p.set_defaults(func=_install)

    p = sub.add_parser("list", help="installed plugins")
    p.set_defaults(func=_list)

    p = sub.add_parser("check", help="check a plugin, and a run folder against it")
    p.add_argument("plugin", help="installed plugin name, plugin file or model repo")
    p.add_argument("run", nargs="?", help="run folder (with ngen-run.json) or run file")
    p.set_defaults(func=_check)

    p = sub.add_parser("prepare", help="make a run folder with the plugin's prepare command",
                       epilog="Arguments after -- are passed to the prepare command unchanged.")
    p.add_argument("name")
    for opt in ("gpkg", "forcing", "start", "end", "out"):
        p.add_argument("--" + opt, required=True)
    p.add_argument("--ids", nargs="+", help="catchment ids (space- or comma-separated)")
    p.set_defaults(func=_prepare)

    p = sub.add_parser("run", help="run ngen on a run folder, or on a realization and gpkg")
    p.add_argument("folder", nargs="?", help="run folder (default: the current folder)")
    p.add_argument("--run-dir", help="where outputs go (default: <run folder>/runs/<date-time>)")
    p.add_argument("--realization")
    p.add_argument("--gpkg")
    p.add_argument("--ids", nargs="+")
    p.add_argument("--root", help="ngen's working folder (default: the realization's folder)")
    p.add_argument("--ngen", help="ngen binary (default: NGEN_BIN, cmake_build/ngen or PATH)")
    p.set_defaults(func=_run)

    p = sub.add_parser("schema", help="print the plugin file's JSON Schema")
    p.set_defaults(func=_schema)

    p = sub.add_parser("remove", help="delete an installed plugin's folder")
    p.add_argument("name")
    p.set_defaults(func=_remove)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: List[str] = []
    if "--" in argv:   # everything after -- goes to the prepare command unchanged
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    args = _parser().parse_args(argv)
    if extra and args.command != "prepare":
        _parser().error("arguments after -- are only for 'plugin prepare'")
    args.extra = extra
    try:
        return args.func(args)
    except (PluginError, OSError, ValueError, KeyError, RuntimeError) as e:
        # RuntimeError: ngen or validation failed (NgenRunError, ValidationError).
        message = e.args[0] if isinstance(e, KeyError) and e.args else e
        print(f"ERROR: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
