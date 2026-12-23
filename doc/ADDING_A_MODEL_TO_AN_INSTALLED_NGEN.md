# Adding a model to an installed ngen

ngen does not need to be rebuilt to run a new BMI model. It loads the model's shared library at run
time from the realization's `library_file`, so a model can be built separately and used with an
ngen that someone else installed, for example on a JupyterHub server where an administrator
installed ngen and you only have your home folder.

`ngen_bmi` ([tools/ngen-bmi](../tools/ngen-bmi/README.md)) turns such a model into a **model
plugin**. The model ships a small JSON file, `ngen-plugin.json`. From it, `ngen_bmi` builds the
model into your home folder, prepares a run folder, sets parameters by name and runs ngen. The UEB
snow model ([UCHIC/ueb_bmi](https://github.com/UCHIC/ueb_bmi), branch `ngen-plugin`) is the
worked example throughout.

For the realization settings of each BMI type, see [BMI_MODELS.md](BMI_MODELS.md).

## Before you start

You need three things, all in your own account (no root):

1. **An ngen binary.** `ngen_bmi` looks for it in this order: the `ngen=` argument (`--ngen PATH`
   on the command line), the `NGEN_BIN` environment variable, `cmake_build/ngen` in this checkout,
   then `ngen` on `PATH`. On a shared server an administrator's installed ngen on `PATH` is enough.
   `ngen --info` shows what it was built with; install compares that with the plugin's BMI `type`
   (§5).
2. **`ngen_bmi`**, which provides the `ngen-bmi` command and the `ngen_bmi.plugins` Python module.
   It needs Python with `numpy<2`, pandas and `bmi-setup`. From a checkout of this repository, in
   the Python environment you will use:

   ```sh
   python -m pip install "numpy<2.0" -e tools/ngen-bmi
   ```

   In the devcontainer, `make -C commands install-ngen-bmi` does this in `.venv-linux` and installs
   `bmi-setup` from pkdash/BMI. If `pip` cannot find `bmi-setup`, see the
   [ngen_bmi README](../tools/ngen-bmi/README.md).
3. **The tools the model's build needs**, such as a C/C++ compiler, CMake and, for some models,
   Fortran, NetCDF or a compiled Boost. These are listed in the model's own README. In the
   devcontainer the compiler, CMake and gfortran are in the image, and
   `make -C commands setup-boost` builds the Boost that some models link (§1, terminal section).

Install and prepare stream their output and name a log file on failure, so a missing tool shows up
as the build's own error message.

## 1. Using a plugin (notebook)

The full example is [tools/ngen-bmi/examples/plugin_ueb.ipynb](../tools/ngen-bmi/examples/plugin_ueb.ipynb).

```python
from ngen_bmi import Project, plugins

plugins.install("~/ueb_bmi")                       # once: builds UEB and registers the plugin
plugins.installed()                                # {"ueb": <Plugin ...>}

run = plugins.prepare("ueb", gpkg="data/basin.gpkg", forcing="data/forcings.nc",
                      start="2010-12-01", end="2011-01-31", out="~/runs/basin-ueb",
                      ids=None, extra=["--synthetic"])   # writes the run folder and ngen-run.json

p = Project.from_run(run)                          # or Project.from_run("~/runs/basin-ueb")
ueb = p.module("ueb")
ueb.parameters()                                   # names, values and units from the catalog
ueb.set(rho=300, catchments=["cat-2861379"])
result = p.run("~/runs/exp1")                      # checks the run first, then runs ngen
result.catchment("cat-2861379")                    # a pandas DataFrame
```

- `plugins.install(path, prefix=None, source=None, build=True, wrapper=True)` builds the model and
  copies its plugin file, catalog and codec into the plugins folder,
  `${NGEN_PLUGINS_DIR:-~/.local/share/ngen/plugins}/<name>/`. Change the model repo, then install
  again to pick the change up.
- `plugins.prepare(...)` runs the model's own preparation tool in `out` and returns the run it
  wrote (a `RunSpec`). `extra` is passed to that tool unchanged.
- `install` and `prepare` stream the build or preparation output into the cell, and also write it to
  `install.log` in the plugin folder or `prepare.log` in the run folder. A failure names the log.
- Files you already have work too, with no `ngen-run.json`:
  `Project.from_run(RunSpec.from_files(realization="realization.json", gpkg="basin.gpkg", ids=[...]))`.
- `plugins.check(name, run)` lists what is wrong with a plugin, or with a run folder for it,
  without running anything. `plugins.get(name)`, `plugins.remove(name)` and `plugins.schema()`
  complete the set.

### From a terminal

The same steps as commands (`ngen-bmi` is installed with `ngen_bmi`). In the devcontainer, the
`plugin-*` Make targets and the VS Code "Plugins" tasks call them:

| `ngen-bmi` command | `make -C commands` target |
| --- | --- |
| `ngen-bmi plugin install <repo or plugin file> [--prefix P] [--source DIR] [--no-build] [--no-wrapper]` | `plugin-install PLUGIN_SRC=... [PLUGIN_ARGS=...]` |
| `ngen-bmi plugin prepare <name> --gpkg G --forcing F --start S --end E --out DIR [--ids ...] [-- extra]` | `plugin-prepare PLUGIN= GPKG= FORCING= START= END= OUT= [IDS=] [PREP_ARGS=]` |
| `ngen-bmi plugin run [DIR] [--run-dir OUT] [--ngen PATH]`, or `--realization R --gpkg G [--ids ...] [--root DIR]` (`--root`: ngen's working folder, default the realization's folder) | `plugin-run RUN=... [RUN_DIR=...]` |
| `ngen-bmi plugin list` | `plugin-list` |
| `ngen-bmi plugin check <name or file> [run folder]`, `plugin schema`, `plugin remove <name>` | |

`plugin run` writes its outputs to `<run folder>/runs/<date-time>` unless `--run-dir` says
otherwise. `make plugin-install` gives the build the devcontainer's compiled Boost
(`setup-boost`) as `BOOST_ROOT`, since the image's default Boost has headers only;
`BOOST_ROOT=...` on the make command line chooses another. Make paths may be absolute, start with
`~`, or be relative to the repo root.

## 2. Writing a plugin file

**Who writes it.** Normally the model's developer, as `ngen-plugin.json` at the root of the model
repo; users then install from the repo. Anyone else can write one for a model whose developer does
not ship it: put the plugin file (and its catalog) in a folder of your own and install it with
`--source <model checkout>` (`source=` in Python). Nothing is added to the model repo. Relative
paths in a plugin file are taken from the folder holding the plugin file.

**Only `schema_version`, `name` and `bmi` are required.** A minimal plugin for a model you built
yourself:

```json
{
  "schema_version": 1,
  "name": "mymodel",
  "bmi": { "type": "bmi_c", "model_type_name": "MyModel", "library": "${prefix}/lib/libmymodel.so" }
}
```

installed with `ngen-bmi plugin install mymodel-plugin.json --no-build --prefix ~/.local/mymodel`.
Each optional section adds one thing:

| Section | What it adds | Without it |
| --- | --- | --- |
| `build` | `install` builds the model | build it yourself and install with `--no-build` (and `--prefix`) |
| `prepare` | `plugins.prepare` makes a run folder | make the run folder yourself (`RunSpec.from_files`, or write `ngen-run.json`) |
| `parameters` | parameters settable by name (`set`), listed by `parameters()`, and checked before each run | ngen still runs the model, but `ngen_bmi` cannot change or check its parameters |
| `codec` | a Python class that reads and writes a config format the built-in formats do not cover | |
| `wrapper` | live mode: the model's Python BMI wrapper (§4) | config-only mode |

UEB's file is
[`ngen-plugin.json`](https://github.com/UCHIC/ueb_bmi/blob/ngen-plugin/ngen-plugin.json) in
ueb_bmi; it uses every section but `codec`. `ngen-bmi plugin schema` prints the JSON Schema (a copy
is [`ngen-plugin.schema.json`](../tools/ngen-bmi/ngen_bmi/plugins/ngen-plugin.schema.json)).

**`name`** is a lowercase identifier that must differ from the other plugins and from `ngen_bmi`'s
built-in models (the keys of `tools/bmi-wrappers/wrappers.json`).

**`bmi`.** `type` is `bmi_c`, `bmi_c++`, `bmi_fortran` or `bmi_python`; install compares it with
`ngen --info` (§5). `model_type_name` and `aliases` are how realization modules are matched to the
plugin (case-insensitive). `library` is the built library.

**Placeholders.** `${prefix}`, `${source}` (the model checkout), `${library}` and `${python}` (the
prepare environment's interpreter) can be used in `build`, `prepare` and `wrapper.build_env`;
`prepare` also has `${out}`, `${gpkg}`, `${forcing}`, `${start}`, `${end}` and `${ids}`
(comma-separated). `~` is expanded.

### `build`: building the model

`build.command` is **one command**, given as a list of arguments, run from the model checkout and
not through a shell. `build.prefix` is where the model is installed (`--prefix` overrides it), and
`build.env` adds environment variables to the user's own. After the command, install checks that
`library` exists and, on Linux, runs `ldd` on it and reports any "not found" library.

A build script is not required. If the model's own build can install into a prefix, call it:

- a CMake project with an install step:

  ```json
  "build": {
    "command": ["sh", "-c", "cmake -B _build -DCMAKE_INSTALL_PREFIX=\"$PREFIX\" -DCMAKE_INSTALL_LIBDIR=lib && cmake --build _build && cmake --install _build"],
    "prefix": "~/.local/mymodel",
    "env": { "PREFIX": "${prefix}" }
  }
  ```

- a Makefile that honours `PREFIX`: `"command": ["make", "install"]` with
  `"env": { "PREFIX": "${prefix}" }`;
- no `build` section: build the model however you like and install with `--no-build`, adding
  `--prefix` if it is not the plugin's.

Write a script only when the build needs more than that. UEB does:
[`scripts/build_for_ngen.sh`](https://github.com/UCHIC/ueb_bmi/blob/ngen-plugin/scripts/build_for_ngen.sh)
also builds EWTS, fetches ngen's `bmi.hxx`, and sets the RPATH. Whatever the build is, it must:

1. **run without root and install under the prefix** (for example `~/.local/<model>`);
2. **compile against the same BMI header as ngen.** Nothing checks this before a run. UEB's script
   used to fetch bmi-cxx v2.0.2, but ngen's `extern/bmi-cxx` is commit `7c9a1d07` (v2.0.2 plus a
   virtual destructor). The two `Bmi` classes then have different vtables, so ngen's calls
   landed in the wrong UEB methods and ngen aborted inside `GetValue`. See §5;
3. **link so the library loads from where it is installed:** an RPATH to every non-system folder
   it needs, or system libraries only, never `LD_LIBRARY_PATH` (§5). The `ldd` check at install
   catches a miss.

### `prepare`: making a run folder

`prepare.command` runs **in the run folder** (`out`) and must write the model's inputs, a
realization and `ngen-run.json` (§3) there. An inner list in the command is an optional group,
dropped when any placeholder in it is empty: UEB's `["--ids", "${ids}"]` is left out when no ids
are given. With `prepare.python` and `prepare.requirements`, `prepare` first makes a separate Python
environment in the plugin folder (with `uv` when it is available) and fills `${python}` with it, so
the preparation tool's packages never mix with `ngen_bmi`'s.

### `parameters` and `codec`: setting parameters by name

- `catalog` names the parameter catalog, a JSON file in the format of
  [`bmi_setup`](https://github.com/pkdash/BMI/tree/main/bmi_setup)'s catalogs (any name and folder;
  UEB's is `ngen_plugin/parameters.json`). Each entry gives a parameter's name, units, its
  `config_key` in the model's config, and how it can be set.
- `config_format` is one of the built-in formats: `key_value` (CFE style `key=value`), `namelist`
  (Fortran namelists, Noah style) or `labeled_lines` (a label line, then a value line, as in UEB's
  `param.dat`; `header_lines` lines are skipped first).
- `config_file` says where the parameters are, relative to each catchment's `init_config`: the file
  itself (omitted), the file named on line N of it (`{"line": N}`, UEB: line 2 of `control.dat`
  names `param.dat`), or the file named by key K (`{"key": K}`).
- `codec`, instead of `config_format`: `"<file>.py:<Class>"` beside the plugin file, a class with
  the same methods as `bmi_setup`'s codecs (`read`, `keys`, `get`, `set`, `write_copy`).

Before every run, `ngen_bmi` opens each catchment's parameter file with this format and checks that
every catalog `config_key` is there. A catalog entry with `config_default` may be missing (the
model then uses its default). UEB's catalog has no defaults, because UEB reads `param.dat` by
position: a missing entry would shift every later value.

### `wrapper`: the Python BMI wrapper

`wrapper.import` is `"<module>:<Class>"`, and `wrapper.requirement` a pip requirement that installs
it into `ngen_bmi`'s environment, with `wrapper.build_env` set during the build. The wrappers come
from [pkdash/BMI](https://github.com/pkdash/BMI) (pymt packages such as `pymt_ueb`); when a model
has none, open an issue there. A wrapper that does not install or import is a warning only: the
plugin then runs in config-only mode (§4). Install rebuilds the wrapper every time, so it always
matches the library just built.

## 3. The run file `ngen-run.json`

What ngen needs to run a prepared folder; the paths are relative to the run folder, which is ngen's
working directory:

```json
{
  "schema_version": 1,
  "realization": "realization.json",
  "catchment_data": "config/basin.gpkg",
  "nexus_data": "config/basin.gpkg",
  "catchments": "all",
  "nexus": "all"
}
```

`catchments` and `nexus` are `"all"` or lists. With a list of catchments and no `nexus`, the
nexuses are those the catchments drain to, read from the hydrofabric; ngen needs them, or it stops
with "Can not release water from an empty nexus". A list of nexuses without catchments is refused.
A preparation tool writes `"all"` only when the realization covers every catchment of the
GeoPackage. Several runs can share one prepared folder: each run's CSVs and log go to its own
`run_dir`.

## 4. Live and config-only modes

| | Live (the wrapper imports) | Config only (no wrapper) |
| --- | --- | --- |
| `parameters()` | values read from the initialized model | values read from the config files |
| `set(...)` | config edit, or a value set in the running model where the catalog allows it | config edit only; a parameter with no `config_key` is refused, naming the missing wrapper |
| check before a run | the wrapper reads each change back | each written config is read again and must hold the new value |

`p.module("ueb").mode` says which one a module is in. Both run the same library in ngen; the live
check is stronger.

## 5. What the library must do to load in an installed ngen

### BMI types

| BMI type (`name` in the realization) | Available when | What the model needs from ngen |
| --- | --- | --- |
| `bmi_c++` | always: it is compiled into every ngen build | only the `bmi.hxx` header |
| `bmi_c` | ngen built with `NGEN_WITH_BMI_C` | only the `bmi.h` header |
| `bmi_fortran` | ngen built with `NGEN_WITH_BMI_FORTRAN` | ngen's `iso_c_fortran_bmi` build, and the same Fortran compiler |
| `bmi_python` | ngen built with `NGEN_WITH_PYTHON` | the package installed in the Python environment ngen embeds |

`ngen --info` prints how a binary was built (`NGEN_WITH_BMI_C`, `NGEN_WITH_BMI_FORTRAN`,
`NGEN_WITH_PYTHON`, `NGEN_WITH_MPI` ...). `bmi_c++` is not listed because it is always there; UEB is
`bmi_c++`, so it runs with any ngen. The type is a build-time choice: if the ngen you have lacks it,
only whoever built ngen can add it.

### Entry points

ngen opens the library with `dlopen(..., RTLD_NOW | RTLD_LOCAL)` and looks up:

- `bmi_c++`: `bmi_model_create` and `bmi_model_destroy` (or the names in the realization's
  `create_function`/`destroy_function`), declared `extern "C"`;
- `bmi_c` and `bmi_fortran`: `register_bmi` (or the realization's `registration_function`).

If the library is compiled with hidden symbol visibility (`-fvisibility=hidden`, or CMake's
`CXX_VISIBILITY_PRESET hidden`), these functions must still be exported. Check with
`nm -D --defined-only <lib> | grep bmi_model_create`.

### Headers

Build against the BMI headers of the ngen you run: for `bmi_c++`, `bmi.hxx` from
[csdms/bmi-cxx](https://github.com/csdms/bmi-cxx) at the commit of ngen's `extern/bmi-cxx`
submodule (`git submodule status extern/bmi-cxx`; today `7c9a1d07`, which is v2.0.2 plus a virtual
destructor, so the v2.0.2 tag does **not** match); for `bmi_c`, the `bmi.h` in ngen's `include/`.

### Load without `LD_LIBRARY_PATH`

ngen is often started by tools or by a server whose environment you do not control. Give the
library an install RPATH that lists every non-system folder it needs. With CMake:

```bash
cmake ... -DCMAKE_INSTALL_RPATH="<dep1>/lib;<dep2>/lib" -DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON
```

Apply this to every library you build that others depend on (UEB's script does it for UEB and for
the EWTS libraries UEB links), and use `-DCMAKE_INSTALL_LIBDIR=lib` so the folder is `lib` on every
Linux. Then check (install does the same):

```bash
env -u LD_LIBRARY_PATH ldd <prefix>/lib/<lib>.so | grep "not found"     # expect no output
```

Otherwise ngen fails at load, for example with `libboost_serialization.so.1.79.0: cannot open shared
object file`.

### Match ngen where it matters

- **C++ runtime.** Use the same compiler family as ngen (GCC with GCC), so the library and ngen
  share one `libstdc++`. A newer `libstdc++` than ngen's is the usual failure here.
- **MPI.** If ngen was built with MPI (`ngen --info`), a model that links MPI must use the same MPI
  implementation (Open MPI or MPICH). Two different ones in one process can crash. With a non-MPI
  ngen this does not matter. UEB links MPI through EWTS, and its script prints which MPI it used.
- **Other libraries.** Dependencies only the model uses (UEB: Boost serialization, NetCDF, EWTS)
  do not have to match ngen's. The library finds its own through its RPATH. ngen uses Boost only
  as headers, so UEB's compiled Boost is not shared with anything in ngen.

## 6. The realization a preparation tool writes

- `library_file` is the installed library, by absolute path or relative to the run folder.
- Prefer one **global** entry over one entry per catchment. ngen replaces `{{id}}` in
  `init_config` with each catchment's id only for modules nested in a `bmi_multi`. For a global
  single-module formulation, `Formulation_Manager::construct_missing_formulation` substitutes into a
  copy of the global config that it then does not use, so the `{{id}}` stays. So wrap the model in a
  `bmi_multi` with one module. The outer formulation needs `model_type_name` and
  `main_output_variable`; repeat `output_variables` there to get the same CSV columns. UEB's
  `generate_realization.py --global` writes this form.
- Map every BMI input in `variables_names_map`: ngen asks for a provider for each input variable.
- When a realization's absolute `library_file` does not exist (it was written on another machine or
  in a container), `ngen_bmi` looks for a library of the same name in the folders of
  `NGEN_BMI_LIBRARY_PATH` (colon-separated), this checkout's `extern/*/cmake_build`, and
  `~/.local/*/lib`.

## 7. Troubleshooting

This section covers the plugin steps: install, prepare, the checks before a run, and the two modes.
It does not cover failures inside ngen or the model once the run has started. For those, read the
run's log and see [BMI_MODELS.md](BMI_MODELS.md).

Start with `ngen-bmi plugin check <name> [run folder]` (`plugins.check(name, run)` in Python). It
reports every problem it finds with the plugin, or with the run folder for that plugin, without
running anything. `run()` does the same checks first, so its error is the same list.

### Install

| Message or symptom | Cause and fix |
| --- | --- |
| `command failed (exit N): ...` | The model's own build failed. Read the output above it, or `install.log` in the plugin folder (`${NGEN_PLUGINS_DIR:-~/.local/share/ngen/plugins}/<name>/`). A missing compiler, CMake, Fortran, NetCDF or Boost shows up here. For Boost, see the Boost note in §1 (terminal section). |
| `could not run <program>` | The first word of `build.command` is not installed or not on `PATH`. Build commands run without a shell, so use `["sh", "-c", "..."]` for pipes, `&&` or `$VAR`. |
| `library not found after install: ...` | The build finished but did not put the library where `bmi.library` says. Compare it with the folder the build installs to, and use `--prefix` if you built elsewhere. |
| `<lib> needs libraries the loader cannot find` | The `ldd` check. The library lacks an RPATH to a folder it needs. Fix the build to set one (§2 `build`, §5), rather than setting `LD_LIBRARY_PATH`. |
| `bmi.library ... uses ${prefix}, but the plugin has no build section` | Without a `build` section there is no default prefix. Pass `--prefix` (`prefix=`), or use an absolute path in `bmi.library`. |
| `plugin name '<name>' is a built-in ngen_bmi model` | `name` clashes with a model `ngen_bmi` already knows (the keys of `tools/bmi-wrappers/wrappers.json`). Rename the plugin. |
| `source folder not found` | `--source` / `source=` does not name an existing folder. |
| `names <file>, which is not in <folder>` | A path in the plugin file (catalog or codec) points outside the folder holding the plugin file. Move the file beside the plugin file. |
| `no usable ngen binary, so the BMI type ... was not checked` | A warning: install could not run `ngen --info`. See "Before you start". The plugin is installed, but a library of the wrong BMI type will only fail at run time. |

### Python wrapper (live versus config-only)

| Message or symptom | Cause and fix |
| --- | --- |
| `its Python wrapper did not install, so Project uses it config-only` | A warning. The wrapper's pip build failed, usually for the same reason as the library (missing compiler or headers). Read `wrapper-install.log` (or `wrapper-deps.log`) in the plugin folder. Parameters can still be set through the config files (§4). To skip the attempt, install with `--no-wrapper`. |
| `its Python wrapper ... does not import` | The wrapper installed but cannot be imported, often because it cannot find the model library at import time. Make sure the library is installed where the wrapper was built against (re-install rebuilds it), and that you start Python from the same environment that `ngen_bmi` is installed in. |
| `p.module(...).mode` is `config`, but you expected `live` | Same causes as above. Fix them, then re-run `plugins.install`. |
| `set(...)` refuses a parameter and names the missing wrapper | The parameter has no `config_key` in the catalog, so it can only be changed in a live model. Install the wrapper, or add a `config_key` to the catalog. |

### Prepare

| Message or symptom | Cause and fix |
| --- | --- |
| `plugin '<name>' has no prepare command` | The plugin has no `prepare` section. Make the run folder yourself: `RunSpec.from_files(...)`, or write `ngen-run.json` (§3). |
| `no value for ...` | A placeholder in `prepare.command` has no value, for example `${forcing}` when you did not pass `forcing`. Pass it, or put the command in an inner list so it is dropped when empty (§2 `prepare`). |
| `prepare needs Python >= X ... and uv is not installed` | Without `uv`, the preparation environment is made with the system Python, which is older than `prepare.python`. Install `uv` (it can provide that Python), or a newer Python. If making the environment or installing its requirements fails, read `venv-create.log` or `venv-install.log` in the plugin folder. |
| `prepare command finished but wrote no ngen-run.json` | The tool ran but did not write the run file (§3). Check its output in `prepare.log` in the run folder. |
| `ngen-run.json was not written by this prepare` | The run file in `out` is left over from an earlier prepare. Use a new `out` folder or delete the old file. |

### Checks before a run

| Message or symptom | Cause and fix |
| --- | --- |
| `realization ... has no module for this plugin` | No module in the realization matches the plugin's `model_type_name` or `aliases` (case-insensitive). Check the spelling in the realization. |
| `library_file '...' in the realization: ... not found` | The realization points at a library that does not exist. Re-run prepare, or edit `library_file`. Under `ngen_bmi`, a missing `library_file` is looked up by name in `NGEN_BMI_LIBRARY_PATH`, then `extern/*/cmake_build`, then `~/.local/*/lib`. |
| `init_config not found for N module(s)` | Paths in the realization are relative to the run folder, which is ngen's working directory. Check that the files were written there. |
| `N parameter file problem(s)` / `parameter file(s) cannot be used` | A catchment's parameter file is missing or does not have every catalog `config_key`. For a model that reads its file by position, a missing key would shift every later value, so this is refused on purpose. Fix the file, or give the catalog entry a `config_default` if the model really does have a default. |
| `a nexus list needs a catchments list` | `ngen-run.json` or `RunSpec` names nexuses but no catchments (§3). Give the catchments. |
| `a hydrofabric is needed: gpkg= ...` | `RunSpec.from_files` got neither `gpkg` nor `catchment_data` and `nexus_data`. |
| `empty catchment list` | Pass `None` or `"all"` for every catchment, not `[]`. |

### Plugin folder

| Message or symptom | Cause and fix |
| --- | --- |
| `no installed plugin '<name>' ... (installed: ...)` | Wrong name, or `NGEN_PLUGINS_DIR` differs from the one used at install. `plugins.installed()` / `ngen-bmi plugin list` shows what is there. |
| `no usable install.json ...; re-install the plugin` | The plugin folder is damaged or was copied from elsewhere. Install again. |
| `skipping plugin folder <name>: ...` | A warning while listing. That folder is not a valid plugin, and the rest are still loaded. Remove it with `ngen-bmi plugin remove <name>` or delete the folder. |
| Model repo changed but nothing changed | `Project` reads the installed copy only (§1). Install again. |
| `is missing; re-install the plugin` | A catalog or codec file the plugin names is gone from the plugin folder. Install again. |

## Worked example: UEB

UEB needs NetCDF and a Boost with the compiled `serialization` library; give its folder as
`BOOST_ROOT`. (Without one, run `~/ueb_bmi/scripts/build_for_ngen.sh --with-boost` yourself, which
also builds Boost, and then install with `--no-build`.) Install from a clone:

```bash
git clone -b ngen-plugin https://github.com/UCHIC/ueb_bmi.git ~/ueb_bmi
BOOST_ROOT=/path/to/boost ngen-bmi plugin install ~/ueb_bmi
# builds EWTS and UEB into ~/.local/ueb, checks ldd, installs pymt_ueb
ngen-bmi plugin prepare ueb --gpkg basin.gpkg --forcing forcings.nc \
    --start 2010-12-01 --end 2011-01-31 --out ~/runs/basin-ueb -- --synthetic
ngen-bmi plugin run ~/runs/basin-ueb
```

In the devcontainer: `make -C commands setup-boost` once, then
`make -C commands plugin-install PLUGIN_SRC=/path/to/ueb_bmi`. The preparation options are those of
`ueb_ngen_prep.py` (see ueb_bmi's `ngen_data_prep/README.md`).

**Known limit.** UEB writes its per-cell NetCDF outputs relative to ngen's working folder (the run
folder), not to `run_dir`, so two runs from one prepared folder overwrite those NetCDF files. The
CSVs are kept per run.
