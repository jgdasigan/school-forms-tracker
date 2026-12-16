import sys

import pytest
from dotenv import dotenv_values

import create_local_credentials
from app import auth


@pytest.mark.parametrize("old_password", ["too-short", "x" * 129, None])
def test_repair_replaces_only_the_invalid_password(tmp_path, capsys, old_password):
    env_file = tmp_path / ".env"
    other_settings = "# Local settings\nRAPID_REGISTRAR_EMAIL=local@example.com\nCUSTOM_SETTING='keep this'\n"
    password_line = f"RAPID_REGISTRAR_PASSWORD={old_password}\n" if old_password else ""
    env_file.write_text(other_settings + password_line, encoding="utf-8")

    create_local_credentials.repair_password(env_file)

    password = dotenv_values(env_file)["RAPID_REGISTRAR_PASSWORD"]
    assert 12 <= len(password) <= 128
    assert env_file.read_text(encoding="utf-8") == other_settings + f"RAPID_REGISTRAR_PASSWORD={password}\n"
    assert password not in capsys.readouterr().out

    create_local_credentials.repair_password(env_file)
    assert dotenv_values(env_file)["RAPID_REGISTRAR_PASSWORD"] == password


def test_generator_does_not_change_existing_settings_without_repair_flag(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    existing_settings = "RAPID_REGISTRAR_PASSWORD=too-short\n"
    env_file.write_text(existing_settings, encoding="utf-8")
    monkeypatch.setattr(create_local_credentials, "__file__", str(tmp_path / "create_local_credentials.py"))
    monkeypatch.setattr(sys, "argv", ["create_local_credentials.py"])

    create_local_credentials.main()

    assert env_file.read_text(encoding="utf-8") == existing_settings


def test_bootstrap_does_not_include_invalid_password_in_startup_error(monkeypatch):
    monkeypatch.setenv("RAPID_REGISTRAR_EMAIL", "local@example.com")
    monkeypatch.setenv("RAPID_REGISTRAR_PASSWORD", "too-short")

    with pytest.raises(RuntimeError, match="RAPID_REGISTRAR_PASSWORD must be") as error:
        auth.bootstrap_registrar()

    assert "too-short" not in str(error.value)
