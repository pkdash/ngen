"""A pure-Python stand-in for a model's pymt wrapper (after bmi_setup/tests/fake_bmi.py).

Reads a key=value config, exposes ``scalar`` as a settable BMI variable and
``q_out`` as an output.
"""
import numpy as np


class FakeBmi:
    VARS = {"scalar": ("float64", 1), "q_out": ("float64", 1)}

    def __init__(self):
        self._vals = None

    def initialize(self, config):
        with open(config) as fh:
            pairs = dict(line.strip().split("=", 1) for line in fh if "=" in line)
        self._vals = {"scalar": np.array([float(pairs.get("scalar", 0.0))]),
                      "q_out": np.zeros(1)}

    def finalize(self):
        self._vals = None

    def _check(self, name):
        if self._vals is None:
            raise RuntimeError("not initialized")
        if name not in self.VARS:
            raise RuntimeError(f"unknown variable {name}")

    def get_var_type(self, name):
        return self.VARS[name][0]

    def get_var_itemsize(self, name):
        return np.dtype(self.get_var_type(name)).itemsize

    def get_var_nbytes(self, name):
        return self.get_var_itemsize(name) * self.VARS[name][1]

    def get_var_units(self, name):
        return "m"

    def get_input_var_names(self):
        return ("scalar",)

    def get_output_var_names(self):
        return ("q_out",)

    def get_value(self, name, dest=None):
        self._check(name)
        return self._vals[name].copy()

    def set_value(self, name, src):
        self._check(name)
        self._vals[name][:] = np.asarray(src, dtype=self.VARS[name][0])

    def update(self):
        self._vals["q_out"] += self._vals["scalar"]
