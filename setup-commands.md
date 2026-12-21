# ngen Setup Commands (Quick Reference)

The ordered VS Code tasks and terminal commands for each supported build configuration. For the
*why* behind any of it — what the image provides, why Python is OFF for Noah, troubleshooting —
see [ngen-vscode-dev-setup.md](ngen-vscode-dev-setup.md).

Everything below runs **inside the devcontainer**, from the repo root. Task names are run via
Command Palette → **Tasks: Run Task**, and match [.vscode/tasks.json](.vscode/tasks.json) exactly.

Every task has an equivalent `make` target in [commands/Makefile](commands/Makefile), which is where
the CMake flag sets actually live — the VS Code tasks are thin wrappers around it, so the two cannot
drift. If you prefer the terminal, or are not using VS Code at all, use the make target instead of
the task; the two do exactly the same thing.

```bash
make -C commands          # list every target
make -C commands <target>
```

The Makefile resolves the repo root from its own location, so `make -C commands` works no matter
which directory you are in.

## First time in the container

1. Open this folder in VS Code → Command Palette → **"Dev Containers: Reopen in Container"**.
   `postCreateCommand` initializes `test/googletest` and sets `git safe.directory` for you.
2. Pick one configuration below and run its steps in order.

> **Switching configurations:** all configure tasks share one `cmake_build` directory. Run
> **Clean ngen** before switching, or a stale `CMakeCache.txt` will be reused — see
> [Troubleshooting #3b](ngen-vscode-dev-setup.md#3b-cmake-configure-fails-found-unsuitable-version-000-with-versionhpp-cannot-be-read).

## Configuration summary

| Configuration | Setup tasks (once) | Configure task | make target | Build targets |
| --- | --- | --- | --- | --- |
| Default (CI-matched, lean) | — | **CMake: Configure** | `configure` | `ngen testbmicppmodel` |
| BMI-C + Python | **Setup: Python venv (numpy<2)** | **CMake: Configure (Full: BMI-C + Python)** | `configure-python` | `ngen` |
| BMI-C + Fortran/Noah | — | **CMake: Configure (BMI-C + Fortran/Noah)** | `configure-fortran` | `ngen` |
| BMI-C + Fortran/Noah + routing | **Setup: Python venv (numpy<2)**, then **Setup: Install t-route (routing)** | **CMake: Configure (BMI-C + Fortran/Noah + Python/routing)** | `configure-routing` | `ngen` |
| Everything | **Setup: Python venv (numpy<2)** | **CMake: Configure (Everything)** | `configure-all` | `ngen surfacebmi` |
| UEB add-on (works with every configuration) | **Setup: Build Boost with serialization (UEB add-on)** | — (not part of ngen's build) | `install-ueb` | — |

The setup tasks map to `setup-venv`, `install-troute` and `setup-boost`; the build tasks to `build`,
`build-tests` and `build-test TARGET=<name>`; and Clean/Rebuild to `clean` and `rebuild`.

---

### Default (CI-matched, lean)

1. Task: **CMake: Configure**
2. Task: **Build ngen (CMake)** (or `Cmd/Ctrl+Shift+B`)

All of it from a terminal instead: `make -C commands configure && make -C commands build`

Verify:

```bash
./cmake_build/ngen \
    ./data/catchment_data.geojson "cat-27,cat-52" \
    ./data/nexus_data.geojson "nex-26,nex-34" \
    ./data/example_realization_config.json
```

### BMI-C + Python

1. Task: **Setup: Python venv (numpy<2)** — once only; creates `.venv-linux` and initializes `extern/pybind11`
2. Task: **CMake: Configure (Full: BMI-C + Python)**
3. Task: **Build ngen (CMake)**

From a terminal instead:

```bash
make -C commands setup-venv        # once only
make -C commands configure-python
make -C commands build TARGETS=ngen
```

Verify: the Default example-data run above, but `source .venv-linux/bin/activate` first.

### BMI-C + Fortran/Noah

No setup task — `gfortran` is already in the image.

1. Task: **CMake: Configure (BMI-C + Fortran/Noah)**
2. Task: **Build ngen (CMake)**

From a terminal instead:

```bash
make -C commands configure-fortran
make -C commands build TARGETS=ngen
```

Verify:

```bash
./cmake_build/ngen data/catchment_data.geojson "cat-27" data/nexus_data.geojson "nex-26" \
    data/example_bmi_multi_realization_config_w_noah_pet_cfe.json
```

Should end with `Finished 720 timesteps.` and write `output_dir/cat-27.csv` and
`output_dir/nex-26_output.csv`. Unit-conversion `WARN` lines are expected.

### BMI-C + Fortran/Noah + routing (t-route)

The Fortran/Noah build plus embedded Python, which turns on t-route routing (`NGEN_WITH_ROUTING`).
It is a superset of the Fortran/Noah configuration, so everything above still runs, with or
without a realization's `routing` block.

1. Task: **Setup: Python venv (numpy<2)**: once only.
2. Task: **Setup: Install t-route (routing)**: once only.
   - It builds `extern/t-route` (pkdash/t-route, which is CIROH-UA `ngiab` plus fixes) into
     `.venv-linux`. It takes a few minutes.
   - It builds `netCDF4` from source against the system libnetcdf. With the PyPI wheel, ngen
     segfaults as soon as t-route imports it. Rerunning it fixes a venv that already has
     t-route but got the wheel later (it rebuilds only netCDF4).
3. Task: **CMake: Configure (BMI-C + Fortran/Noah + Python/routing)**
4. Task: **Build ngen (CMake)**

From a terminal instead:

```bash
make -C commands setup-venv        # once only
make -C commands install-troute    # once only; FORCE=1 rebuilds
make -C commands configure-routing # add MPI=ON for the MPI-enabled ngen
make -C commands build TARGETS=ngen
```

Verify: `./cmake_build/ngen --info | grep ROUTING` shows `NGEN_WITH_ROUTING: ON`.

**Running it.** Run the routed binary with `.venv-linux` active. ngen finds t-route only
through `VIRTUAL_ENV`, with the venv's `bin/` first on `PATH`. Without them, it aborts at
startup with `No module named 'numpy'`. `ngen_bmi` sets both when it is started from a venv.

### Everything

1. Task: **Setup: Python venv (numpy<2)** — once only
2. Task: **CMake: Configure (Everything)** — checks the venv up front
3. Task: **Build ngen (CMake)**, or from a terminal to get the Noah library in the same go:

   ```bash
   make -C commands build TARGETS="ngen surfacebmi"
   ```

The whole sequence from a terminal:

```bash
make -C commands setup-venv
make -C commands configure-all
make -C commands build TARGETS="ngen surfacebmi"
```

Verify:

```bash
./cmake_build/ngen --info
```

NOTE: Activate enviornment `source .venv-linux/bin/activate` first.

Should report `BMI_FORTRAN: ON`, `BMI_C: ON`, `PYTHON: ON`, `ROUTING: ON`, and extern models
`SLOTH`, `TOPMODEL`, `CFE`, `PET`, `NOAH_OWP_MODULAR` all ON.

### UEB add-on

UEB (the Utah Energy Balance snow model, `bmi_c++`) is not built by ngen's CMake. It is an
add-on: ngen loads its library at run time from the realization's `library_file`. `bmi_c++`
support is always compiled into ngen, so it works with every configuration above. `install-ueb`
builds it the way a user does next to an installed ngen, for example on a JupyterHub: it runs
`extern/ueb-bmi/scripts/build_for_ngen.sh`, which builds EWTS and UEB into `~/.local/ueb` with an
RPATH, so ngen needs no `LD_LIBRARY_PATH`.

1. Task: **Setup: Build Boost with serialization (UEB add-on)** — once only; produces `/opt/boost-built`
2. Task: **Setup: Build UEB add-on**

From a terminal instead:

```bash
make -C commands setup-boost       # once only
make -C commands install-ueb     # -> ~/.local/ueb/lib/libbmiuebcxx.so
```

`UEB_PREFIX=<dir>` installs elsewhere, and `UEB_DIR=<ueb_bmi clone>` (absolute, or relative to the repo root)
builds from another clone.
In a clone made before `extern/ueb-bmi` moved to UCHIC/ueb_bmi, run
`git submodule sync -- extern/ueb-bmi && git submodule update --init -- extern/ueb-bmi` once:
the pinned commit exists only in the new repository.
Verify: the script ends with an `ldd` check that every library is found. For adding UEB, or any
other model, to an ngen you did not build, see
[doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md](doc/ADDING_A_MODEL_TO_AN_INSTALLED_NGEN.md).

---

## BMI wrapper tooling (optional)

Asks a model what it actually consumes and produces, by querying the compiled
model through a Python BMI wrapper. Introspection only — it does not change how
ngen runs.

Each wrapper is a compiled extension linked to its model's native BMI library.
Build the native library for each model you want to inspect, then install the
available wrappers. The Python venv is shared with the Python-enabled ngen
configuration; create it once if you have not already.

```bash
make -C commands setup-venv           # if you have not already
make -C commands build-cfe-lib        # example; choose targets from the list below
make -C commands install-bmi-wrappers # installs wrappers whose libraries exist
```

The native-library targets are `build-cfe-lib`, `build-noah-lib`,
`build-lasam-lib`, `build-pet-lib`, `build-sac-sma-lib`, `build-sft-lib`,
`build-smp-lib`, `build-snow17-lib`, `build-topmodel-lib`, and `build-ueb-lib`
(an alias for the UEB add-on's `install-ueb`).
`build-bmi-wrapper-libs` builds all ten; normally, build only the models you
need. UEB additionally requires `setup-boost`; it installs to `~/.local/ueb` (see
[UEB add-on](#ueb-add-on)). Noah's target
reconfigures the shared `cmake_build` for the Fortran build, so it can change
the active ngen configuration; run **Clean ngen** first if you need a clean
reconfigure. The individual build target picker and wrapper model picker are
also available as VS Code tasks.

The install target handles each package independently: a missing library
skips only that wrapper, while an actual package-install failure makes the
target fail. It also sets the native library loader paths used by the wrappers.

Rerunning the install silently keeps wrappers that are already installed (it
still prints `Installed <name>`), even if `requirements.txt` changed or a
native library was rebuilt or moved. Force a
rebuild with `FORCE=1` (VS Code task: **Setup: Reinstall BMI Python wrappers
(force)**):

```bash
make -C commands install-bmi-wrappers FORCE=1
```

Then:

```bash
make -C commands bmi-io MODEL=cfe
make -C commands bmi-io MODEL=noah CONFIG=data/gauge_01073000/NOAH/cat-11223.input
make -C commands bmi-io MODEL=topmodel
make -C commands bmi-io REALIZATION=data/example_bmi_multi_realization_config_w_noah_pet_cfe.json
```

Supported model keys: `cfe`, `noah`, `lasam`, `pet`, `sac_sma`, `sft`, `smp`,
`snow17`, `topmodel`, and `ueb`. A few models do not have a verified sample
initialization config, so pass `CONFIG=...` for those. Use `WORKDIR=...` when
the config's relative paths should resolve from a different directory; the
registry already supplies the working directory for its LASAM, SFT, TOPMODEL,
and UEB samples. SAC-SMA and SNOW-17 need a scratch copy of their `ex1`
example with `n_hrus` set to 1 (see the README). `REALIZATION=...` cross-checks the model's real variables against a
realization config and exits non-zero on a genuine error. For detailed library
paths, per-model requirements, or direct CLI use, see
[tools/bmi-wrappers/README.md](tools/bmi-wrappers/README.md).

## ngen_bmi: set up, parameterize and run ngen from Python (optional)

`tools/ngen-bmi` changes CFE, Noah-OWP, PET and TOPMODEL parameters from Python and runs
`ngen` on the result. It uses the wrappers above through `bmi_setup` (pkdash/BMI).
Prerequisites:
- an ngen build with BMI-C and Fortran (**BMI-C + Fortran/Noah** above);
- the native libraries of these models;
- the wrappers installed from a pkdash/BMI ref that has the get/set_value fixes from after
  `v0.3.0`.

```bash
make -C commands install-bmi-wrappers BMI_REF=add-bmi-setup FORCE=1
make -C commands install-ngen-bmi          # bmi_setup from pkdash/BMI, ngen_bmi editable
make -C commands test-ngen-bmi             # unit, wrapper-integration, ngen-integration and routed-run tests
make -C commands ngen-bmi-example OUT=/tmp/ngen_bmi_example
make -C commands ngen-bmi-routing-example OUT=/tmp/ngen_bmi_routing   # needs install-troute configure-routing build
```

- **Input data.** To make a hydrofabric subset, forcings and a realization for a gage, run
  `make -C commands prepare-data GAGE=<id> START=YYYY-MM-DD END=YYYY-MM-DD`. The output goes to
  `data/gage-<id>/`.
  - It runs `ngiab-data-preprocess` through `uvx`, or through `.venv-prep` from
    `setup-prep-venv`. It never uses `.venv-linux`, because the tool's exact version pins would
    conflict with the wrappers.
  - `PREP_ARGS="..."` passes the tool's CLI arguments directly.
  - On Apple silicon, run it on the macOS host with `uv`, not in the container. The tool's
    `exactextract` dependency has no Linux arm64 wheel; the output still lands in `data/`.

- **Local `bmi_setup`.** `install-ngen-bmi BMI_SETUP=/path/to/BMI/bmi_setup` installs a local
  checkout in editable mode. Its own unit and wrapper tests then join `test-ngen-bmi`.
- **Skipped layers.** `test-ngen-bmi` skips a test layer when its prerequisites are missing.
- **TOPMODEL.** The TOPMODEL wrapper test needs a `libtopmodelbmi.so` built with the
  `get_var_nbytes` fix. A library built elsewhere can stand in: put its directory first, as in
  `LD_LIBRARY_PATH=<dir> make -C commands test-ngen-bmi`.

See [tools/ngen-bmi/README.md](tools/ngen-bmi/README.md).

---

## Notes

- `Cmd/Ctrl+Shift+B` runs **Build ngen (CMake)** → `make -C commands build`; it only auto-configures
  with the default flags when `cmake_build/CMakeCache.txt` is absent, so it preserves an opt-in
  configure. It prints the active optional components first — `make -C commands show-config` on its
  own does the same.
- Tests: task **Build test_unit (CMake)** / `make -C commands build-tests`, then
  `./cmake_build/test/test_unit`. For one suite: `make -C commands build-test TARGET=test_partition`.
- `commands/Makefile` holds the CMake flags; the VS Code tasks only call it. Change flags there.
- `c++: fatal error: Killed signal terminated program cc1plus` means the container ran out of
  memory, because `JOBS` defaults to one compile per CPU. Rerun with fewer jobs, e.g.
  `make -C commands build JOBS=4`, which picks up where it stopped. See
  [Troubleshooting #10](ngen-vscode-dev-setup.md#10-build-fails-with-c-fatal-error-killed-signal-terminated-program-cc1plus).
- With the Fortran configure, build the `ngen` target only — `test_bmi_fortran` does not compile
  (pre-existing; see [the caveat](ngen-vscode-dev-setup.md#bmi-fortran--noah-owp-modular)).
- Running a Python-enabled `ngen` needs `source .venv-linux/bin/activate` first; CMake binds to the
  interpreter present at configure time.
- Other example configs are documented in [data/README.md](data/README.md); debug configurations in
  [.vscode/launch.json](.vscode/launch.json).
- The BMI wrapper tooling installs into the same `.venv-linux`, but is never imported by
  the `ngen` binary — it is a developer aid, not part of any build.
- MPI: add `MPI=ON` to any configure target after a `clean` (e.g. `make -C commands clean &&
  make -C commands configure-fortran MPI=ON && make -C commands build`). `ngen_bmi` runs it with
  `Project.run(..., nprocs=N)`. See `ngen-vscode-dev-setup.md`.
- The optional `NGEN_WITH_EXTERN_SMP` and
  `NGEN_WITH_EXTERN_SFT` runtime integrations are separate from building their
  native libraries for Python introspection.
