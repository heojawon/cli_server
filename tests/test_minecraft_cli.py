from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from serverscope.cli import app
from serverscope.core.config import save_settings
from serverscope.core.models import Settings
from serverscope.minecraft.rcon import (
    MinecraftRCONAuthenticationError,
    MinecraftRCONTimeoutError,
)

runner = CliRunner()


def _config(tmp_path) -> str:
    path = tmp_path / "servers.toml"
    save_settings(
        Settings(
            minecraft={
                "host": "play.example",
                "rcon_port": 25575,
                "timeout": 2.5,
                "rcon_password_env": "MINECRAFT_TEST_PASSWORD",
            }
        ),
        path,
    )
    return str(path)


def _mock_client(response: str = "Done") -> MagicMock:
    client = MagicMock()
    client.connect = AsyncMock()
    client.execute = AsyncMock(return_value=response)
    client.close = AsyncMock()
    return client


def test_command_uses_environment_credential_without_leaking_it(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "very-secret-value")
    client = _mock_client("Player response")

    with patch("serverscope.cli.MinecraftRCONClient", return_value=client) as constructor:
        result = runner.invoke(
            app,
            ["--config", config, "minecraft", "command", "say hello"],
        )

    assert result.exit_code == 0, result.output
    assert "Player response" in result.output
    assert "very-secret-value" not in result.output
    constructor.assert_called_once_with(
        "play.example",
        port=25575,
        password="very-secret-value",
        timeout=2.5,
    )
    client.execute.assert_awaited_once_with("say hello")
    client.close.assert_awaited_once()


def test_command_reports_missing_or_empty_credential_without_secret(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.delenv("MINECRAFT_TEST_PASSWORD", raising=False)
    missing = runner.invoke(app, ["--config", config, "minecraft", "command", "say hi"])
    assert missing.exit_code == 2
    assert "MINECRAFT_TEST_PASSWORD" in missing.output
    assert "unset or empty" in missing.output

    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "")
    empty = runner.invoke(app, ["--config", config, "minecraft", "save-all"])
    assert empty.exit_code == 2
    assert "MINECRAFT_TEST_PASSWORD" in empty.output


def test_player_name_validation_and_representative_commands(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "secret")
    client = _mock_client()

    with patch("serverscope.cli.MinecraftRCONClient", return_value=client):
        valid = runner.invoke(
            app,
            ["--config", config, "minecraft", "kick", "Alex_1", "maintenance"],
        )

    assert valid.exit_code == 0, valid.output
    client.execute.assert_awaited_once_with("kick Alex_1 maintenance")

    invalid = runner.invoke(
        app,
        ["--config", config, "minecraft", "whitelist", "add", "bad name"],
    )
    assert invalid.exit_code == 2
    assert "Invalid Minecraft player name" in invalid.output


def test_stop_requires_confirmation_and_yes_skips_it(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "secret")
    client = _mock_client()

    with patch("serverscope.cli.MinecraftRCONClient", return_value=client):
        with patch("serverscope.cli.typer.confirm", return_value=False):
            cancelled = runner.invoke(app, ["--config", config, "minecraft", "stop"])

    assert cancelled.exit_code == 0
    assert "cancelled" in cancelled.output
    client.execute.assert_not_awaited()

    with patch("serverscope.cli.MinecraftRCONClient", return_value=client):
        confirmed = runner.invoke(
            app,
            ["--config", config, "minecraft", "stop", "--yes"],
        )
    assert confirmed.exit_code == 0, confirmed.output
    client.execute.assert_awaited_once_with("stop")


def test_console_exits_on_q_and_always_closes(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "secret")
    client = _mock_client()

    with (
        patch("serverscope.cli.MinecraftRCONClient", return_value=client),
        patch("serverscope.cli.Prompt.ask", return_value="q"),
    ):
        result = runner.invoke(app, ["--config", config, "minecraft", "console"])

    assert result.exit_code == 0, result.output
    client.connect.assert_awaited_once()
    client.execute.assert_not_awaited()
    client.close.assert_awaited_once()
    assert "Console closed" in result.output


def test_console_executes_commands_until_exit(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "secret")
    client = _mock_client("Command output")

    with (
        patch("serverscope.cli.MinecraftRCONClient", return_value=client),
        patch("serverscope.cli.Prompt.ask", side_effect=["say hello", "q"]),
    ):
        result = runner.invoke(app, ["--config", config, "minecraft", "console"])

    assert result.exit_code == 0, result.output
    assert "Command output" in result.output
    client.execute.assert_awaited_once_with("say hello")
    client.close.assert_awaited_once()


def test_rcon_errors_are_explicit_and_not_secret_bearing(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setenv("MINECRAFT_TEST_PASSWORD", "do-not-print")
    client = _mock_client()
    client.connect = AsyncMock(
        side_effect=MinecraftRCONAuthenticationError("auth do-not-print")
    )

    with patch("serverscope.cli.MinecraftRCONClient", return_value=client):
        auth = runner.invoke(app, ["--config", config, "minecraft", "save-all"])
    assert auth.exit_code == 1
    assert "authentication failed" in auth.output
    assert "do-not-print" not in auth.output

    client = _mock_client()
    client.execute = AsyncMock(side_effect=MinecraftRCONTimeoutError("timeout"))
    with patch("serverscope.cli.MinecraftRCONClient", return_value=client):
        timeout = runner.invoke(app, ["--config", config, "minecraft", "command", "test"])
    assert timeout.exit_code == 1
    assert "timed out" in timeout.output
