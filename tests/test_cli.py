import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from serverscope.cli import app
from serverscope.core.config import load_settings, save_settings
from serverscope.core.models import Settings
from serverscope.minecraft.status import (
    MinecraftMalformedPayloadError,
    MinecraftStatus,
    MinecraftTimeoutError,
    MinecraftUnreachableError,
)
from serverscope.utils.formatting import safe_terminal_text

runner = CliRunner()


@pytest.fixture
def isolated_default_config(tmp_path, monkeypatch):
    config = tmp_path / "serverscope" / "config.toml"
    monkeypatch.setattr("serverscope.cli.default_config_path", lambda: config)
    return config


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
    assert load_settings(config).general.default_server == "lab"

    listed = runner.invoke(app, ["--config", str(config), "server", "list"])
    assert listed.exit_code == 0, listed.output
    assert "192.0.2.10" in listed.output
    assert "ops" in listed.output


def test_minecraft_status_cli_reports_counts_and_sample_names(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    save_settings(
        Settings(
            minecraft={
                "host": "play.example",
                "status_port": 25565,
                "timeout": 2.5,
            }
        ),
        config,
    )
    response = MinecraftStatus(online=2, max=20, players=("Alex", "Steve"))

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(return_value=response),
    ) as query:
        result = runner.invoke(app, ["--config", str(config), "minecraft", "status"])

    assert result.exit_code == 0, result.output
    assert "MINECRAFT STATUS" in result.output
    assert "play.example" in result.output
    assert "2" in result.output
    assert "20" in result.output
    assert "Alex" in result.output
    assert "Steve" in result.output
    query.assert_awaited_once_with("play.example", 25565, 2.5)


def test_minecraft_status_cli_requires_configured_host(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    save_settings(Settings(), config)

    result = runner.invoke(app, ["--config", str(config), "minecraft", "status"])

    assert result.exit_code == 2
    assert "Minecraft host is not configured" in result.output


def test_minecraft_status_cli_reports_timeout_and_unreachable_errors(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    save_settings(Settings(minecraft={"host": "play.example"}), config)

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(side_effect=MinecraftTimeoutError("timed out")),
    ):
        timeout_result = runner.invoke(
            app, ["--config", str(config), "minecraft", "status"]
        )

    assert timeout_result.exit_code == 1
    assert "timed out" in timeout_result.output

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(side_effect=MinecraftUnreachableError("cannot reach")),
    ):
        unreachable_result = runner.invoke(
            app, ["--config", str(config), "minecraft", "status"]
        )

    assert unreachable_result.exit_code == 1
    assert "Cannot reach Minecraft server" in unreachable_result.output


def test_minecraft_status_cli_reports_malformed_response(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    save_settings(Settings(minecraft={"host": "play.example"}), config)

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(side_effect=MinecraftMalformedPayloadError("bad JSON")),
    ):
        result = runner.invoke(app, ["--config", str(config), "minecraft", "status"])

    assert result.exit_code == 1
    assert "Malformed Minecraft status response" in result.output
    assert "bad JSON" in result.output


def test_remote_text_controls_are_made_visible() -> None:
    assert safe_terminal_text("line\x1b[31mred") == r"line\u001b[31mred"


def test_no_argument_launches_keyboard_menu(isolated_default_config) -> None:
    result = runner.invoke(app, [], input="0\n")
    assert result.exit_code == 0, result.output
    assert "SERVERSCOPE / MAIN MENU" in result.output
    assert "PRIMARY SERVERS" in result.output


def test_keyboard_menu_supports_q_exit(isolated_default_config) -> None:
    result = runner.invoke(app, [], input="q\n")
    assert result.exit_code == 0, result.output
    assert "SERVERSCOPE / MAIN MENU" in result.output


def test_keyboard_menu_handles_ctrl_c(isolated_default_config) -> None:
    with patch("serverscope.cli.Prompt.ask", side_effect=KeyboardInterrupt):
        result = runner.invoke(app, [])
    assert result.exit_code == 0, result.output
    assert "Exit requested" in result.output
    assert "KeyboardInterrupt" not in result.output


def test_keyboard_menu_handles_eof(isolated_default_config) -> None:
    with patch("serverscope.cli.Prompt.ask", side_effect=EOFError):
        result = runner.invoke(app, [])
    assert result.exit_code == 0, result.output
    assert "Input closed" in result.output
    assert "EOFError" not in result.output


