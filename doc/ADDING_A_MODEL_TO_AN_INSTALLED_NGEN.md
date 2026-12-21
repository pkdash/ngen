# Adding a model to an installed ngen

ngen does not need to be rebuilt to run a new BMI model. It loads the model's shared library at run
time from the realization's `library_file`, so a model can be built separately and used with an
ngen that someone else installed, for example on a JupyterHub server where an administrator
installed ngen and you only have your home folder. This guide lists what such an add-on needs.
The UEB snow model is the worked example: its build script is
[`scripts/build_for_ngen.sh`](https://github.com/UCHIC/ueb_bmi/blob/ueb-bmi-data-prep/scripts/build_for_ngen.sh)
in [UCHIC/ueb_bmi](https://github.com/UCHIC/ueb_bmi) (`extern/ueb-bmi` in this checkout).

For the realization settings of each BMI type, see [BMI_MODELS.md](BMI_MODELS.md); this guide is
about getting a library that an installed ngen can load and run.

## 1. Check what the installed ngen supports

| BMI type (`name` in the realization) | Available when | What the model needs from ngen |
| --- | --- | --- |
| `bmi_c++` | always: it is compiled into every ngen build | only the `bmi.hxx` header |
| `bmi_c` | ngen built with `NGEN_WITH_BMI_C` | only the `bmi.h` header |
| `bmi_fortran` | ngen built with `NGEN_WITH_BMI_FORTRAN` | ngen's `iso_c_fortran_bmi` build, and the same Fortran compiler |
| `bmi_python` | ngen built with `NGEN_WITH_PYTHON` | the package installed in the Python environment ngen embeds |

`ngen --info` prints how a binary was built (`NGEN_WITH_BMI_C`, `NGEN_WITH_BMI_FORTRAN`,
`NGEN_WITH_PYTHON`, `NGEN_WITH_MPI` ...). `bmi_c++` is not listed because it is always there.
The type is a build-time choice: if the ngen you have lacks it, only whoever built ngen can add it. That makes `bmi_c++` and `bmi_c` the easiest
add-ons: they need nothing from the ngen build itself.

UEB is `bmi_c++`, so it runs with any ngen.

## 2. Build a library ngen can load

**Entry points.** ngen opens the library with `dlopen(..., RTLD_NOW | RTLD_LOCAL)` and looks up:

- `bmi_c++`: `bmi_model_create` and `bmi_model_destroy` (or the names in the realization's
  `create_function`/`destroy_function`), declared `extern "C"`;
- `bmi_c` and `bmi_fortran`: `register_bmi` (or the realization's `registration_function`).

BMI_MODELS.md explains why. If the library is compiled with hidden symbol visibility
(`-fvisibility=hidden`, or CMake's `CXX_VISIBILITY_PRESET hidden`), these functions must still be
exported. Check with `nm -D --defined-only <lib> | grep bmi_model_create`.

**Headers.** Build against the BMI headers of the ngen version you run: `bmi.hxx` from
[csdms/bmi-cxx](https://github.com/csdms/bmi-cxx) at the tag of ngen's `extern/bmi-cxx` submodule,
or the `bmi.h` in ngen's `include/`. UEB's script downloads `bmi.hxx` at a fixed tag when it is not
given one.

**Load without `LD_LIBRARY_PATH`.** ngen is often started by tools or by a server whose
environment you do not control, so do not rely on `LD_LIBRARY_PATH`. Give the library an install
RPATH that lists every non-system folder it needs. With CMake:

```bash
cmake ... -DCMAKE_INSTALL_RPATH="<dep1>/lib;<dep2>/lib" -DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON
```

Apply this to every library you build that others depend on. UEB's script does it for UEB, and
for the EWTS libraries UEB links. Then check:

```bash
env -u LD_LIBRARY_PATH ldd <prefix>/lib/<lib>.so | grep "not found"     # expect no output
```

Otherwise ngen fails at load, for example with `libboost_serialization.so.1.79.0: cannot open shared
object file`.

**Install into your own prefix,** for example `~/.local/<model>`, with `-DCMAKE_INSTALL_PREFIX` and
`-DCMAKE_INSTALL_LIBDIR=lib` (so it is `lib` on every Linux, not `lib64` on some). No root is
needed. UEB: `~/.local/ueb/lib/libbmiuebcxx.so`.

## 3. Match ngen where it matters

- **C++ runtime.** Use the same compiler family as ngen (GCC with GCC), so the library and ngen
  share one `libstdc++`. A newer `libstdc++` than ngen's is the usual failure here.
- **MPI.** If ngen was built with MPI (`ngen --info`), a model that links MPI must use the same MPI
  implementation (Open MPI or MPICH). Two different ones in one process can crash. With a non-MPI
  ngen this does not matter. UEB links MPI through EWTS, and its script prints which MPI it used.
- **Other libraries.** Dependencies only the model uses (UEB: Boost serialization, NetCDF, EWTS)
  do not have to match ngen's. The library finds its own through its RPATH. ngen uses Boost only
  as headers, so UEB's compiled Boost is not shared with anything in ngen.

## 4. Inputs and realization

The model's own input files are model-specific. Ship a preparation tool with the model, as UEB
does with `ngen_data_prep/ueb_ngen_prep.py`. For the realization:

- `library_file` is the installed library, by absolute path or relative to the folder ngen runs in.
- Prefer one **global** entry over one entry per catchment. ngen currently replaces `{{id}}` in
  `init_config` with each catchment's id only for modules nested in a `bmi_multi`. For a global
  single-module formulation, `Formulation_Manager::construct_missing_formulation` substitutes
  into a copy of the global config that it then does not use, so the `{{id}}` stays. So wrap the model in a `bmi_multi` with one module. The outer
  formulation needs `model_type_name` and `main_output_variable`; repeat `output_variables` there
  to get the same CSV columns. UEB's `generate_realization.py --global` writes this form.
- Map every BMI input in `variables_names_map`: ngen asks for a provider for each input variable.
- To run a subset of catchments, also pass the nexuses they drain to. Otherwise ngen stops with
  "Can not release water from an empty nexus".

## 5. Using the model from `ngen_bmi`

`ngen_bmi` ([tools/ngen-bmi](../tools/ngen-bmi/README.md)) loads and runs a realization as it is, so
an add-on runs through `Project.run()` like any other model. Two details apply:

- **Library lookup.** When a realization's absolute `library_file` does not exist (for example, it
  was written for another machine or a container), `ngen_bmi` looks for a library of the same name.
  It searches, in order, the folders in `NGEN_BMI_LIBRARY_PATH` (colon-separated), this checkout's
  `extern/*/cmake_build` builds, and `~/.local/*/lib`. An add-on installed to `~/.local/<model>` is
  therefore found with no setting.
- **Parameters.** `ngen_bmi` finds the model in the realization's `global` block, which is one more
  reason for the global form. Today, making a model's parameters settable through
  `Project.set(...)` takes code. In [pkdash/BMI](https://github.com/pkdash/BMI) `bmi_setup`, it
  needs a config-file codec (unless an existing one, such as key=value, fits), a parameter catalog
  and a `ModelSpec` entry. In this repo it needs an entry in `tools/bmi-wrappers/wrappers.json`. A
  user cannot add these to packages an administrator installed. This is a known limit.

## Worked example: UEB

On a JupyterHub with an administrator-installed `ngen` on `PATH`:

```bash
git clone -b ueb-bmi-data-prep https://github.com/UCHIC/ueb_bmi.git
ueb_bmi/scripts/build_for_ngen.sh BOOST_ROOT=/path/to/boost     # or --with-boost
# -> ~/.local/ueb/lib/libbmiuebcxx.so, checked with ldd
```

Then prepare the inputs and the realization with `ueb_bmi/ngen_data_prep/ueb_ngen_prep.py` (see its
README), and run the `ngen` command it prints. In this repo's devcontainer,
`make -C commands install-ueb` runs the same script; see
[setup-commands.md](../setup-commands.md#ueb-add-on).
