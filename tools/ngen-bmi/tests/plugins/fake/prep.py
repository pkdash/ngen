"""Fake plugin prepare command: writes a run folder in the current directory.

Copies the GeoPackage to config/hf.gpkg, writes one key=value init config per
catchment, a global realization and ngen-run.json. Unknown arguments are saved
to prep-args.json; ``--no-run-file`` skips ngen-run.json, ``--fail`` exits 4.
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
for name in ("gpkg", "forcing", "library", "start", "end", "out", "ids"):
    parser.add_argument("--" + name)
args, extra = parser.parse_known_args()

out = Path.cwd()
(out / "config").mkdir(exist_ok=True)
shutil.copy(args.gpkg, out / "config" / "hf.gpkg")
if args.ids:
    ids = args.ids.split(",")
else:
    con = sqlite3.connect(args.gpkg)
    ids = [r[0] for r in con.execute("SELECT divide_id FROM divides")]
    con.close()
for cat in ids:
    (out / "config" / f"fake_{cat}.ini").write_text("depth=1.0\nscalar=1.5\n")
realization = {
    "global": {
        "formulations": [{"name": "bmi_c++", "params": {
            "model_type_name": "FAKE", "library_file": args.library,
            "init_config": "config/fake_{{id}}.ini", "main_output_variable": "q_out",
            "uses_forcing_file": False}}],
        "forcing": {"path": args.forcing, "provider": "NetCDF"},
    },
    "time": {"start_time": args.start, "end_time": args.end, "output_interval": 3600},
}
(out / "realization.json").write_text(json.dumps(realization, indent=2))
(out / "prep-args.json").write_text(json.dumps({"args": vars(args), "extra": extra,
                                                "cwd": os.getcwd()}))
print("prepared", len(ids), "catchments")
if "--no-run-file" not in extra:
    (out / "ngen-run.json").write_text(json.dumps({
        "schema_version": 1, "realization": "realization.json",
        "catchment_data": "config/hf.gpkg", "nexus_data": "config/hf.gpkg",
        "catchments": ids if args.ids else "all"}))
if "--fail" in extra:
    sys.exit(4)
