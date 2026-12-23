# ngen_bmi

Set up, parameterize and run an ngen realization from Python. The `pymt_*` BMI wrappers, through
`bmi_setup` (pkdash/BMI), decide what a parameter is called, its type and its length. ngen runs
the simulation.

## Before you start (devcontainer)

Run these once, from the repo root inside the devcontainer, in this order. The Python code below
needs all of them.

```sh
make -C commands setup-venv          # creates the workspace venv .venv-linux (numpy<2)
make -C commands configure-fortran   # ngen with BMI C + Fortran (CFE, PET, SLoTH, Noah-OWP)
make -C commands build               # builds ngen and the model libraries the realization loads
make -C commands install-bmi-wrappers BMI_REF=add-bmi-setup FORCE=1   # pymt_* wrappers
make -C commands install-ngen-bmi    # bmi_setup (pkdash/BMI) and ngen_bmi, editable
```

- **Build configuration.** The default `make -C commands configure` turns off BMI C and Fortran.
  A binary built that way cannot run CFE, PET or Noah, so `run()` raises `NgenRunError`. Check
  the active configuration with `make -C commands show-config`.
- **Planning parallel runs?** Use `make -C commands configure-fortran MPI=ON` instead. The binary
  still runs serially, and you avoid a full clean rebuild later. See
  [Parallel runs (MPI)](#parallel-runs-mpi).
- **Routed runs (t-route)?** Replace the `configure-fortran` step with
  `make -C commands install-troute configure-routing` (then `build`). `configure-routing` is
  `configure-fortran` plus embedded Python, which turns on routing, and takes `MPI=ON` too.
  Without it, a realization with a `routing` block needs `run(..., drop_routing=True)`. See
  [Routing (t-route)](#routing-t-route).
- **Missing wrappers.** `install-bmi-wrappers` skips any wrapper whose native library is missing
  and tells you which `build-*-lib` target to run. With `build` done first, CFE, Noah-OWP and
  PET install. SMP, SFT and LASAM need `build-smp-lib`, `build-sft-lib` and `build-lasam-lib`
  unless your configure turned them on. Ignore the skips for models you don't use.
- **Activate the venv.** Every package above goes into `.venv-linux`, and the Make targets call
  its interpreter directly. To run your own Python (a script, `python -m pytest`, a REPL),
  activate it first, from the repo root:

  ```sh
  source .venv-linux/bin/activate
  ```

  Or call `.venv-linux/bin/python` directly. The venv is a Linux build, so use it only inside
  the container.
- **Working directory.** Start Python from the repo root, or pass `root=` to `Project.load`.
  Relative paths such as `data/...` are resolved from there.

### Next sessions

The setup does not need repeating. The repo folder is bind-mounted from the host, so
`cmake_build/ngen`, the model libraries in `extern/*/cmake_build/` and `.venv-linux` are kept
when the container is reopened, restarted or rebuilt. A new session only needs
`source .venv-linux/bin/activate`.

Rebuild only in these cases:

- **Code changed.** After a `git pull`, a submodule update or your own edits to model or ngen
  code, run `make -C commands build`. If a library that a wrapper links changed, also run
  `install-bmi-wrappers ... FORCE=1`.
- **Configuration changed.** Every `configure-*` target writes to the same `cmake_build`. After
  `configure` or `configure-python` and a `build`, ngen no longer runs CFE or Noah. Check with
  `make -C commands show-config`. To restore it, run `configure-fortran` and then `build`.
- **Container image changed.** After the Dockerfile changes and the container is rebuilt, the
  system libraries (NetCDF, gfortran, ...) may differ from the ones the binaries were linked
  against. If ngen or a wrapper then fails to load a `.so`, run `make -C commands rebuild` and
  reinstall the wrappers with `FORCE=1`.
- **`/opt` or the home folder was wiped.** The compiled Boost (`/opt/boost-built`), installed
  model plugins (`~/.local/share/ngen/plugins`) and their builds (UEB: `~/.local/ueb`) live in the
  container, not the repo, so a container rebuild removes them. Only plugins need them; restore
  them with `setup-boost` and then `plugin-install` (see [Model plugins](#model-plugins)). ngen
  itself and CFE, Noah-OWP and PET do not use them.

## Preparing input data

`ngen_bmi` starts from files that already exist: a hydrofabric subset (`.gpkg`), forcings, the
per-catchment model configs and a realization. [NGIAB_data_preprocess](https://github.com/CIROH-UA/NGIAB_data_preprocess)
(`ngiab-data-preprocess` on PyPI) makes all four for a gage or catchment. Run it once per domain
and simulation period, before `Project.load`.

**Don't install it into `.venv-linux`.** It pins exact versions of dask, xarray, zarr, s3fs,
requests and Flask, and limits Python to 3.12 or older. In the wrapper venv those pins would
conflict with `bmi_setup` and the `pymt_*` wrappers. Nothing in `ngen_bmi` imports it, because
the two hand over files only. The make target therefore runs it in its own environment:

```sh
make -C commands prepare-data GAGE=10109001 START=2010-10-01 END=2011-09-30
```

- **What it does:** subsets, makes forcings and writes the realization (`-sfr`) into
  `data/gage-10109001/`.
- **Environment:** the target uses `uvx` if it is on `PATH`. Otherwise run
  `make -C commands setup-prep-venv` once; it creates `.venv-prep`, which is gitignored.
- **Apple silicon: run it on the macOS host, not in the devcontainer.** The container is Linux
  arm64, and the tool's dependency `exactextract==0.2.0` has no Linux arm64 wheel; its source
  build fails. Both targets stop with this message there. Run the same command in a host
  terminal from the repo root, with [uv](https://docs.astral.sh/uv/) installed. The output goes
  to the bind-mounted `data/`, so the container sees it, and the hydrofabric download in the
  host's `~/.ngiab/` survives container rebuilds. On x86_64, the container works.
- **Windows.** On a usual x86_64 PC, run the make target in the devcontainer, which is Linux
  x86_64 there. The Windows host has no `make`, and the target needs bash. To run the prep on
  the host anyway, for example on Windows on ARM, where the container is Linux arm64, call the
  tool directly with `uv`, from the repo root in PowerShell:

  ```powershell
  uvx --from ngiab-data-preprocess==4.9.4 cli -i gage-10109001 -sfr --start 2010-10-01 --end 2011-09-30 -o "$PWD\data\gage-10109001"
  ```

  The output goes to the same `data\gage-<id>\` layout. This has not been tested on Windows. On
  Windows on ARM, some dependencies may have no wheels.
- **Version:** `ngiab-data-preprocess` is pinned with `NGIAB_PREP_VERSION`, 4.9.4 by default.
- **Other options:** pass the CLI arguments yourself, as in
  `PREP_ARGS="-i cat-5173 -sfr --start ... --end ... -o $PWD/data/cat-5173"`. See the tool's
  README for the options, such as `--source aorc` and `--lstm`.
- **First run:** it asks two questions:
  - whether to use the default output directory; answer `y`, because `-o` overrides it anyway;
  - whether to download the CONUS hydrofabric, several GB, into `~/.ngiab/`.

  On x86_64, if you run it in the devcontainer, `~` is not bind-mounted there, so the
  hydrofabric download is lost when the container is rebuilt.
- **No `--run`:** that flag starts the NGIAB Docker image. Use `Project.run` instead.

The output layout is `data/gage-<id>/config/` (the `gage-<id>_subset.gpkg`, `realization.json`
and `cat_config/<model>/`) and `data/gage-<id>/forcings/`. Point `Project.load` at it:

```python
p = Project.load("data/gage-10109001/config/realization.json",
                 hydrofabric="data/gage-10109001/config/gage-10109001_subset.gpkg",
                 root="data/gage-10109001")
```

`root=` is required. The realization's paths, such as `./config/cat_config/CFE/{{id}}.ini`
and `./forcings/forcings.nc`, are relative to the output folder, because NGIAB starts ngen
there. Without `root=`, they are resolved from the current directory.

**Paths into the NGIAB image are remapped.** The generated files point at the NGIAB Docker
image: `library_file` is `/dmod/shared_libs/<lib>`, and Noah's `parameter_dir` is
`/dmod/datasets/static/`. When such a path does not exist, `ngen_bmi` replaces it with the local
build and issues a `LocalizationWarning`:
- **Libraries:** the library of the same name, searched in the folders listed in
  `NGEN_BMI_LIBRARY_PATH` (colon-separated), then in `extern/*/cmake_build/`, then in
  `~/.local/*/lib/`. The last is where models built outside ngen usually install, such as UEB
  (`~/.local/ueb/lib`); see
  [doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md](../../doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md).
- **Data directories and files:** the path given by the registry's `local_config_dirs` or
  `local_config_files`. For Noah's `parameter_dir` that is
  `extern/noah-owp-modular/noah-owp-modular/parameters/`; for LASAM's `soil_params_file`, NGIAB's
  `/dmod/datasets/static/vG_default_params.dat` becomes
  `extern/lgar-c/LGAR-C/data/vG_default_params.dat`. The edit is made in the config copies
  written to `<run_dir>/configs/<model>/`.

The prepared folder itself is never edited, so it still runs in NGIAB.

**Noah version.** NGIAB's Noah configs set `stomatal_resistance_option = 4` and
`evap_srfc_resistance_option = 5`. Noah reads these options in `initialize`, before any `set()`,
and the older pin (0abb891, 2024-09) aborts on them. The `noah-owp-modular` submodule is now
pinned at f80bd28, the commit CIROH-UA/ngen `ngiab` uses, which accepts both. After pulling
this change:

```sh
git submodule update -- extern/noah-owp-modular/noah-owp-modular
make -C commands build TARGETS="ngen surfacebmi"
make -C commands install-bmi-wrappers BMI_REF=add-bmi-setup FORCE=1   # rebuilds pymt_noah_owp
```

## Usage

```python
from ngen_bmi import Project

p = Project.load("data/gauge_01073000/example_bmi_multi_realization_config_w_routing.json",
                 hydrofabric="data/gauge_01073000/gauge_01073000.gpkg")

p.modules()                                    # {registry key: model_type_name}; keys for p.module()
cfe = p.module("cfe")                          # found through wrappers.json realization_model_types
cfe.parameters()                               # DataFrame: catalog plus live values, route per parameter
cfe.set(satdk=2.0e-5, b=8.0)                   # every catchment: edits copies of the config files
cfe.set(refkdt=3.0, catchments=["cat-11223"])  # one catchment
cfe.set(max_gw_storage=0.02)
p.module("noah").set(SMCMAX=0.40)              # no config key: model_params, one value per soil layer
p.module("pet").set(zero_plane_displacement_height_m=0.001)   # PET is config-only

run = p.run("runs/exp1")                       # validate, write, run ngen, then t-route
run.catchment("cat-11223")                     # DataFrame of cat-11223.csv
run.nexus("nex-11224")                         # DataFrame of nex-11224_output.csv
run.routing()                                  # routed flow, velocity, depth for every segment
run.segment("wb-11223")                        # one segment

run = p.run("runs/exp2", drop_routing=True)    # no t-route (any build): faster, for sweeps
```

## How a change reaches ngen

Each `set()` call reaches ngen by one of two **routes**:

- **`model_params`**: the value is written to the module's `model_params` block in the
  realization. ngen initializes the model from its usual config files, then applies the value
  with BMI `SetValue` right after `initialize()`. No config file is changed.
- **`init_config`**: the module's config files are copied into `<run_dir>/configs/<model>/` and
  the value is edited in the copies. The realization's `init_config` points at the copies, so
  the model reads the new value during `initialize()`. The original config files are not changed.

### Which route a parameter takes

A parameter with a config key in the catalog is **edited in the config** (`init_config`). That
is how the model is meant to be configured: it reads the value during `initialize()` and
computes everything that depends on it. `validate()` then opens the wrapper on the edited config
and reads the value back through BMI, which catches a catalog whose `config_key` is wrong.

`model_params` is used only when there is no config edit to make:

- the parameter has no config key (Noah-OWP's soil and vegetation parameters come from its
  `.TBL` tables, which ngen_bmi does not edit);
- or the first catchment's config has no line for the key and the catalog gives no
  `config_default` for it (CFE's `K_lf` in configs that leave it out). With a
  `config_default`, the model reads the key with a default, so ngen_bmi appends the line instead.

Setting a parameter after `initialize()` does not always give the same results as setting it in
the config file: some models compute other quantities from a parameter during `initialize()`, and
a later `SetValue` does not update them (CFE's `max_gw_storage`; LASAM ignores `SetValue`
unless its config says `calib_params=true`). That is why the config comes first. For the
`model_params` route, the catalog status (from the `bmi_setup` equivalence tests) still matters:

| Catalog status | What the tests found | `model_params` route |
|---|---|---|
| `equivalent` | `SetValue` after `initialize()` gives results bit-identical to a config edit | used |
| `unexercised` | Compared, but changing the value had no visible effect in the test | used; `validate()` warns |
| `untested` | The BMI path works but was never compared with a config edit | used; `validate()` warns |
| `differs` | `SetValue` after `initialize()` gives different results from a config edit | only when forced; `validate()` warns |
| `none` | Not a BMI variable; config file only (all PET parameters, for example) | never |

If neither route is possible (a config-only parameter whose key is missing from the config, or a
`differs` parameter with no config key), `set()` raises `NotSettable`.

If the input realization already sets the parameter in `model_params` (NGIAB's calibrated
realizations set CFE's `b`, `satdk`, `max_gw_storage` and others this way), ngen would apply that
value after `initialize()` and undo the config edit. The realization ngen_bmi writes therefore
leaves that entry out, `write()` warns (`ValidationWarning`), and `changes.json` records the
removed value as `replaced_model_params`.

`cfe.parameters()` shows the catalog status and the chosen route for each parameter.

### Forcing a route

Pass `route="model_params"` or `route="init_config"` to `set()` to override the default:

```python
cfe.set(satdk=2.0e-5, route="model_params")          # SetValue after initialize; "equivalent"
cfe.set(max_gw_storage=0.02, route="model_params")   # catalog says "differs": validate() warns
```

The override must be possible, or `set()` raises `NotSettable`:

- `model_params` needs the parameter to be a BMI variable. Forcing it for a `differs` parameter
  is allowed, but `validate()` warns that the results are known to differ from a config edit.
- `init_config` needs a config key for the parameter in the catalog.

### All catchments vs. some catchments

```python
cfe.set(refkdt=2.0)                            # every catchment
cfe.set(refkdt=3.0, catchments=["cat-11223"])  # cat-11223 only
```

`cat-11223` gets 3.0 and every other catchment gets 2.0. The catchment-specific value always wins,
in the same way as a `catchments.<id>` entry in a realization overrides `global`.

## What `run()` does

- **Paths.** The working directory for ngen is `root` (default: the current directory at
  `Project.load`). Relative paths in the realization and inside model configs are resolved from
  there, the same way as when ngen runs by hand. The written `realization.json` uses absolute
  paths.
- **Output.** Output goes to `run_dir` (`output_root`), along with `ngen.log`, `changes.json` and
  the edited configs.
- **Validation.** `validate()` runs first. It opens each changed module's wrapper once per
  distinct config, applies every change and checks that each value reads back exactly.
- **Errors.** `NgenRunError` is raised for any of these:
  - ngen exits non-zero (the message has the end of the log);
  - ngen logs that it skipped a parameter;
  - ngen logs that it could not start t-route (`Unable to import a supported routing module`),
    even though it exits 0;
  - the binary was built without a feature the realization needs (from `ngen --info`).
- **Binary.** The `ngen` binary is the `ngen=` argument, then `$NGEN_BIN`, then
  `cmake_build/ngen`, then `PATH`.

### Parallel runs (MPI)

`run(..., nprocs=N)` splits the catchments across `N` MPI ranks. It follows the same steps as
running ngen by hand, and as CIROH-UA/ciroh_pyngiab:

```python
p.run("runs/exp1", nprocs=4, drop_routing=True)                          # partitionGenerator, then mpirun -n 4
p.run("runs/exp1", nprocs=4, partition="parts.json", drop_routing=True)  # bring your own partition config
p.run("runs/exp1", partition="parts.json", drop_routing=True)            # N = the file's partition count
p.run("runs/exp1", drop_routing=True)                                    # serial (also nprocs=1)
```

1. The partition config is copied, or written by `partitionGenerator <cats> <nexus> <out> N '' ''`,
   to `run_dir/partitions_<N>.json`. The generator's output goes to `run_dir/partition.log`.
2. ngen runs as `mpirun -n N ngen <cats> all <nexus> all realization.json partitions_<N>.json`.
   Every rank writes to the same `run_dir` and to `ngen.log`. Results are read the same way as
   for a serial run, and the skipped-parameter check still applies.

Requirements and lookup:

- **MPI build.** The binary must be built with `NGEN_WITH_MPI` (checked with `ngen --info`).
  Open MPI is in the devcontainer image. Build with:

  ```sh
  make -C commands clean                  # MPI changes the compiler to mpicxx
  make -C commands configure-fortran MPI=ON   # MPI=ON works with any configure-* target
  make -C commands build                  # also builds partitionGenerator
  ```

  A build after `clean` recompiles everything. If the compiler dies with
  `Killed signal terminated program cc1plus`, the container ran out of memory. Use fewer
  parallel jobs (`make` resumes where it stopped):

  ```sh
  make -C commands build JOBS=4
  ```

  Don't use `rebuild` for this: it reconfigures with the default (non-MPI) `configure`.
- **`partitionGenerator`.** Looked up from `$NGEN_PARTITION_GENERATOR`, then next to the
  ngen binary, then `PATH`.
- **`mpirun`.** Looked up from the `mpirun=` argument, then `$NGEN_MPIRUN`, then `mpirun` or
  `mpiexec` on `PATH`.
- **Limits.** `N` can't be more than the number of catchments. If `nprocs` and `partition` are
  both given, they must agree.
- **Container defaults.** When run as root (the devcontainer), `ngen_bmi` sets
  `OMPI_ALLOW_RUN_AS_ROOT=1` and `OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1`. When `N` is more than
  the CPU count, it sets `OMPI_MCA_rmaps_base_oversubscribe=1`. Values you set yourself win.

### Routing (t-route)

A realization with a `routing` block runs t-route after the catchment simulation, as ngen does
by hand: ngen routes the nexus outputs on rank 0 once every rank has finished. `drop_routing=True`
removes the block and runs without t-route, which is faster and works with any build. A
realization without a `routing` block is never routed.

```python
run = p.run("runs/exp1")                         # serial; nprocs=N works the same way
run.routing()        # time, feature_id, flow (m3/s), velocity (m/s), depth (m): every segment
run.segment(11223)   # also "wb-11223" or "cat-11223"
run.chanobs()        # time, feature_id, streamflow at gaged segments (empty if none)
run.routing_config   # run_dir/routing_config.yaml, the t-route config this run used

p.run("runs/exp2", routing_overrides={"compute_parameters": {"cpu_pool": 4}})
```

t-route gets its own copy of the realization's YAML, `run_dir/routing_config.yaml`:

- **Paths.** Input paths (hydrofabric, waterbody file, restart and data-assimilation files) are
  made absolute against `root`. t-route reads the nexus outputs from `run_dir`, and every output
  folder its config sets (Chanobs, lakeout, CSV, parquet, lastobs, restart, log) moves to `run_dir`,
  so nothing is written to `root`.
- **Routed flow.** A `stream_output` block writes flow, velocity and depth for every segment to
  one NetCDF file in `run_dir/troute/`. `feature_id` is the number of the hydrofabric's
  `wb-`/`cat-` id. Each value is labelled with the end of its interval, so the first time is
  `start_time + output_interval`.
- **Time.** `start_datetime`, `nts` and `qts_subdivisions` come from the realization's `time`
  block, so they always match the simulation. ngen's `end_time` is inclusive: 48 hourly outputs
  with t-route's `dt` of 300 s give `nts = 576`. t-route's `dt` must divide `output_interval`.
  Values are written every output interval, or the first multiple of it that is at least
  5 minutes (t-route's minimum).
- **`cpu_pool`** is capped at the CPUs the process may use.
- **`routing_overrides`** changes t-route settings for one run (see below).
- **Checked first.** The config is built before an earlier run in `run_dir` is removed, so a bad
  setting raises `ValueError` and the earlier run is kept.

#### `routing_overrides` (new in this fork)

`routing_overrides` is part of this fork's `ngen_bmi`. Upstream ngen (CIROH-UA and NOAA-OWP) and
t-route have nothing like it. There, the realization's `routing` block holds only
`t_route_config_file_with_path`, which ngen passes unchanged to t-route, and t-route reads the
YAML as it is. To change a t-route setting for one run, you edit the YAML, which changes every
run that uses it, or keep a hand-made copy for each run. Either way, you have to keep its
`start_datetime` and `nts` in step with the realization's `time` block yourself.

`ngen_bmi` writes a new `run_dir/routing_config.yaml` for every run, so hand edits to that copy
don't last. `routing_overrides` is how you change t-route's settings for a single run:

- **One run, source untouched.** The YAML in `data/` is never edited, so runs with different
  t-route settings can sit side by side, just as runs with different model parameters do.
- **Kept consistent.** The overrides are merged in as nested dicts; keys you don't name keep
  their YAML values. The time keys are worked out after the merge, so an override of `dt` gets
  a matching `nts` and `qts_subdivisions`. Paths in overrides follow the same rules as the YAML's:
  inputs become absolute, output folders move into `run_dir`. A key you give explicitly is
  kept as given, even a derived one.
- **Recorded.** Each run's `routing_config.yaml` is exactly what t-route ran with.
- **Checked first.** A bad value, such as a `dt` that doesn't divide `output_interval` or a
  stream-output frequency under 5 minutes, raises `ValueError` before anything is written.
  Overrides on a run without routing (no `routing` block, or `drop_routing=True`) also raise,
  so they are never silently ignored.

```python
p.run("runs/pool4", routing_overrides={"compute_parameters": {"cpu_pool": 4}})
p.run("runs/dt60", routing_overrides={
    "compute_parameters": {"forcing_parameters": {"dt": 60}}})          # nts re-derived
p.run("runs/logs", routing_overrides={
    "log_parameters": {"log_directory": "logs/"}})       # any value: LOG_*.log goes to run_dir
p.write("runs/look", routing_overrides={...})    # inspect the YAML without running ngen
```

Use overrides for t-route's own settings. They also win over the keys `ngen_bmi` sets to connect
t-route to the run: `qlat_input_folder`, `binary_nexus_file_folder` and
`stream_output_directory`. Overriding those can send t-route somewhere other than ngen's
nexus outputs, or leave `routing()` without the routed flow.

Requirements:

- **Routing build.** `make -C commands install-troute configure-routing build`.
  `install-troute` builds t-route from `extern/t-route` into `.venv-linux`. ngen's embedded
  Python uses the venv `ngen_bmi` runs from: `run()` passes it to ngen through `VIRTUAL_ENV` and
  `PATH` even when the venv is not activated, and under MPI each rank starts through
  `env PATH=...` so t-route's worker processes find the venv's Python.
- **Reading output** needs `netCDF4`, which `install-troute` installs
  (`pip install ngen-bmi[routing]` elsewhere).
- **Only NetCDF stream output is read.** A `stream_output_type` override of `.csv` or `.pkl`
  still runs, but `routing()` reads only `.nc` files.

**Not supported yet:** input realizations that already have a `catchments` block.

There is no setter for the simulation period yet. To shorten a run, edit
`p.realization["time"]` before `run()`; t-route's `start_datetime` and `nts` follow it.

## Known upstream issues

These model bugs shape what `ngen_bmi` does and what `make -C commands test-ngen-bmi` expects. Each
has a ticket draft in the repo root, ready to file upstream. When a fix lands, update the
catalog or the library as described below.

| Model | Issue | Ticket | Effect here | When the fix lands |
|---|---|---|---|---|
| TOPMODEL | `get_var_nbytes` reports `nstep` items for the 8 calibration parameters, so the wrapper's `get_value`/`set_value` overrun them in stand-alone mode. ngen's framework mode is not affected. | [`topmodel-issue-ticket.md`](../../topmodel-issue-ticket.md) | The wrapper needs a fixed `libtopmodelbmi.so`. With an unfixed one, the wrapper test fails `CatalogMismatch` (950 elements per parameter). Until then, put a fixed library first with `LD_LIBRARY_PATH=<dir> make -C commands test-ngen-bmi`. | Move the `extern/topmodel/topmodel` pointer to the fix, or backport it to ngen's pin `a4cb3ba` (upstream `master` needs Boost ≥ 1.86), then `build-topmodel-lib` and reinstall `pymt_topmodel`. |
| CFE | `Set_value` checks for the name `storage_max_m` instead of `max_gw_storage`, so changing `max_gw_storage` after `initialize` does not rescale the initial groundwater storage. | [`cfe-issue-ticket.md`](../../cfe-issue-ticket.md) | The `bmi_setup` catalog marks `max_gw_storage` `differs`. `set(max_gw_storage=...)` edits the config like every parameter with a config key, so only a forced `route="model_params"` is affected (`validate()` warns). Input realizations that set it in `model_params` (NGIAB's calibrated ones) hit the bug in plain ngen; ngen_bmi removes that entry when it edits the config. | Rebuild `libcfebmi.so`. The wrapper test then fails with "catalog says differs, measured equivalent" (checked against the local fix). Mark the entry `equivalent` in `bmi_setup/catalogs/cfe.json` (pkdash/BMI) and drop its note. |
| LASAM | `SetValue` on a calibratable parameter is ignored unless the config has `calib_params=true`, and is then applied once. `log_mode` converts unset parameters from log10 twice. Derived soil values are not recomputed. GetVarGrid repeats layer 2 for layer 3. | [`lasam-issue-ticket.md`](../../lasam-issue-ticket.md) | Every LASAM catalog entry has a config key, so `set()` always edits the config. A forced `route="model_params"` reaches LASAM only with `calib_params=true` in the config. The per-layer soil parameters are not in the catalog. | Re-probe with `tools/probe_parameters.py --merge`, measure the entries with `check_equivalence.py`, and consider adding the per-layer parameters. |

`build-cfe-lib` and `build-topmodel-lib` start with `git submodule update`. While either submodule
is checked out on a fix branch with local changes, that step refuses to run, and git keeps the
changes. TOPMODEL also has an infiltration-excess bug (`xk0` has no effect, because `expinf()`
truncates its rate to `int`). It is outside BMI and has no ticket; the catalog keeps `xk0`
`unexercised`.

## Model plugins

A model that ngen's CMake does not build comes in as a **model plugin**: its repo ships an
`ngen-plugin.json`, and `ngen_bmi.plugins` builds it, prepares run folders for it, and lets
`Project` set its parameters by name. UEB ([UCHIC/ueb_bmi](https://github.com/UCHIC/ueb_bmi),
branch `ueb-bmi-data-prep`) is the first. How to write a plugin file, and what the model's library
needs, is in
[doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md](../../doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md); the
notebook [examples/plugin_ueb.ipynb](examples/plugin_ueb.ipynb) runs the whole flow.

```python
from ngen_bmi import Project, plugins

plugins.install("~/ueb_bmi")                   # once: builds UEB into ~/.local/ueb, installs pymt_ueb
run = plugins.prepare("ueb", gpkg="data/gage-10109001/config/gage-10109001_subset.gpkg",
                      forcing="data/gage-10109001/forcings/forcings.nc",
                      start="2010-12-01", end="2011-01-31T23", out="runs/ueb-prep",
                      ids=["cat-2861379", "cat-2861380"], extra=["--synthetic"])
p = Project.from_run(run)                      # or Project.from_run("runs/ueb-prep")
p.module("ueb").set(rho=300)
result = p.run("runs/ueb-rho300")
```

- **Plugins folder.** `install` copies the plugin file, its catalog and codec into
  `${NGEN_PLUGINS_DIR:-~/.local/share/ngen/plugins}/<name>/`, with `install.json` (source, prefix,
  library). `Project` reads only this folder, so a change in the model repo takes effect on the next
  install. `plugins.installed()`, `get`, `remove`, `check` and `schema` work on it.
- **Run files.** `prepare` runs the plugin's preparation command in `out`, which writes
  `ngen-run.json`: the realization, the hydrofabric, and `"all"` or the lists of catchments and
  nexuses. `Project.from_run(folder or RunSpec)` loads it; `RunSpec.from_files(realization=...,
  gpkg=..., ids=...)` does the same for files you already have.
- **Subsets.** A run with a catchment list passes those catchments and the nexuses they drain to
  to ngen, instead of `"all"`. `catchment_ids()` returns the subset, and `set(...,
  catchments=...)` refuses catchments outside it. A nexus list without a catchment list is refused.
- **Two modes.** With the plugin's Python wrapper importing, a module is `live`: parameters are
  read from the initialized model and checked by reading back, as for the built-in models. Without
  it, the module is `config` (config files only): `parameters()` reads the config files, `set()`
  edits them, and a parameter with no config key is refused. `p.module("ueb").mode` tells which.
- **Checks before a run.** `run()` (and `plugins.check(name, run)`) first checks that the
  realization has a module for the plugin with an existing `library_file`, that every run
  catchment's `init_config` exists, and that every catchment's parameter file opens and has every
  catalog key. All problems are reported together, before ngen starts.
- **Terminal.** `ngen-bmi plugin install|list|check|prepare|run|schema|remove`, and the Make
  targets `plugin-install`, `plugin-prepare`, `plugin-run`, `plugin-list`.
- **UEB's NetCDF outputs.** UEB writes its per-cell NetCDF files relative to ngen's working folder
  (the prepared folder), not to `run_dir`, so two runs from one prepared folder overwrite them. The
  CSVs are kept per run.
- **Tests.** `python -m pytest tools/ngen-bmi -m ueb` runs UEB end to end. It needs the `ueb`
  plugin installed, ueb_bmi at `UEB_BMI_SRC` (default `~/ueb_bmi`), `data/gage-10109001` and the
  baseline in `data/gage-10109001-ueb-baseline`; it skips otherwise, and `test-ngen-bmi` leaves
  it out. `NGEN_LEAN_BIN=<ngen built without BMI C, Fortran and Python>` adds a run with that ngen.

## Install, test and the worked example (devcontainer)

Use the Make targets. Each one installs into, or runs from, the workspace venv (`.venv-linux`), so
none of them needs the venv to be active. The setup steps are in
[Before you start](#before-you-start-devcontainer).

```sh
make -C commands test-ngen-bmi                    # all four test layers; missing prerequisites skip a layer
make -C commands ngen-bmi-example OUT=/tmp/ex     # examples/change_parameters.py
make -C commands ngen-bmi-routing-example OUT=/tmp/rx NPROCS=2   # examples/with_routing.py
```

- **Local `bmi_setup`.** `install-ngen-bmi BMI_SETUP=/path/to/BMI/bmi_setup` installs a local
  checkout in editable mode.
- **Default source.** Without `BMI_SETUP`, `bmi_setup` comes from pkdash/BMI at `BMI_SETUP_REF`
  (default `add-bmi-setup`, until `bmi_setup` is tagged).
- **`test-ngen-bmi`** runs four layers:
  1. the unit tests of both packages; the `bmi_setup` ones run only when it is installed from a
     checkout;
  2. `bmi_setup`'s wrapper integration (`-m wrappers`), for each wrapper that imports;
  3. this package's ngen integration (`-m "ngen and not routing and not ueb"`);
  4. routed runs (`-m routing`): 2-day gauge runs with t-route, serial and on 2 MPI ranks. They
     skip without a routing build and t-route, and the MPI one without an `MPI=ON` build.
- **Loader path.** `LD_LIBRARY_PATH` from the caller comes first. That lets a fixed library
  (TOPMODEL's `get_var_nbytes`) built outside `extern/` stand in for the one the wrapper links.

Without Make, activate the venv first:

```sh
source .venv-linux/bin/activate
python -m pip install -e tools/ngen-bmi            # needs bmi-setup, numpy<2, pandas
python -m pytest tools/ngen-bmi -m "not ngen"     # unit tests, no native code (reader tests need netCDF4)
python -m pytest tools/ngen-bmi -m "ngen and not routing"   # needs cmake_build/ngen (BMI C + Fortran) and the wrappers
python -m pytest tools/ngen-bmi -m routing        # also needs a routing build and t-route
python tools/ngen-bmi/examples/change_parameters.py
python tools/ngen-bmi/examples/with_routing.py    # needs a routing build and t-route
```

## The worked example

`examples/change_parameters.py` uses the gauge_01073000 example. It:
1. prints CFE's parameters, read live from the library, with the route each one would take;
2. runs a baseline;
3. changes parameters in five ways: CFE `satdk` everywhere, CFE `b` for one catchment, CFE
   `max_gw_storage` (config edit), Noah `SMCMAX` (per soil layer) and a PET config key;
4. runs again and compares total nexus flow and `cat-11223` `Q_OUT`.

The runs, logs, edited configs and `changes.json` stay in `--out`.

`examples/with_routing.py` runs the same example for 2 days with t-route (`--nprocs N` for MPI).
It runs a baseline, divides CFE `satdk` by 4, runs again and compares peak and mean routed flow
per segment, then shows the first hours at `wb-11223` and the Chanobs gages.

## Registry

`ngen_bmi.registry` loads `tools/bmi-wrappers/wrappers.json`. It needs only the standard
library, and `bmi_introspect.py` imports it too, so the registry is read in one place.
`realization_model_types` is compared exactly with a realization's `model_type_name`, ignoring
case.