def test_main_dashboard_creates_default_config_on_first_run(
    isolated_default_config,
) -> None:
    result = runner.invoke(app, [], input="q\n")

    assert result.exit_code == 0, result.output
    assert isolated_default_config.exists()
    assert load_settings(isolated_default_config) == Settings()
    assert "Created default configuration" in result.output
    assert "Not configured" in result.output


def test_main_dashboard_detects_existing_servers_without_network_probe(
    isolated_default_config,
) -> None:
    settings = Settings(
        general={"default_server": "prod"},
        servers={
            "prod": {"alias": "prod", "host": "ssh.example", "user": "ops"},
            "backup": {"alias": "backup", "host": "backup.example", "user": "ops"},
        },
        minecraft={"host": "play.example", "status_port": 25565},
    )
    save_settings(settings, isolated_default_config)
    original_config = isolated_default_config.read_text(encoding="utf-8")

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(),
    ) as query:
        result = runner.invoke(app, [], input="q\n")

    assert result.exit_code == 0, result.output
    assert "prod" in result.output
    assert "ssh.example:22" in result.output
    assert "play.example:25565" in result.output
    assert "live status on request" in result.output
    assert isolated_default_config.read_text(encoding="utf-8") == original_config
    query.assert_not_awaited()


def test_main_dashboard_queries_minecraft_only_when_selected(
    isolated_default_config,
) -> None:
    save_settings(
        Settings(minecraft={"host": "play.example"}),
        isolated_default_config,
    )
    status = MinecraftStatus(online=3, max=20, players=("Alex",))

    with patch(
        "serverscope.cli.query_minecraft_status",
        new=AsyncMock(return_value=status),
    ) as query:
        result = runner.invoke(app, [], input="15\nq\n")

    assert result.exit_code == 0, result.output
    assert "MINECRAFT STATUS" in result.output
    assert "3" in result.output
    query.assert_awaited_once_with("play.example", 25565, 5.0)


def test_missing_explicit_config_is_not_generated(tmp_path) -> None:
    explicit_config = tmp_path / "custom.toml"

    result = runner.invoke(app, ["--config", str(explicit_config)], input="q\n")

    assert result.exit_code == 2
    assert not explicit_config.exists()


def test_remote_operation_interrupt_exits_without_invalid_result(tmp_path) -> None:
    config = tmp_path / "servers.toml"
    save_settings(
        Settings(servers={"lab": {"alias": "lab", "host": "lab.example", "user": "ops"}}),
        config,
    )

    def interrupt_run(coroutine):
        coroutine.close()
        raise KeyboardInterrupt

    with (
        patch("serverscope.cli._executor", return_value=MagicMock()),
        patch("serverscope.cli.asyncio.run", side_effect=interrupt_run),
    ):
        result = runner.invoke(
            app,
            ["--config", str(config), "exec", "lab", "uptime"],
            input="y\n",
        )

    assert result.exit_code == 130, result.output
    assert "Remote operation interrupted" in result.output
    assert "AttributeError" not in result.output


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

    def resume_in_memory(awaitable):
        sent = None
        while True:
            try:
                yielded = awaitable.send(sent)
            except StopIteration as completed:
                return completed.value
            if not inspect.isawaitable(yielded):
                sent = yielded
                continue
            try:
                sent = resume_in_memory(yielded)
            except BaseException as error:
                try:
                    yielded = awaitable.throw(error)
                except StopIteration as completed:
                    return completed.value
                except BaseException:
                    raise
                else:
                    sent = yielded

    async def gather_in_memory(*awaitables, **_kwargs):
        results = []
        for awaitable in awaitables:
            results.append(await awaitable)
        return results

    def run_in_memory(coro):
        try:
            return resume_in_memory(coro)
        except KeyboardInterrupt:
            return None

    with (
        patch("serverscope.cli._executor", side_effect=lambda profile, _: executors[profile.alias]),
        patch("serverscope.cli.SystemCollector", FakeCollector),
        patch("serverscope.cli.Live", return_value=live),
        patch("serverscope.cli.asyncio.sleep", new=AsyncMock(side_effect=KeyboardInterrupt)),
        patch("serverscope.cli.asyncio.gather", side_effect=gather_in_memory),
        patch("serverscope.cli.asyncio.run", side_effect=run_in_memory),
    ):
        result = runner.invoke(app, ["--config", str(config), "monitor-all"])

    assert result.exit_code == 0, result.output
    assert collectors == list(executors.values())
    for executor in executors.values():
        executor.close.assert_awaited_once()
