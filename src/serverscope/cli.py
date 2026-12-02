from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import sys
from collections.abc import Awaitable, Callable
from dataclasses import asdict, is_dataclass
from getpass import getpass
from pathlib import Path
from typing import Annotated

import asyncssh
import typer
from pydantic import ValidationError
from rich import box
from rich.console import Console
from rich.live import Live
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from serverscope.actions import ActionConfigError, ActionError, ActionRegistry
from serverscope.collectors import SystemCollector
from serverscope.collectors.docker import (
    DockerImageCollector,
    DockerInventoryCollector,
    DockerLogCollector,
    DockerNetworkCollector,
    DockerStatsCollector,
    DockerVolumeCollector,
)
from serverscope.collectors.hardware import HardwareCollector, SensorCollector
from serverscope.collectors.network import (
    NetworkCollector,
    NetworkDiagnosticCollector,
    PortCollector,
)
from serverscope.collectors.process import ProcessCollector
from serverscope.collectors.services import ServiceCollector
from serverscope.commands.process import terminate_process
from serverscope.commands.services import restart_service, start_service, stop_service
from serverscope.connection.executor import SSHExecutor
from serverscope.connection.hostkeys import HostKeyStoreError, store_host_key
from serverscope.connection.ssh import SSHConnectionError, SSHProfile
from serverscope.core.config import default_config_path, load_settings, save_settings
from serverscope.core.exceptions import ConfigError
from serverscope.core.models import AuthMethod, ServerProfile, Settings
from serverscope.minecraft.rcon import (
    MinecraftRCONAuthenticationError,
    MinecraftRCONClient,
    MinecraftRCONError,
    MinecraftRCONMalformedPacketError,
    MinecraftRCONTimeoutError,
    MinecraftRCONUnreachableError,
)
from serverscope.minecraft.status import (
    MinecraftMalformedPayloadError,
    MinecraftTimeoutError,
    MinecraftUnreachableError,
    query_minecraft_status,
)
from serverscope.monitoring.alerts import AlertEngine, AlertRule, Severity
from serverscope.monitoring.diagnosis import DiagnosisEngine, metrics_from_snapshot
from serverscope.monitoring.history import MetricHistory
from serverscope.ui.dashboard import run_dashboard
from serverscope.ui.theme import THEME
from serverscope.utils.formatting import safe_terminal_text

app = typer.Typer(
    name="serverscope",
    help="SSH-based server monitoring and management.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="rich",
)
server_app = typer.Typer(help="Manage saved server profiles.", no_args_is_help=True)
process_app = typer.Typer(help="Inspect and manage processes.", no_args_is_help=True)
service_app = typer.Typer(help="Inspect and manage systemd services.", no_args_is_help=True)
docker_app = typer.Typer(help="Inspect Docker resources.", no_args_is_help=True)
action_app = typer.Typer(help="Run configured quick actions.", no_args_is_help=True)
network_app = typer.Typer(
    help="Inspect network interfaces, sockets, and routes.", no_args_is_help=True
)
minecraft_app = typer.Typer(help="Query a configured Minecraft server.", no_args_is_help=True)
minecraft_whitelist_app = typer.Typer(
    help="Manage the Minecraft whitelist.", no_args_is_help=True
)
minecraft_app.add_typer(minecraft_whitelist_app, name="whitelist")
app.add_typer(server_app, name="server")
app.add_typer(process_app, name="process")
app.add_typer(service_app, name="service")
app.add_typer(docker_app, name="docker")
app.add_typer(action_app, name="action")
app.add_typer(network_app, name="network")
app.add_typer(minecraft_app, name="minecraft")

console = Console(theme=THEME)


@app.callback()
def configure(
    ctx: typer.Context,
    config_file: Annotated[
        Path | None,
        typer.Option("--config", help="Path to a TOML configuration file."),
    ] = None,
    actions_file: Annotated[
        Path | None,
        typer.Option("--actions", help="Path to a TOML quick-action file."),
    ] = None,
) -> None:
    ctx.ensure_object(dict)
    ctx.obj["config_file"] = config_file
    ctx.obj["actions_file"] = actions_file
    if ctx.invoked_subcommand is None:
        try:
            interactive_menu(ctx)
        except KeyboardInterrupt:
            console.print("\n[muted]Exit requested. Goodbye.[/] ")
        except EOFError:
            console.print("\n[muted]Input closed. Goodbye.[/] ")


def _load_settings(ctx: typer.Context, *, creating: bool = False) -> Settings:
    config_file: Path | None = ctx.obj.get("config_file")
    explicit_config = config_file is not None
    try:
        if config_file is None:
            config_file = default_config_path()
            if not config_file.exists():
                settings = Settings()
                save_settings(settings, config_file)
                console.print(
                    "[muted]Created default configuration: "
                    f"{safe_terminal_text(str(config_file))}[/]"
                )
                return settings
        return load_settings(config_file)
    except ConfigError as error:
        if creating and explicit_config and config_file is not None and not config_file.exists():
            return Settings()
        console.print(f"[error]{error}[/]")
        raise typer.Exit(code=2) from error


@server_app.command("list")
def list_servers(ctx: typer.Context) -> None:
    """List configured server profiles."""
    settings = _load_settings(ctx)
    if not settings.servers:
        console.print("[muted]No servers configured. Use [accent]server add[/] to add one.[/]")
        return

    table = Table(title="REGISTERED SERVERS", box=box.ROUNDED, border_style="bright_blue")
    table.add_column("ALIAS", style="accent")
    table.add_column("HOST")
    table.add_column("PORT", justify="right")
    table.add_column("USER")
    table.add_column("AUTH")
    for profile in sorted(settings.servers.values(), key=lambda item: item.alias.casefold()):
        table.add_row(
            profile.alias,
            profile.host,
            str(profile.port),
            profile.user,
            profile.auth_method.value,
        )
    console.print(table)


@server_app.command("add")
def add_server(
    ctx: typer.Context,
    alias: Annotated[str, typer.Option(prompt=True, help="Short profile name.")],
    host: Annotated[str, typer.Option(prompt=True, help="IP address or DNS name.")],
    user: Annotated[str, typer.Option(prompt=True, help="SSH username.")],
    port: Annotated[int, typer.Option(min=1, max=65535)] = 22,
    auth_method: Annotated[
        str, typer.Option(help="SSH authentication: key, agent, or password prompt.")
    ] = "key",
    key_path: Annotated[
        Path | None,
        typer.Option(help="Private-key path (never key contents)."),
    ] = None,
) -> None:
    """Add a server profile without storing credentials."""
    settings = _load_settings(ctx, creating=True)
    if alias in settings.servers:
        console.print(f"[error]A server with alias '{alias}' already exists.[/]")
        raise typer.Exit(code=2)
    try:
        profile = ServerProfile(
            alias=alias,
            host=host,
            user=user,
            port=port,
            auth_method=AuthMethod(auth_method),
            key_path=key_path,
        )
        updated = Settings.model_validate(
            {
                **settings.model_dump(mode="python"),
                "general": {
                    **settings.general.model_dump(mode="python"),
                    "default_server": settings.general.default_server or profile.alias,
                },
                "servers": {**settings.servers, profile.alias: profile},
            }
        )
        save_settings(updated, ctx.obj.get("config_file"))
    except (ValueError, ValidationError, ConfigError) as error:
        console.print(f"[error]Could not add server: {error}[/]")
        raise typer.Exit(code=2) from error
    console.print(f"[success]Added server profile [accent]{profile.alias}[/].[/]")


