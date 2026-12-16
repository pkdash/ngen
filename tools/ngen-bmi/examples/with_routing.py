"""Worked example: change a CFE parameter and compare routed flow (t-route) with a baseline.

Uses the 5-catchment gauge_01073000 example in this repository's data/, shortened to
2 days. Its realization has a ``routing`` block, so ``run()`` runs t-route after
the simulation and every routed file stays in the run directory. Run it from
anywhere:

    python tools/ngen-bmi/examples/with_routing.py [--out DIR] [--nprocs N]
    make -C commands ngen-bmi-routing-example [OUT=DIR] [NPROCS=N]

Needs what ``change_parameters.py`` needs, with ngen built with routing and
t-route installed in the venv:

    make -C commands install-troute configure-routing build
"""

import argparse
import tempfile
from pathlib import Path

import pandas as pd

from ngen_bmi import Project
from ngen_bmi.registry import REPO_ROOT

GAUGE = REPO_ROOT / "data" / "gauge_01073000"
REALIZATION = GAUGE / "example_bmi_multi_realization_config_w_routing.json"
HYDROFABRIC = GAUGE / "gauge_01073000.gpkg"
END = "2015-12-02 23:00:00"                 # 48 hourly outputs from 2015-12-01 00:00


def load() -> Project:
    # root is where ngen runs and what the realization's relative paths mean.
    p = Project.load(REALIZATION, hydrofabric=HYDROFABRIC, root=REPO_ROOT)
    p.realization["time"]["end_time"] = END        # t-route's nts and start_datetime follow
    return p


def summarize(run, label: str) -> pd.DataFrame:
    """Peak and mean routed flow per segment (m3/s)."""
    flow = run.routing().groupby("feature_id")["flow"]
    return pd.DataFrame({f"{label} peak": flow.max(), f"{label} mean": flow.mean()})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path,
                        help="directory for the runs (default: a new temporary directory)")
    parser.add_argument("--nprocs", type=int,
                        help="MPI ranks (needs an MPI=ON build); t-route runs on rank 0")
    args = parser.parse_args(argv)
    out = (args.out or Path(tempfile.mkdtemp(prefix="ngen_bmi_routing_"))).resolve()

    # 1. Baseline. The realization's routing block makes run() route the nexus
    #    outputs with t-route (drop_routing=True would skip it).
    project = load()
    baseline = project.run(out / "baseline", nprocs=args.nprocs, overwrite=True)
    print(f"t-route config used: {baseline.routing_config}")

    # 2. The same realization with a slower-draining soil.
    cfe = project.module("cfe")
    cfe.set(satdk=float(cfe.parameters("cat-11223").loc["satdk", "value"]) / 4)
    print("\nChanges:")
    print(pd.DataFrame([c.as_dict() for c in project.changes]).to_string(index=False))
    changed = project.run(out / "changed", nprocs=args.nprocs, overwrite=True)

    # 3. Routed flow, per segment and over time.
    table = summarize(baseline, "baseline").join(summarize(changed, "changed"))
    table["peak change %"] = 100 * (table["changed peak"] / table["baseline peak"] - 1)
    print("\nRouted flow per segment (m3/s):")
    print(table.round(3).to_string())

    q0, q1 = baseline.segment("wb-11223"), changed.segment("wb-11223")
    hourly = pd.DataFrame({"time": q0["time"], "baseline": q0["flow"], "changed": q1["flow"]})
    print("\nwb-11223, first 6 hours (t-route labels the end of each hour):")
    print(hourly.head(6).round(4).to_string(index=False))

    gages = baseline.chanobs()
    if gages.empty:
        print("\nChanobs: empty, because no segment in this network has a gage (rl_gages)")
    else:
        print(f"\nChanobs (gaged segments): {sorted(gages['feature_id'].unique())}")
    print(f"\nRuns, logs, t-route configs and output are in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
