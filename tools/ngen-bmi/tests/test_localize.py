"""find_library's search order: $NGEN_BMI_LIBRARY_PATH, the checkout's extern builds, ~/.local/*/lib."""
import pytest

from ngen_bmi import localize
from ngen_bmi.localize import find_library

LIB = "libbmiuebcxx.so"


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """An empty repo, an empty home and no search path; returns (repo, home)."""
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir()
    home.mkdir()
    monkeypatch.setattr(localize, "REPO_ROOT", repo)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(localize.LIBRARY_PATH_ENV, raising=False)
    return repo, home


def _lib(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / LIB).write_text("")
    return (folder / LIB).resolve()


def test_not_found(dirs):
    assert find_library(LIB) is None


def test_extern_build_still_found(dirs):
    repo, _ = dirs
    expected = _lib(repo / "extern/ueb-bmi/cmake_build")
    assert find_library(LIB) == expected


def test_user_prefix_layout(dirs):
    _, home = dirs
    expected = _lib(home / ".local/ueb/lib")
    assert find_library(LIB) == expected


def test_order_path_then_extern_then_home(dirs, monkeypatch, tmp_path):
    repo, home = dirs
    in_home = _lib(home / ".local/ueb/lib")
    in_repo = _lib(repo / "extern/ueb-bmi/cmake_build")
    assert find_library(LIB) == in_repo          # extern before ~/.local
    on_path = _lib(tmp_path / "addons/lib")
    monkeypatch.setenv(localize.LIBRARY_PATH_ENV,
                       f"{tmp_path / 'missing'}::{tmp_path / 'addons/lib'}")
    assert find_library(LIB) == on_path          # path first; missing and empty entries skipped
    monkeypatch.delenv(localize.LIBRARY_PATH_ENV)
    (repo / "extern/ueb-bmi/cmake_build" / LIB).unlink()
    assert find_library(LIB) == in_home          # ~/.local last


def test_path_entries_expand_tilde(dirs, monkeypatch):
    _, home = dirs
    expected = _lib(home / "custom/lib")
    monkeypatch.setenv(localize.LIBRARY_PATH_ENV, "~/custom/lib")
    assert find_library(LIB) == expected


def test_relative_entry_and_missing_home(dirs, monkeypatch, tmp_path):
    repo, home = dirs
    expected = _lib(tmp_path / "rel/lib")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(localize.LIBRARY_PATH_ENV, "rel/lib")     # relative to the cwd
    assert find_library(LIB) == expected
    monkeypatch.delenv(localize.LIBRARY_PATH_ENV)
    monkeypatch.setenv("HOME", str(tmp_path / "no-such-home"))
    assert find_library(LIB) is None