@server_app.command("remove")
def remove_server(
    ctx: typer.Context,
    alias: Annotated[str, typer.Argument(help="Server profile alias.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Remove a saved profile; this does not change the remote server."""
    settings = _load_settings(ctx)
    if alias not in settings.servers:
        console.print(f"[error]Unknown server alias: {alias}[/]")
        raise typer.Exit(code=2)
    if not yes and not typer.confirm(f"Remove server profile '{alias}'?"):
        raise typer.Abort()
    remaining = {key: value for key, value in settings.servers.items() if key != alias}
    try:
        updated = Settings.model_validate(
            {**settings.model_dump(mode="python"), "servers": remaining}
        )
        save_settings(updated, ctx.obj.get("config_file"))
    except ConfigError as error:
        console.print(f"[error]Could not save configuration: {error}[/]")
        raise typer.Exit(code=2) from error
    console.print(f"[success]Removed server profile [accent]{alias}[/].[/]")


@server_app.command("edit")
def edit_server(
    ctx: typer.Context,
    alias: Annotated[str, typer.Argument(help="Server profile alias.")],
    host: Annotated[str | None, typer.Option(help="New IP address or DNS name.")] = None,
    user: Annotated[str | None, typer.Option(help="New SSH username.")] = None,
    port: Annotated[int | None, typer.Option(min=1, max=65535)] = None,
    key_path: Annotated[Path | None, typer.Option(help="New private-key path.")] = None,
    auth_method: Annotated[str | None, typer.Option(help="key, agent, or password.")] = None,
) -> None:
    """Edit a saved server profile without storing credentials."""
    settings = _load_settings(ctx)
    profile = settings.servers.get(alias)
    if profile is None:
        console.print(f"[error]Unknown server alias: {alias}[/]")
        raise typer.Exit(code=2)
    try:
        updates = {
            key: value
            for key, value in {
                "host": host,
                "user": user,
                "port": port,
                "key_path": key_path,
                "auth_method": AuthMethod(auth_method) if auth_method else None,
            }.items()
            if value is not None
        }
    except ValueError as error:
        console.print(f"[error]Invalid server field: {error}[/]")
        raise typer.Exit(code=2) from error
    if not updates:
        console.print(
            "[error]Provide at least one of --host, --user, --port, --key-path, "
            "or --auth-method.[/]"
        )
        raise typer.Exit(code=2)
    try:
        replacement = ServerProfile.model_validate({**profile.model_dump(mode="python"), **updates})
        updated = Settings.model_validate(
            {
                **settings.model_dump(mode="python"),
                "servers": {**settings.servers, alias: replacement},
            }
        )
        save_settings(updated, ctx.obj.get("config_file"))
    except (ValueError, ValidationError, ConfigError) as error:
        console.print(f"[error]Could not update server: {error}[/]")
        raise typer.Exit(code=2) from error
    console.print(f"[success]Updated server profile [accent]{alias}[/].[/]")


@server_app.command("trust")
def trust_server(
    ctx: typer.Context,
    alias: Annotated[str, typer.Argument(help="Server profile alias.")],
) -> None:
    """Review a first-contact SSH fingerprint and add the approved key to known_hosts."""
    profile = _profile(ctx, alias)
    settings = _load_settings(ctx)

    async def discover():
        return await asyncssh.get_server_host_key(
            profile.host,
            port=profile.port,
            connect_timeout=settings.ssh.connect_timeout,
        )

    try:
        key = asyncio.run(discover())
        if key is None:
            console.print("[error]Server did not provide a host key.[/]")
            raise typer.Exit(code=1)
        fingerprint = key.get_fingerprint("sha256")
        console.print(f"Endpoint: {profile.host}:{profile.port}")
        console.print(f"SHA256 fingerprint: [accent]{fingerprint}[/]")
        console.print(
            "[warning]Compare this fingerprint with the server administrator or another "
            "trusted channel before accepting it.[/]"
        )
        if not typer.confirm("Trust and add this host key to your local known_hosts file?"):
            console.print("[muted]Host key was not added.[/]")
            return
        path = store_host_key(profile.host, profile.port, key)
    except (asyncssh.Error, OSError, HostKeyStoreError) as error:
        console.print(f"[error]Could not trust host key: {error}[/]")
        raise typer.Exit(code=1) from error
    console.print(f"[success]Host key added to {path}.[/]")


@app.command()
def connect(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """Establish and verify an SSH connection to a configured server."""
    ping(ctx, server)


@app.command()
def shell(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """Open an interactive SSH terminal on a configured server."""
    profile = _profile(ctx, server)
    executor = _executor(profile, _load_settings(ctx))
    size = shutil.get_terminal_size(fallback=(120, 40))

    async def open_shell() -> int:
        try:
            connection = await executor.connect()
            process = await connection.create_process(
                term_type="xterm",
                term_size=(size.columns, size.lines),
                stdin=sys.stdin.buffer,
                stdout=sys.stdout.buffer,
                stderr=sys.stderr.buffer,
            )
            result = await process.wait()
            return int(result.exit_status or 0)
        finally:
            await executor.close()

    try:
        exit_status = asyncio.run(open_shell())
    except (KeyboardInterrupt, asyncio.CancelledError):
        return
    except SSHConnectionError as error:
        console.print(f"[error]Interactive SSH failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if exit_status:
        raise typer.Exit(code=exit_status)


def _profile(ctx: typer.Context, alias: str) -> ServerProfile:
    settings = _load_settings(ctx)
    profile = settings.servers.get(alias)
    if profile is None:
        console.print(f"[error]Unknown server alias: {alias}[/]")
        raise typer.Exit(code=2)
    return profile


def _executor(profile: ServerProfile, settings: Settings | None = None) -> SSHExecutor:
    settings = settings or Settings()

    async def password_callback() -> str:
        return await asyncio.to_thread(getpass, f"SSH password for {profile.user}@{profile.host}: ")

    return SSHExecutor(
        profile=SSHProfile.from_profile(profile),
        password_callback=password_callback,
        connect_timeout=settings.ssh.connect_timeout,
        keepalive_interval=settings.ssh.keepalive_interval,
    )


def _run_remote[T](
    ctx: typer.Context,
    profile: ServerProfile,
    operation: Callable[[SSHExecutor], Awaitable[T]],
) -> T:
    executor = _executor(profile, _load_settings(ctx))

    async def run() -> T:
        try:
            return await operation(executor)
        finally:
            await executor.close()

    try:
        return asyncio.run(run())
    except (KeyboardInterrupt, asyncio.CancelledError) as error:
        console.print("[muted]Remote operation interrupted.[/]")
        raise typer.Exit(code=130) from error
    except SSHConnectionError as error:
        console.print(f"[error]SSH operation failed: {error}[/]")
        raise typer.Exit(code=1) from error


def _action_registry(ctx: typer.Context) -> ActionRegistry:
    action_path = ctx.obj.get("actions_file")
    if action_path is None:
        bundle_root = getattr(sys, "_MEIPASS", None)
        if bundle_root is not None:
            action_path = Path(bundle_root) / "config" / "actions.toml"
        else:
            action_path = Path(__file__).resolve().parents[2] / "config" / "actions.toml"
    if action_path.exists():
        return ActionRegistry.load(action_path)
    if ctx.obj.get("actions_file") is not None:
        raise ActionConfigError(f"action configuration file not found: {action_path}")
    return ActionRegistry()


def _history_path(server: str, settings: Settings) -> Path:
    directory = (
        settings.general.data_dir
        if settings.general.data_dir is not None
        else default_config_path().parent / "history"
    )
    digest = hashlib.sha256(server.encode("utf-8")).hexdigest()[:20]
    return directory / f"{digest}.jsonl"


def _add_text_row(table: Table, *values: object) -> None:
    table.add_row(*(Text(safe_terminal_text(value)) for value in values))


@app.command()
def ping(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
) -> None:
    """Test SSH connectivity and report remote command latency."""
    profile = _profile(ctx, server)
    settings = _load_settings(ctx)
    executor = _executor(profile, settings)

    async def check() -> float:
        try:
            result = await executor.run("true", timeout=settings.ssh.command_timeout)
            if result.exit_status != 0:
                raise SSHConnectionError(result.stderr or "SSH health check failed")
            return result.elapsed
        finally:
            await executor.close()

    try:
        elapsed = asyncio.run(check())
    except SSHConnectionError as error:
        console.print(f"[error]SSH failed: {error}[/]")
        raise typer.Exit(code=1) from error
    console.print(f"[success]{server} is reachable[/] [muted]({elapsed * 1000:.0f} ms)[/]")


@app.command()
def exec(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    command: Annotated[str, typer.Argument(help="Remote command to execute.")],
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Confirm execution without prompting.")
    ] = False,
) -> None:
    """Execute a command on a remote server over SSH."""
    if not yes and not typer.confirm(f"Execute on {server}: {command}?"):
        raise typer.Abort()
    profile = _profile(ctx, server)
    settings = _load_settings(ctx)
    result = _run_remote(
        ctx,
        profile,
        lambda executor: executor.run(command, timeout=settings.ssh.command_timeout),
    )
    if result.stdout:
        safe_stdout = safe_terminal_text(result.stdout)
        console.print(Text(safe_stdout), end="" if safe_stdout.endswith("\n") else "\n")
    if result.stderr:
        safe_stderr = safe_terminal_text(result.stderr)
        console.print(
            Text(safe_stderr, style="error"),
            end="" if safe_stderr.endswith("\n") else "\n",
        )
    console.print(f"[muted]exit={result.exit_status}  elapsed={result.elapsed:.3f}s[/]")
    if result.exit_status:
        raise typer.Exit(code=result.exit_status)


@app.command()
def info(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    section: Annotated[
        str | None,
        typer.Option(
            "--section",
            help="Optional section: system, cpu, memory, disk, or network.",
        ),
    ] = None,
) -> None:
    """Collect and display read-only Linux system information."""
    sections = {"system", "cpu", "memory", "disk", "network", "hardware"}
    if section is not None and section not in sections:
        console.print(
            f"[error]Unsupported section '{section}'. Choose from {', '.join(sorted(sections))}.[/]"
        )
        raise typer.Exit(code=2)
    profile = _profile(ctx, server)
    executor = _executor(profile, _load_settings(ctx))

    async def collect() -> object:
        try:
            if section == "hardware":
                return await HardwareCollector(executor).collect()
            return await SystemCollector(executor).collect()
        finally:
            await executor.close()

    try:
        snapshot = asyncio.run(collect())
    except SSHConnectionError as error:
        console.print(f"[error]SSH collection failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if not is_dataclass(snapshot):
        raise typer.Exit(code=1)
    values = asdict(snapshot)
    chosen = (
        {section: values}
        if section == "hardware"
        else ({section: values[section]} if section else values)
    )
    for name, value in chosen.items():
        table = Table(title=name.upper(), box=box.ROUNDED, border_style="bright_blue")
        table.add_column("FIELD", style="muted")
        table.add_column("VALUE")
        for key, item in value.items():
            table.add_row(
                key.replace("_", " "),
                Text(safe_terminal_text(item)) if item is not None else "N/A",
            )
        console.print(table)


@app.command()
def monitor(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    interval: Annotated[
        float | None,
        typer.Option("--interval", min=0.1, help="Dashboard refresh interval in seconds."),
    ] = None,
) -> None:
    """Open the live system telemetry dashboard."""
    profile = _profile(ctx, server)
    settings = _load_settings(ctx)
    refresh = interval if interval is not None else settings.general.refresh_interval
    if refresh <= 0:
        console.print("[error]Refresh interval must be greater than zero.[/]")
        raise typer.Exit(code=2)
    # Sharing one executor lets the collectors reuse the same SSH connection.
    executor = _executor(profile, settings)
    collector = SystemCollector(executor)
    process_collector = ProcessCollector(executor, limit=5)
    service_collector = ServiceCollector(executor)
    service_snapshot = None
    service_sampled_at = 0.0
    monitoring = settings.monitoring
    metric_rules = (
        ("cpu.utilization_percent", monitoring.cpu_warning, monitoring.cpu_critical),
        (
            "memory.used_percent",
            monitoring.memory_warning,
            monitoring.memory_critical,
        ),
        ("disk.max_use_percent", monitoring.disk_warning, monitoring.disk_critical),
        (
            "cpu.temperature_celsius",
            monitoring.temperature_warning,
            monitoring.temperature_critical,
        ),
    )
    alert_engine = AlertEngine(
        [
            AlertRule(
                name=f"{metric}-{level}",
                metric=metric,
                threshold=threshold,
                severity=severity,
                consecutive_samples=3,
                recommendation=f"Review the {metric} history and related processes.",
            )
            for metric, warning, critical in metric_rules
            for level, threshold, severity in (
                ("warning", warning, Severity.WARNING),
                ("critical", critical, Severity.CRITICAL),
            )
        ]
        + [
            AlertRule(
                name="failed-services",
                metric="service.failed_count",
                threshold=0,
                severity=Severity.WARNING,
                operator="gt",
                consecutive_samples=1,
                recommendation="Inspect failed systemd units and their journal entries.",
            )
        ]
    )
    diagnosis_engine = DiagnosisEngine()
    try:
        history = MetricHistory(
            samples_per_metric=monitoring.history_limit,
            max_metrics=16,
            path=_history_path(server, settings),
        )
    except (OSError, ValueError) as error:
        console.print(f"[error]Could not load metric history: {error}[/]")
        raise typer.Exit(code=1) from error

    async def collect():
        nonlocal service_snapshot, service_sampled_at
        snapshot, processes, sensors = await asyncio.gather(
            collector.collect(),
            process_collector.collect(limit=5),
            SensorCollector(executor).collect(),
        )
        now = asyncio.get_running_loop().time()
        # Service inventory changes slowly, so refresh it less often than live telemetry.
        if service_snapshot is None or now - service_sampled_at >= 30:
            service_snapshot = await service_collector.collect()
            service_sampled_at = now
        values = asdict(snapshot)
        values["processes"] = [asdict(process) for process in processes.processes]
        cpu_readings = [
            reading.value if reading.unit == "C" else (reading.value - 32) * 5 / 9
            for reading in sensors.readings
            if any(hint in reading.label.lower() for hint in ("cpu", "package", "core"))
        ]
        values["cpu"]["temperature_celsius"] = max(cpu_readings) if cpu_readings else None
        metric_values = metrics_from_snapshot(
            snapshot,
            processes,
            values["cpu"]["temperature_celsius"],
            service_snapshot,
        )
        alert_values = {
            "cpu.utilization_percent": metric_values["cpu.utilization_percent"],
            "memory.used_percent": (
                100 - metric_values["memory.available_percent"]
                if metric_values["memory.available_percent"] is not None
                else None
            ),
            "disk.max_use_percent": metric_values["disk.max_use_percent"],
            "cpu.temperature_celsius": metric_values["cpu.temperature_celsius"],
            "service.failed_count": metric_values["service.failed_count"],
        }
        if monitoring.enabled:
            alert_engine.evaluate(alert_values)
        for metric, value in metric_values.items():
            if value is not None:
                history.record(metric, value)
        values["alerts"] = (
            [
                {
                    "name": rule.name,
                    "severity": alert_engine.state(rule.name).name,
                    "metric": rule.metric,
                }
                for rule in alert_engine.rules
                if alert_engine.state(rule.name) in (Severity.WARNING, Severity.CRITICAL)
            ]
            if monitoring.enabled
            else []
        )
        values["diagnostics"] = [
            {
                "rule_name": finding.rule_name,
                "severity": finding.severity.name,
                "evidence": finding.evidence,
                "recommendation": finding.recommendation,
            }
            for finding in diagnosis_engine.diagnose(
                snapshot,
                processes,
                values["cpu"]["temperature_celsius"],
                service_snapshot,
            )
            if finding.severity is not Severity.NORMAL
        ]
        values["history"] = {
            metric: [sample.value for sample in history.samples(metric)][-20:]
            for metric in ("cpu.utilization_percent", "memory.available_percent")
        }
        if processes.error:
            values["process_error"] = processes.error
        if sensors.error:
            values["sensor_error"] = sensors.error
        if service_snapshot.error:
            values["service_error"] = service_snapshot.error
        return values

    async def watch() -> None:
        try:
            await run_dashboard(collect, server, refresh)
        finally:
            await executor.close()

    try:
        asyncio.run(watch())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except SSHConnectionError as error:
        console.print(f"[error]SSH monitoring failed: {error}[/]")
        raise typer.Exit(code=1) from error


@app.command("monitor-all")
def monitor_all(
    ctx: typer.Context,
    interval: Annotated[
        float | None,
        typer.Option("--interval", min=0.1, help="Refresh interval in seconds."),
    ] = None,
) -> None:
    """Monitor all configured servers concurrently with bounded parallelism."""
    settings = _load_settings(ctx)
    if not settings.servers:
        console.print("[warning]No servers configured.[/]")
        raise typer.Exit(code=2)
    refresh = interval if interval is not None else settings.general.refresh_interval
    states = {}
    for alias, profile in settings.servers.items():
        executor = _executor(profile, settings)
        states[alias] = (profile, executor, SystemCollector(executor))

    async def watch() -> None:
        semaphore = asyncio.Semaphore(5)

        async def sample(alias: str, collector: SystemCollector):
            async with semaphore:
                try:
                    return alias, await collector.collect(), None
                except SSHConnectionError as error:
                    return alias, None, str(error)

        try:
            with Live(console=console, refresh_per_second=4, screen=True) as live:
                while True:
                    results = await asyncio.gather(
                        *(sample(alias, state[2]) for alias, state in states.items())
                    )
                    table = Table(title="SERVERSCOPE / FLEET TELEMETRY", expand=True)
                    for column in (
                        "SERVER",
                        "STATUS",
                        "OS",
                        "CPU",
                        "MEMORY",
                        "DISK",
                        "NETWORK RX/TX",
                    ):
                        table.add_column(column)
                    for alias, snapshot, failure in results:
                        if snapshot is None:
                            _add_text_row(
                                table, alias, "OFFLINE", "N/A", "N/A", "N/A", "N/A", failure
                            )
                            continue
                        errors = [
                            section.error
                            for section in (
                                snapshot.system,
                                snapshot.cpu,
                                snapshot.memory,
                                snapshot.disk,
                                snapshot.network,
                            )
                            if section.error
                        ]
                        status = "DEGRADED" if errors else "CONNECTED"
                        memory_percent = None
                        if (
                            snapshot.memory.total_bytes
                            and snapshot.memory.available_bytes is not None
                        ):
                            memory_percent = (
                                snapshot.memory.total_bytes - snapshot.memory.available_bytes
                            ) / snapshot.memory.total_bytes * 100
                        disk_percent = max(
                            (
                                item.use_percent
                                for item in snapshot.disk.filesystems
                                if item.use_percent is not None
                            ),
                            default=None,
                        )
                        rx_rates = [
                            item.rx_bytes_per_second
                            for item in snapshot.network.interfaces
                            if item.rx_bytes_per_second is not None
                        ]
                        tx_rates = [
                            item.tx_bytes_per_second
                            for item in snapshot.network.interfaces
                            if item.tx_bytes_per_second is not None
                        ]
                        _add_text_row(
                            table,
                            alias,
                            status,
                            snapshot.system.pretty_name or "N/A",
                            f"{snapshot.cpu.usage_percent:.1f}%"
                            if snapshot.cpu.usage_percent is not None
                            else "N/A",
                            f"{memory_percent:.1f}%"
                            if memory_percent is not None
                            else "N/A",
                            f"{disk_percent:.1f}%"
                            if disk_percent is not None
                            else "N/A",
                            f"{_rate_text(sum(rx_rates) if rx_rates else None)} / "
                            f"{_rate_text(sum(tx_rates) if tx_rates else None)}",
                        )
                    live.update(table, refresh=True)
                    await asyncio.sleep(refresh)
        finally:
            await asyncio.gather(
                *(executor.close() for _, executor, _ in states.values()),
                return_exceptions=True,
            )

    try:
        asyncio.run(watch())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass


@process_app.command("list")
def list_processes(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    sort: Annotated[str, typer.Option("--sort", help="Sort by cpu, memory, pid, or name.")] = "cpu",
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 50,
) -> None:
    """List processes sorted by CPU or memory consumption."""
    if sort not in {"cpu", "memory", "pid", "name"}:
        console.print("[error]Sort must be cpu, memory, pid, or name.[/]")
        raise typer.Exit(code=2)
    profile = _profile(ctx, server)
    try:
        snapshot = _run_remote(
            ctx, profile, lambda executor: ProcessCollector(executor).collect(limit, sort)
        )
    except SSHConnectionError as error:
        console.print(f"[error]Process collection failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if snapshot.error:
        console.print(f"[error]{safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"PROCESSES ON {server}", box=box.SIMPLE, expand=True)
    for column in (
        "PID",
        "NAME",
        "USER",
        "STATE",
        "CPU %",
        "MEM %",
        "RSS KB",
        "ELAPSED",
        "COMMAND",
    ):
        table.add_column(column, justify="right" if column in {"PID", "CPU %", "MEM %"} else "left")
    for item in snapshot.processes:
        _add_text_row(
            table,
            item.pid,
            item.name,
            item.user,
            item.state,
            f"{item.cpu_percent:.1f}",
            f"{item.memory_percent:.1f}",
            item.rss_kb if item.rss_kb is not None else "N/A",
            item.elapsed or "N/A",
            item.command,
        )
    console.print(table)


@process_app.command("terminate")
def terminate(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    pid: Annotated[int, typer.Argument(min=1, help="Process ID to terminate.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Send SIGTERM to a process after confirmation."""
    profile = _profile(ctx, server)
    try:
        result = _run_remote(
            ctx,
            profile,
            lambda executor: terminate_process(
                executor,
                pid,
                lambda prompt: yes or typer.confirm(prompt),
            ),
        )
    except (SSHConnectionError, ValueError) as error:
        console.print(f"[error]Could not terminate process: {error}[/]")
        raise typer.Exit(code=1) from error
    if not result.confirmed:
        console.print("[warning]Process termination cancelled.[/]")
        return
    if not result.success:
        console.print(f"[error]{safe_terminal_text(result.stderr)}[/]")
        raise typer.Exit(code=result.exit_status or 1)
    console.print(f"[success]Sent SIGTERM to PID {pid}.[/]")


@service_app.command("list")
def list_services(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
) -> None:
    """List running and failed systemd services."""
    profile = _profile(ctx, server)
    try:
        snapshot = _run_remote(ctx, profile, lambda executor: ServiceCollector(executor).collect())
    except SSHConnectionError as error:
        console.print(f"[error]Service collection failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if snapshot.error:
        console.print(f"[warning]{safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"SYSTEMD SERVICES ON {server}", box=box.ROUNDED)
    table.add_column("UNIT", style="accent")
    table.add_column("LOAD")
    table.add_column("ACTIVE")
    table.add_column("SUB")
    table.add_column("DESCRIPTION")
    for item in snapshot.services:
        _add_text_row(
            table,
            item.name,
            item.load_state,
            item.active_state,
            item.sub_state,
            item.description,
        )
    console.print(table)


def _service_operation(
    ctx: typer.Context,
    server: str,
    service_name: str,
    action: str,
    yes: bool,
) -> None:
    profile = _profile(ctx, server)
    operation = {
        "start": start_service,
        "stop": stop_service,
        "restart": restart_service,
    }[action]
    try:
        result = _run_remote(
            ctx,
            profile,
            lambda executor: operation(
                executor,
                service_name,
                lambda prompt: yes or typer.confirm(prompt),
            ),
        )
    except (SSHConnectionError, ValueError) as error:
        console.print(f"[error]Service {action} failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if not result.confirmed:
        console.print(f"[warning]Service {action} cancelled.[/]")
    elif result.success:
        console.print(f"[success]Service {service_name} {action} completed.[/]")
    else:
        console.print(f"[error]{safe_terminal_text(result.stderr)}[/]")
        raise typer.Exit(code=result.exit_status or 1)


@service_app.command("start")
def start(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    service_name: Annotated[str, typer.Argument(help="systemd unit name.")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Start a systemd service after confirmation."""
    _service_operation(ctx, server, service_name, "start", yes)


@service_app.command("stop")
def stop(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    service_name: Annotated[str, typer.Argument(help="systemd unit name.")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Stop a systemd service after confirmation."""
    _service_operation(ctx, server, service_name, "stop", yes)


@service_app.command("restart")
def restart(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    service_name: Annotated[str, typer.Argument(help="systemd unit name.")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Restart a systemd service after confirmation."""
    _service_operation(ctx, server, service_name, "restart", yes)


@docker_app.command("ps")
def docker_ps(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
) -> None:
    """List Docker containers."""
    profile = _profile(ctx, server)
    try:
        snapshot = _run_remote(
            ctx, profile, lambda executor: DockerInventoryCollector(executor).collect()
        )
    except SSHConnectionError as error:
        console.print(f"[error]Docker query failed: {error}[/]")
        raise typer.Exit(code=1) from error
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"DOCKER CONTAINERS ON {server}", box=box.SIMPLE)
    for heading in ("ID", "NAME", "IMAGE", "STATE", "STATUS", "PORTS"):
        table.add_column(heading)
    for item in snapshot.items:
        _add_text_row(
            table,
            item.container_id,
            item.names or "N/A",
            item.image or "N/A",
            item.state or "N/A",
            item.status or "N/A",
            item.ports or "N/A",
        )
    console.print(table)


@docker_app.command("stats")
def docker_stats(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
) -> None:
    """Show one-shot Docker resource statistics."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(ctx, profile, lambda executor: DockerStatsCollector(executor).collect())
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"DOCKER RESOURCE STATS ON {server}", box=box.SIMPLE)
    for heading in ("ID", "NAME", "CPU", "MEMORY", "MEM %", "NETWORK I/O", "BLOCK I/O"):
        table.add_column(heading)
    for item in snapshot.items:
        _add_text_row(
            table,
            item.container_id,
            item.name or "N/A",
            item.cpu_percent or "N/A",
            item.memory_usage or "N/A",
            item.memory_percent or "N/A",
            item.network_io or "N/A",
            item.block_io or "N/A",
        )
    console.print(table)


@docker_app.command("images")
def docker_images(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """List Docker images."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(ctx, profile, lambda executor: DockerImageCollector(executor).collect())
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"DOCKER IMAGES ON {server}", box=box.SIMPLE)
    for heading in ("IMAGE ID", "REPOSITORY", "TAG", "CREATED", "SIZE"):
        table.add_column(heading)
    for item in snapshot.items:
        _add_text_row(table, item.image_id, item.repository, item.tag, item.created, item.size)
    console.print(table)


@docker_app.command("volumes")
def docker_volumes(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """List Docker volumes."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(ctx, profile, lambda executor: DockerVolumeCollector(executor).collect())
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"DOCKER VOLUMES ON {server}", box=box.SIMPLE)
    for heading in ("NAME", "DRIVER", "SCOPE", "MOUNTPOINT"):
        table.add_column(heading)
    for item in snapshot.items:
        _add_text_row(table, item.name, item.driver, item.scope, item.mountpoint)
    console.print(table)


@docker_app.command("networks")
def docker_networks(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """List Docker networks."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(
        ctx, profile, lambda executor: DockerNetworkCollector(executor).collect()
    )
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"DOCKER NETWORKS ON {server}", box=box.SIMPLE)
    for heading in ("ID", "NAME", "DRIVER", "SCOPE"):
        table.add_column(heading)
    for item in snapshot.items:
        _add_text_row(table, item.network_id, item.name, item.driver, item.scope)
    console.print(table)


@docker_app.command("logs")
def docker_logs(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    container_id: Annotated[str, typer.Argument(help="Container ID.")],
    tail: Annotated[int, typer.Option("--tail", min=1, max=10000)] = 100,
) -> None:
    """Show the last lines of a Docker container log."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(
        ctx,
        profile,
        lambda executor: DockerLogCollector(executor).collect(container_id, tail),
    )
    if snapshot.error:
        console.print(f"[warning]{snapshot.status}: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    for line in snapshot.lines:
        console.print(Text(safe_terminal_text(line)))


@network_app.command("interfaces")
def network_interfaces(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
) -> None:
    """Show interface addresses, link state, and traffic counters."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(ctx, profile, lambda executor: NetworkCollector(executor).collect())
    if snapshot.error:
        console.print(f"[error]{safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"NETWORK INTERFACES ON {server}", box=box.SIMPLE)
    for heading in (
        "NAME",
        "STATE",
        "ADDRESS",
        "MAC",
        "RX RATE",
        "RX TOTAL",
        "TX RATE",
        "TX TOTAL",
    ):
        table.add_column(heading)
    for item in snapshot.interfaces:
        _add_text_row(
            table,
            item.name,
            item.state or "N/A",
            ", ".join(item.addresses) or "N/A",
            item.mac_address or "N/A",
            _rate_text(item.rx_bytes_per_second),
            item.rx_bytes if item.rx_bytes is not None else "N/A",
            _rate_text(item.tx_bytes_per_second),
            item.tx_bytes if item.tx_bytes is not None else "N/A",
        )
    console.print(table)


def _rate_text(value: float | None) -> str:
    if value is None:
        return "N/A"
    amount = value
    for unit in ("B/s", "KiB/s", "MiB/s", "GiB/s"):
        if amount < 1024 or unit == "GiB/s":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return "N/A"


@network_app.command("ports")
def network_ports(ctx: typer.Context, server: Annotated[str, typer.Argument()]) -> None:
    """Show listening TCP/UDP ports and socket state."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(ctx, profile, lambda executor: PortCollector(executor).collect())
    if snapshot.error:
        console.print(f"[warning]Port query unavailable: {safe_terminal_text(snapshot.error)}[/]")
        raise typer.Exit(code=1)
    table = Table(title=f"SOCKETS ON {server}", box=box.SIMPLE)
    for heading in ("PROTOCOL", "STATE", "LOCAL", "PEER", "PROCESS"):
        table.add_column(heading)
    for item in snapshot.ports:
        _add_text_row(
            table,
            item.protocol,
            item.state,
            item.local_address,
            item.peer_address,
            item.process or "N/A",
        )
    console.print(table)


@network_app.command("diagnostics")
def network_diagnostics(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
) -> None:
    """Inspect routes and configured DNS servers."""
    profile = _profile(ctx, server)
    snapshot = _run_remote(
        ctx, profile, lambda executor: NetworkDiagnosticCollector(executor).collect()
    )
    if snapshot.error:
        console.print(
            f"[warning]Network diagnostics unavailable: {safe_terminal_text(snapshot.error)}[/]"
        )
        raise typer.Exit(code=1)
    table = Table(title=f"NETWORK DIAGNOSTICS ON {server}", box=box.SIMPLE)
    table.add_column("TYPE", style="accent")
    table.add_column("DETAIL")
    for route in snapshot.routes:
        _add_text_row(table, "Route", route)
    for dns_server in snapshot.dns_servers:
        _add_text_row(table, "DNS", dns_server)
    console.print(table)


@app.command()
def diagnose(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    sample_window: Annotated[
        float,
        typer.Option("--sample-window", min=0.1, help="Seconds between counter samples."),
    ] = 1.0,
) -> None:
    """Analyze related CPU, memory, disk, process, and sensor signals."""
    profile = _profile(ctx, server)
    try:
        snapshot, processes, temperature, services = _run_remote(
            ctx,
            profile,
            lambda executor: _diagnostic_collection(executor, sample_window),
        )
    except (SSHConnectionError, ValueError) as error:
        console.print(f"[error]Diagnosis failed: {error}[/]")
        raise typer.Exit(code=1) from error
    findings = DiagnosisEngine().diagnose(snapshot, processes, temperature, services)
    table = Table(title=f"CORRELATED DIAGNOSTICS ON {server}", box=box.ROUNDED)
    table.add_column("SEVERITY")
    table.add_column("FINDING", style="accent")
    table.add_column("EVIDENCE")
    table.add_column("RECOMMENDATION")
    for finding in findings:
        style = (
            "error"
            if finding.severity is Severity.CRITICAL
            else "warning"
            if finding.severity is Severity.WARNING
            else "muted"
        )
        table.add_row(
            Text(finding.severity.name, style=style),
            Text(safe_terminal_text(finding.rule_name)),
            Text(safe_terminal_text(" ".join(finding.evidence))),
            Text(safe_terminal_text(finding.recommendation)),
        )
    console.print(table)


@app.command()
def history(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument()],
    metric: Annotated[
        str | None,
        typer.Option("--metric", help="Metric name to show; omit to show all recent metrics."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 20,
) -> None:
    """Show bounded, locally persisted performance history."""
    settings = _load_settings(ctx)
    path = _history_path(server, settings)
    if not path.exists():
        console.print("[muted]No history has been recorded for this server yet.[/]")
        return
    try:
        history_store = MetricHistory(
            samples_per_metric=settings.monitoring.history_limit,
            max_metrics=16,
            path=path,
        )
    except (OSError, ValueError) as error:
        console.print(f"[error]Could not read metric history: {error}[/]")
        raise typer.Exit(code=1) from error
    names = (
        (metric,)
        if metric is not None
        else (
            "cpu.utilization_percent",
            "cpu.iowait_percent",
            "cpu.temperature_celsius",
            "memory.available_percent",
            "memory.swap_used_percent",
            "disk.max_use_percent",
            "disk.io_in_progress",
            "network.down_interfaces",
            "process.top_cpu_percent",
        )
    )
    table = Table(title=f"RECENT METRICS / {server}", box=box.SIMPLE)
    table.add_column("TIME")
    table.add_column("METRIC", style="accent")
    table.add_column("VALUE", justify="right")
    shown = 0
    for metric_name in names:
        for sample in history_store.samples(metric_name)[-limit:]:
            _add_text_row(
                table,
                sample.timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                sample.metric,
                f"{sample.value:.2f}",
            )
            shown += 1
    if shown == 0:
        console.print("[muted]No samples are available for the selected metric.[/]")
        return
    console.print(table)


async def _diagnostic_collection(executor, sample_window: float):
    collector = SystemCollector(executor)
    process_collector = ProcessCollector(executor, limit=30)
    sensor_collector = SensorCollector(executor)
    service_collector = ServiceCollector(executor)
    await collector.collect()
    await asyncio.sleep(sample_window)
    snapshot, processes, sensors, services = await asyncio.gather(
        collector.collect(),
        process_collector.collect(limit=30, sort_by="cpu"),
        sensor_collector.collect(),
        service_collector.collect(),
    )
    temperatures = [
        reading.value if reading.unit == "C" else (reading.value - 32) * 5 / 9
        for reading in sensors.readings
        if any(hint in reading.label.lower() for hint in ("cpu", "package", "core"))
    ]
    return snapshot, processes, max(temperatures) if temperatures else None, services


@action_app.command("list")
def list_actions(ctx: typer.Context) -> None:
    """List built-in and configured quick actions."""
    try:
        registry = _action_registry(ctx)
    except ActionConfigError as error:
        console.print(f"[error]{error}[/]")
        raise typer.Exit(code=2) from error
    table = Table(title="QUICK ACTIONS", box=box.ROUNDED)
    table.add_column("ID", style="accent")
    table.add_column("NAME")
    table.add_column("DESCRIPTION")
    table.add_column("CONFIRM")
    for action in registry.list():
        _add_text_row(
            table,
            action.id,
            action.name,
            action.description,
            "Required" if action.requires_confirmation else "No",
        )
    console.print(table)


@action_app.command("run")
def run_action(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Configured server alias.")],
    action_id: Annotated[str, typer.Argument(help="Quick action identifier.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
) -> None:
    """Run a configured quick action on a remote server."""
    profile = _profile(ctx, server)
    try:
        registry = _action_registry(ctx)
        result = _run_remote(
            ctx,
            profile,
            lambda executor: registry.run(
                executor,
                action_id,
                confirmation=lambda action: (
                    yes or typer.confirm(f"{action.name}: execute '{action.command}' on {server}?")
                ),
            ),
        )
    except ActionError as error:
        console.print(f"[error]{error}[/]")
        raise typer.Exit(code=1) from error
    except SSHConnectionError as error:
        console.print(f"[error]Action failed over SSH: {error}[/]")
        raise typer.Exit(code=1) from error
    if result.stdout:
        console.print(Text(safe_terminal_text(result.stdout)))
    if result.stderr:
        console.print(Text(safe_terminal_text(result.stderr), style="error"))
    console.print(f"[muted]exit={result.exit_status}[/]")
    if result.exit_status:
        raise typer.Exit(code=result.exit_status)


_MINECRAFT_PLAYER_RE = re.compile(r"[A-Za-z0-9_]{3,16}\Z")


def _minecraft_rcon_password(ctx: typer.Context) -> str | None:
    minecraft = _load_settings(ctx).minecraft
    env_name = minecraft.rcon_password_env
    if env_name is None or not env_name.strip():
        console.print(
            "[error]Minecraft RCON password environment variable is not configured. "
            "Set [minecraft] rcon_password_env in the ServerScope configuration.[/] "
        )
        return None
    env_name = env_name.strip()
    password = os.environ.get(env_name)
    if not password:
        console.print(
            f"[error]Environment variable '{safe_terminal_text(env_name)}' is unset or empty. "
            f"Set it to the Minecraft server RCON password, then retry.[/] "
        )
        return None
    return password


def _validate_minecraft_player(name: str) -> str | None:
    if not _MINECRAFT_PLAYER_RE.fullmatch(name):
        console.print(
            "[error]Invalid Minecraft player name. "
            "Use 3-16 ASCII letters, digits, or underscores.[/] "
        )
        return None
    return name


def _print_minecraft_rcon_error(error: Exception) -> None:
    if isinstance(error, MinecraftRCONAuthenticationError):
        console.print(
            "[error]Minecraft RCON authentication failed. "
            "Check the configured password.[/] "
        )
    elif isinstance(error, MinecraftRCONTimeoutError):
        console.print("[error]Minecraft RCON command timed out.[/] ")
    elif isinstance(error, MinecraftRCONUnreachableError):
        console.print("[error]Cannot reach the Minecraft RCON server.[/] ")
    elif isinstance(error, MinecraftRCONMalformedPacketError):
        console.print("[error]Malformed Minecraft RCON response.[/] ")
    elif isinstance(error, MinecraftRCONError):
        console.print("[error]Minecraft RCON operation failed.[/] ")
    else:
        console.print("[error]Minecraft RCON operation failed.[/] ")
    raise typer.Exit(code=1) from error


async def _execute_minecraft_rcon(
    host: str,
    port: int,
    password: str,
    timeout: float,
    command: str,
) -> str:
    client = MinecraftRCONClient(
        host,
        port=port,
        password=password,
        timeout=timeout,
    )
    try:
        await client.connect()
        return await client.execute(command)
    finally:
        await client.close()


def _run_minecraft_rcon(ctx: typer.Context, command: str) -> str | None:
    settings = _load_settings(ctx)
    minecraft = settings.minecraft
    if not minecraft.host:
        console.print(
            "[error]Minecraft host is not configured. "
            "Set [minecraft] host in the ServerScope configuration.[/] "
        )
        raise typer.Exit(code=2)
    password = _minecraft_rcon_password(ctx)
    if password is None:
        raise typer.Exit(code=2)
    try:
        return asyncio.run(
            _execute_minecraft_rcon(
                minecraft.host,
                minecraft.rcon_port,
                password,
                minecraft.timeout,
                command,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise typer.Exit(code=0)
    except (MinecraftRCONError, ValueError) as error:
        _print_minecraft_rcon_error(error)
    return None


@minecraft_app.command("command")
def minecraft_command(ctx: typer.Context, command: str) -> None:
    """Run one server command through authenticated RCON."""
    if not command or not command.strip():
        console.print("[error]Minecraft RCON command must not be blank.[/] ")
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, command.strip())
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("console")
def minecraft_console(ctx: typer.Context) -> None:
    """Run an interactive RCON console; enter quit, q, or 0 to exit."""
    settings = _load_settings(ctx)
    minecraft = settings.minecraft
    if not minecraft.host:
        console.print(
            "[error]Minecraft host is not configured. "
            "Set [minecraft] host in the ServerScope configuration.[/] "
        )
        raise typer.Exit(code=2)
    password = _minecraft_rcon_password(ctx)
    if password is None:
        raise typer.Exit(code=2)

    async def run_console() -> None:
        client = MinecraftRCONClient(
            minecraft.host,
            port=minecraft.rcon_port,
            password=password,
            timeout=minecraft.timeout,
        )
        try:
            await client.connect()
            while True:
                try:
                    command = Prompt.ask("minecraft>")
                except (KeyboardInterrupt, EOFError):
                    console.print("[muted]Console closed.[/] ")
                    return
                command = command.strip()
                if command.lower() in {"quit", "q", "0"}:
                    console.print("[muted]Console closed.[/] ")
                    return
                if not command:
                    continue
                response = await client.execute(command)
                if response:
                    console.print(Text(safe_terminal_text(response)))
        finally:
            await client.close()

    try:
        asyncio.run(run_console())
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.print("[muted]Console closed.[/] ")
    except (MinecraftRCONError, ValueError) as error:
        _print_minecraft_rcon_error(error)


@minecraft_app.command("kick")
def minecraft_kick(
    ctx: typer.Context,
    name: str,
    reason: Annotated[str | None, typer.Argument(help="Optional kick reason.")] = None,
) -> None:
    """Kick a player."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    if reason is not None:
        reason = reason.strip()
        if not reason or any(ord(character) < 0x20 for character in reason):
            console.print("[error]Kick reason must not be blank or contain control characters.[/] ")
            raise typer.Exit(code=2)
    command = f"kick {name}" + (f" {reason}" if reason else "")
    response = _run_minecraft_rcon(ctx, command)
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("ban")
def minecraft_ban(ctx: typer.Context, name: str) -> None:
    """Ban a player."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"ban {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("unban")
@minecraft_app.command("pardon")
def minecraft_unban(ctx: typer.Context, name: str) -> None:
    """Remove a player's ban."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"pardon {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("op")
def minecraft_op(ctx: typer.Context, name: str) -> None:
    """Grant operator status."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"op {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("deop")
def minecraft_deop(ctx: typer.Context, name: str) -> None:
    """Remove operator status."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"deop {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_whitelist_app.command("add")
def minecraft_whitelist_add(ctx: typer.Context, name: str) -> None:
    """Add a player to the whitelist."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"whitelist add {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_whitelist_app.command("remove")
def minecraft_whitelist_remove(ctx: typer.Context, name: str) -> None:
    """Remove a player from the whitelist."""
    name = _validate_minecraft_player(name) or ""
    if not name:
        raise typer.Exit(code=2)
    response = _run_minecraft_rcon(ctx, f"whitelist remove {name}")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_whitelist_app.command("list")
def minecraft_whitelist_list(ctx: typer.Context) -> None:
    """List whitelisted players."""
    response = _run_minecraft_rcon(ctx, "whitelist list")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("save-all")
def minecraft_save_all(ctx: typer.Context) -> None:
    """Save all Minecraft worlds."""
    response = _run_minecraft_rcon(ctx, "save-all")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("stop")
def minecraft_stop(
    ctx: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Stop the Minecraft server after confirmation."""
    if not yes and not typer.confirm("Stop the configured Minecraft server?"):
        console.print("[muted]Minecraft server stop cancelled.[/] ")
        raise typer.Exit(code=0)
    response = _run_minecraft_rcon(ctx, "stop")
    if response:
        console.print(Text(safe_terminal_text(response)))


@minecraft_app.command("status")
def minecraft_status(ctx: typer.Context) -> None:
    """Show configured Minecraft Java Edition server status."""
    settings = _load_settings(ctx)
    minecraft = settings.minecraft
    if not minecraft.host:
        console.print(
            "[error]Minecraft host is not configured. "
            "Set [minecraft] host in the ServerScope configuration.[/]"
        )
        raise typer.Exit(code=2)

    try:
        status = asyncio.run(
            query_minecraft_status(
                minecraft.host,
                minecraft.status_port,
                minecraft.timeout,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        return
    except MinecraftTimeoutError as error:
        console.print(f"[error]Minecraft status query timed out: {error}[/]")
        raise typer.Exit(code=1) from error
    except MinecraftUnreachableError as error:
        console.print(f"[error]Cannot reach Minecraft server: {error}[/]")
        raise typer.Exit(code=1) from error
    except MinecraftMalformedPayloadError as error:
        console.print(f"[error]Malformed Minecraft status response: {error}[/]")
        raise typer.Exit(code=1) from error
    except ValueError as error:
        console.print(f"[error]Invalid Minecraft status configuration: {error}[/]")
        raise typer.Exit(code=1) from error

    table = Table(title=f"MINECRAFT STATUS / {minecraft.host}", box=box.ROUNDED)
    table.add_column("PLAYERS", style="accent")
    table.add_column("VALUE")
    table.add_row("Online", str(status.online))
    table.add_row("Maximum", str(status.max))
    if status.players:
        table.add_row("Sample", ", ".join(safe_terminal_text(name) for name in status.players))
    console.print(table)


def _render_main_dashboard(ctx: typer.Context) -> None:
    settings = _load_settings(ctx)
    preferred = settings.general.default_server
    if preferred in settings.servers:
        primary_ssh = settings.servers[preferred]
    elif settings.servers:
        primary_ssh = min(settings.servers.values(), key=lambda item: item.alias.casefold())
    else:
        primary_ssh = None

    overview = Table(title="PRIMARY SERVERS", box=box.ROUNDED)
    overview.add_column("SERVICE", style="accent")
    overview.add_column("PRIMARY")
    overview.add_column("OVERVIEW")
    if primary_ssh is None:
        ssh_name = "Not configured"
        ssh_details = "Add a server profile to get started"
    else:
        ssh_name = primary_ssh.alias
        ssh_details = f"{primary_ssh.host}:{primary_ssh.port} | {len(settings.servers)} profile(s)"
    overview.add_row("SSH", ssh_name, ssh_details)

    minecraft = settings.minecraft
    if minecraft.host:
        minecraft_name = f"{minecraft.host}:{minecraft.status_port}"
        minecraft_details = "Configured; live status on request"
    else:
        minecraft_name = "Not configured"
        minecraft_details = "Set [minecraft].host to add a Minecraft server"
    overview.add_row("Minecraft", minecraft_name, minecraft_details)
    console.print(overview)

    config_path = ctx.obj.get("config_file") or default_config_path()
    console.print(f"[muted]Configuration: {safe_terminal_text(str(config_path))}[/]")


def interactive_menu(ctx: typer.Context) -> None:
    """Run the keyboard-oriented top-level menu when no subcommand is supplied."""
    choices = {
        "1": "Live dashboard",
        "2": "Server list",
        "3": "Add server",
        "4": "System information",
        "5": "Process list",
        "6": "Network interfaces",
        "7": "Systemd services",
        "8": "Docker containers",
        "9": "Quick actions",
        "10": "Interactive SSH terminal",
        "11": "Correlated diagnosis",
        "12": "Settings",
        "13": "Performance history",
        "14": "Remote command",
        "15": "Minecraft server status",
        "16": "Minecraft RCON console",
        "17": "Minecraft command",
        "0": "Exit",
        "q": "Exit",
    }
    categories = {
        "MONITORING": ("1", "11", "13"),
        "SSH SERVERS": ("2", "3", "4", "10", "14"),
        "SYSTEM TOOLS": ("5", "6", "7", "8", "9", "12"),
        "MINECRAFT": ("15", "16", "17"),
        "EXIT": ("0", "q"),
    }
    while True:
        try:
            console.print()
            _render_main_dashboard(ctx)
            menu = Table(title="SERVERSCOPE / MAIN MENU", box=box.DOUBLE)
            menu.add_column("CATEGORY", style="muted")
            menu.add_column("KEY", style="accent", justify="right")
            menu.add_column("DESTINATION")
            for category, keys in categories.items():
                for key in keys:
                    menu.add_row(category, key, choices[key])
            console.print(menu)
            choice = Prompt.ask("Select", choices=list(choices), default="1")
            if choice in {"0", "q"}:
                return
            if choice == "15":
                minecraft_status(ctx)
                continue
            if choice == "16":
                minecraft_console(ctx)
                continue
            if choice == "17":
                minecraft_command(ctx, Prompt.ask("Minecraft command"))
                continue
            if choice == "2":
                list_servers(ctx)
                continue
            if choice == "3":
                add_server(
                    ctx,
                    alias=Prompt.ask("Alias"),
                    host=Prompt.ask("Host or IP"),
                    user=Prompt.ask("SSH user"),
                    port=Prompt.ask("SSH port", default="22"),
                    auth_method=Prompt.ask(
                        "Authentication", choices=("key", "agent", "password"), default="key"
                    ),
                    key_path=None,
                )
                continue
            if choice == "12":
                settings = _load_settings(ctx)
                table = Table(title="LOCAL SETTINGS", box=box.ROUNDED)
                table.add_column("SECTION", style="accent")
                table.add_column("VALUE")
                _add_text_row(
                    table,
                    "Refresh interval",
                    f"{settings.general.refresh_interval:g}s",
                )
                _add_text_row(table, "Theme", settings.general.theme)
                _add_text_row(table, "Servers", len(settings.servers))
                _add_text_row(table, "SSH command timeout", f"{settings.ssh.command_timeout:g}s")
                console.print(table)
                continue

            settings = _load_settings(ctx)
            if not settings.servers:
                console.print("[warning]Add a server profile before using remote features.[/]")
                continue
            server = Prompt.ask(
                "Server",
                choices=sorted(settings.servers),
                default=settings.general.default_server
                if settings.general.default_server in settings.servers
                else sorted(settings.servers)[0],
            )
            if choice == "1":
                monitor(ctx, server, None)
            elif choice == "4":
                info(ctx, server, None)
            elif choice == "5":
                list_processes(ctx, server, "cpu", 50)
            elif choice == "6":
                network_interfaces(ctx, server)
            elif choice == "7":
                list_services(ctx, server)
            elif choice == "8":
                docker_ps(ctx, server)
            elif choice == "9":
                registry = _action_registry(ctx)
                actions = [item.id for item in registry.list()]
                action_id = Prompt.ask("Action", choices=actions)
                run_action(ctx, server, action_id, False)
            elif choice == "10":
                shell(ctx, server)
            elif choice == "11":
                diagnose(ctx, server, 1.0)
            elif choice == "13":
                history(ctx, server, None, 20)
            elif choice == "14":
                exec(
                    ctx,
                    server,
                    Prompt.ask("Remote command"),
                    False,
                )
        except typer.Abort:
            console.print("[muted]Operation cancelled.[/]")
        except KeyboardInterrupt:
            console.print("\n[muted]Exit requested. Goodbye.[/] ")
            return
        except EOFError:
            console.print("\n[muted]Input closed. Goodbye.[/] ")
            return
