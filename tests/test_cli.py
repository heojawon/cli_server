from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from serverscope.cli import app
from serverscope.core.config import save_settings
from serverscope.core.models import Settings
from serverscope.utils.formatting import safe_terminal_text

runner = CliRunner()


def test_server_profile_cli_round_trip_without_credentials(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    added = runner.invoke(
        app,
        [
            "--config",
            str(config),
            "server",
            "add",
            "--alias",
            "lab",
            "--host",
            "192.0.2.10",
            "--user",
            "ops",
            "--auth-method",
            "agent",
        ],
    )
    assert added.exit_code == 0, added.output
    assert "Added server profile" in added.output
    assert "password" not in config.read_text(encoding="utf-8").lower()

    listed = runner.invoke(app, ["--config", str(config), "server", "list"])
    assert listed.exit_code == 0, listed.output
    assert "192.0.2.10" in listed.output
    assert "ops" in listed.output


def test_remote_text_controls_are_made_visible() -> None:
    assert safe_terminal_text("line\x1b[31mred") == r"line\u001b[31mred"


def test_no_argument_launches_keyboard_menu() -> None:
    result = runner.invoke(app, [], input="0\n")
    assert result.exit_code == 0, result.output
    assert "SERVERSCOPE / CONTROL CENTER" in result.output


def test_default_actions_load_from_bundled_resource(tmp_path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "actions.toml").write_text(
        '[[actions]]\nid = "bundled-check"\nname = "Bundled check"\n'
        'description = "Verify bundled action data."\ncommand = "hostname"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("serverscope.cli.sys._MEIPASS", str(tmp_path), raising=False)

    result = runner.invoke(app, ["action", "list"])

    assert result.exit_code == 0, result.output
    assert "bundled-check" in result.output


def test_monitor_all_reuses_and_closes_each_server_executor(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    settings = Settings(
        servers={
            alias: {"alias": alias, "host": f"{alias}.example.net", "user": "ops"}
            for alias in ("alpha", "beta")
        }
    )
    save_settings(settings, config)
    executors = {alias: MagicMock() for alias in settings.servers}
    for executor in executors.values():
        executor.close = AsyncMock()
    collectors = []

    class FakeCollector:
        def __init__(self, executor):
            self.executor = executor
            collectors.append(executor)

        async def collect(self):
            section = MagicMock(error=None)
            section.pretty_name = "Linux"
            section.usage_percent = None
            section.total_bytes = 0
            section.available_bytes = None
            section.filesystems = []
            section.interfaces = []
            return MagicMock(
                system=section,
                cpu=section,
                memory=section,
                disk=section,
                network=section,
            )

    live = MagicMock()
    live.__enter__.return_value = live

    with (
        patch("serverscope.cli._executor", side_effect=lambda profile, _: executors[profile.alias]),
        patch("serverscope.cli.SystemCollector", FakeCollector),
        patch("serverscope.cli.Live", return_value=live),
        patch("serverscope.cli.asyncio.sleep", new=AsyncMock(side_effect=KeyboardInterrupt)),
    ):
        result = runner.invoke(app, ["--config", str(config), "monitor-all"])

    assert result.exit_code == 0, result.output
    assert collectors == list(executors.values())
    for executor in executors.values():
        executor.close.assert_awaited_once()
