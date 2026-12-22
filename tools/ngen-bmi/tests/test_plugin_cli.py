"""The ``ngen-bmi`` terminal command (``ngen-bmi plugin ...``)."""

import json

import pytest

from ngen_bmi.plugins.cli import main


def test_cli_install_list_remove(plugins_home, fake_repo, fake_ngen, tmp_path, capsys):
    assert main(["plugin", "install", str(fake_repo), "--prefix", str(tmp_path / "prefix")]) == 0
    assert (plugins_home / "fake" / "install.json").is_file()
    capsys.readouterr()
    assert main(["plugin", "list"]) == 0
    out = capsys.readouterr().out
    assert "fake" in out and "bmi_c++" in out and "libfake.so" in out
    assert "prepare" in out and "parameters" in out
    assert main(["plugin", "remove", "fake"]) == 0
    assert not (plugins_home / "fake").exists()
    capsys.readouterr()
    assert main(["plugin", "list"]) == 0
    assert "no plugins" in capsys.readouterr().out.lower()


def test_cli_install_no_build(plugins_home, fake_repo, fake_ngen, tmp_path, capsys):
    assert main(["plugin", "install", str(fake_repo), "--prefix", str(tmp_path / "p"),
                 "--no-build"]) == 1
    assert "ERROR:" in capsys.readouterr().err


def test_cli_check_prints_problems(installed_fake, prepared_fake, capsys):
    assert main(["plugin", "check", "fake"]) == 0
    assert main(["plugin", "check", "fake", str(prepared_fake.folder)]) == 0
    (prepared_fake.folder / "config" / "fake_cat-1.ini").unlink()
    capsys.readouterr()
    assert main(["plugin", "check", "fake", str(prepared_fake.folder)]) == 1
    out = capsys.readouterr().out
    assert "init_config" in out and "fake_cat-1.ini" in out


def test_cli_check_unknown_name(plugins_home, capsys):
    assert main(["plugin", "check", "nothere"]) == 1
    assert "nothere" in capsys.readouterr().out


def test_cli_prepare_extra_after_dashdash(installed_fake, hf_gpkg, tmp_path, capsys):
    out = tmp_path / "run"
    assert main(["plugin", "prepare", "fake", "--gpkg", str(hf_gpkg), "--forcing", str(hf_gpkg),
                 "--start", "2010-12-01", "--end", "2010-12-02", "--out", str(out),
                 "--ids", "cat-1", "cat-3", "--", "--synthetic", "--max-cells", "5"]) == 0
    args = json.loads((out / "prep-args.json").read_text())
    assert args["extra"] == ["--synthetic", "--max-cells", "5"]
    assert args["args"]["ids"] == "cat-1,cat-3"
    assert str(out) in capsys.readouterr().out


def test_cli_prepare_failure_is_error(installed_fake, hf_gpkg, tmp_path, capsys):
    assert main(["plugin", "prepare", "fake", "--gpkg", str(hf_gpkg), "--forcing", str(hf_gpkg),
                 "--start", "a", "--end", "b", "--out", str(tmp_path / "run"),
                 "--", "--fail"]) == 1
    assert "prepare.log" in capsys.readouterr().err


def test_cli_schema_is_json(capsys):
    assert main(["plugin", "schema"]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert {"schema_version", "name", "bmi"} <= set(schema["required"])


def test_cli_needs_subcommand(capsys):
    with pytest.raises(SystemExit):
        main([])


def test_cli_run(installed_fake, prepared_fake, fake_ngen, tmp_path):
    out = tmp_path / "exp1"
    assert main(["plugin", "run", str(prepared_fake.folder), "--run-dir", str(out)]) == 0
    assert (out / "cat-1.csv").is_file()


def test_cli_run_uses_ngen_option(prepared_fake, fake_ngen, tmp_path, monkeypatch):
    import warnings
    from ngen_bmi.plugins import PluginWarning
    monkeypatch.setenv("NGEN_BIN", str(tmp_path / "no-such-ngen"))
    out = tmp_path / "exp1"
    with warnings.catch_warnings():
        warnings.simplefilter("error", PluginWarning)    # the checks use --ngen too
        assert main(["plugin", "run", str(prepared_fake.folder), "--run-dir", str(out),
                     "--ngen", str(fake_ngen)]) == 0
    assert (out / "ngen.log").read_text().startswith(f"$ {fake_ngen} ")


def test_cli_run_failure_is_an_error_line(prepared_fake, fake_ngen, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_NGEN_EXIT", "3")
    assert main(["plugin", "run", str(prepared_fake.folder), "--run-dir",
                 str(tmp_path / "exp1")]) == 1
    assert "ERROR: ngen exited with status 3" in capsys.readouterr().err
