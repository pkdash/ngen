"""Fake plugin build: writes ${FAKE_PREFIX}/lib/libfake.so (a text file, not a library)."""
import os
import sys
from pathlib import Path

if os.environ.get("FAKE_BUILD_FAIL"):
    for i in range(1, 26):
        print("build step", i)
    print("ERROR: the fake build failed")
    sys.exit(2)
prefix = Path(os.environ["FAKE_PREFIX"])
(prefix / "lib").mkdir(parents=True, exist_ok=True)
(prefix / "lib" / "libfake.so").write_text("not a real library\n")
print("built", prefix)
