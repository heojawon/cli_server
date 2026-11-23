from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress import ProgressBar
from rich.table import Table
from rich.text import Text

from serverscope.ui.theme import THEME
from serverscope.utils.formatting import safe_terminal_text


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "__dict__"):
        return vars(value)
    return {}


def _display(value: Any, suffix: str = "") -> str:
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.1f}{suffix}"
    return f"{value}{suffix}"


def _bytes(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "N/A"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(amount) < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return "N/A"


def _rate(value: Any) -> str:
    result = _bytes(value)
    return f"{result}/s" if result != "N/A" else result


def _uptime(value: Any) -> str:
    if not isinstance(value, (int, float)) or value < 0:
        return "N/A"
    days, seconds = divmod(int(value), 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, _ = divmod(seconds, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def _bar(value: Any) -> ProgressBar | Text:
    if not isinstance(value, (int, float)):
        return Text("N/A", style="muted")
    return ProgressBar(total=100, completed=max(0, min(100, float(value))))


def _sparkline(values: Any) -> Text:
    if not isinstance(values, (tuple, list)) or len(values) < 2:
        return Text("N/A", style="muted")
    valid_values = [value for value in values if isinstance(value, (int, float))]
    if len(valid_values) < 2:
        return Text("N/A", style="muted")
    glyphs = "▁▂▃▄▅▆▇█"
    values = [
        glyphs[max(0, min(len(glyphs) - 1, round(float(value) / 100 * (len(glyphs) - 1))))]
        for value in valid_values
    ]
    return Text("".join(values), style="cyan")


def _panel(title: str, values: Mapping[str, Any]) -> Panel:
    table = Table.grid(padding=(0, 1))
    table.add_column(style="muted")
    table.add_column(justify="right")
    for label, value in values.items():
        renderable = (
            Text(safe_terminal_text(value))
            if isinstance(value, (str, int, float))
            else value
        )
        table.add_row(label, renderable)
    return Panel(table, title=f"[accent]{title}[/]", border_style="bright_blue", box=box.ROUNDED)


def render_dashboard(snapshot: Any, host: str, interval: float) -> Layout:
    data = _mapping(snapshot)
    system = _mapping(data.get("system"))
    cpu = _mapping(data.get("cpu"))
    memory = _mapping(data.get("memory"))
    disk = _mapping(data.get("disk"))
    network = _mapping(data.get("network"))
    history = _mapping(data.get("history"))
    processes = data.get("processes") or []
    filesystems = disk.get("filesystems") or []
    interfaces = network.get("interfaces") or []

    memory_total = memory.get("total_bytes")
    memory_available = memory.get("available_bytes")
    memory_used = (
        memory_total - memory_available
        if isinstance(memory_total, int) and isinstance(memory_available, int)
        else None
    )
    memory_percent = (
        memory_used / memory_total * 100 if isinstance(memory_used, int) and memory_total else None
    )
    disk_values = [_mapping(filesystem) for filesystem in filesystems]
    disk_total = sum(
        item["size_bytes"] for item in disk_values if isinstance(item.get("size_bytes"), int)
    )
    disk_used = sum(
        item["used_bytes"] for item in disk_values if isinstance(item.get("used_bytes"), int)
    )
    disk_available = sum(
        item["available_bytes"]
        for item in disk_values
        if isinstance(item.get("available_bytes"), int)
    )
    disk_percent = disk_used / disk_total * 100 if disk_total else None
    interface_values = [_mapping(interface) for interface in interfaces]
    rx_bytes = sum(item.get("rx_bytes", 0) or 0 for item in interface_values)
    tx_bytes = sum(item.get("tx_bytes", 0) or 0 for item in interface_values)
    rx_rate_values = [
        item["rx_bytes_per_second"]
        for item in interface_values
        if isinstance(item.get("rx_bytes_per_second"), (int, float))
    ]
    tx_rate_values = [
        item["tx_bytes_per_second"]
        for item in interface_values
        if isinstance(item.get("tx_bytes_per_second"), (int, float))
    ]

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="metrics", ratio=1),
        Layout(name="processes", size=8),
        Layout(name="footer", size=2),
    )
    if Console().size.width < 120:
        layout["metrics"].split_column(
            Layout(name="overview"),
            Layout(name="io"),
        )
        layout["metrics"]["overview"].split_row(
            Layout(name="system"),
            Layout(name="cpu"),
            Layout(name="memory"),
        )
        layout["metrics"]["io"].split_row(
            Layout(name="storage"),
            Layout(name="network"),
        )
    else:
        layout["metrics"].split_row(
            Layout(name="system"),
            Layout(name="cpu"),
            Layout(name="memory"),
            Layout(name="storage"),
            Layout(name="network"),
        )

    has_errors = any(
        _mapping(data.get(section)).get("error")
        for section in ("system", "cpu", "memory", "disk", "network")
    ) or bool(    disk.get("io_error")
    or data.get("process_error")
    or data.get("sensor_error")
    or data.get("service_error"))
    status = data.get("status", "DEGRADED" if has_errors else "CONNECTED")
    layout["header"].update(
        Panel(
            Text.assemble(
                ("SERVERSCOPE", "bold cyan"),
                ("  /  LIVE SYSTEM TELEMETRY", "bright_white"),
                (f"     {host}  •  {status}", "green"),
            ),
            box=box.DOUBLE,
            border_style="cyan",
        )
    )
    layout["system"].update(
        _panel(
            "SYSTEM",
            {
                "Hostname": _display(system.get("hostname") or host),
                "OS": _display(system.get("pretty_name") or system.get("os")),
                "Kernel": _display(system.get("kernel_release") or system.get("kernel")),
                "Uptime": _uptime(system.get("uptime_seconds")),
                "Load": _display(
                    "  ".join(f"{value:.2f}" for value in system["load_average"])
                    if system.get("load_average")
                    else None
                ),
            },
        )
    )
    layout["cpu"].update(
        _panel(
            "CPU",
            {
                "Model": _display(cpu.get("model_name") or cpu.get("model")),
                "Usage": _display(cpu.get("usage_percent"), "%"),
                "Load": _bar(cpu.get("usage_percent")),
                "Cores": _display(cpu.get("logical_cpus")),
                "Frequency": _display(cpu.get("mhz"), " MHz"),
                "Temperature": _display(cpu.get("temperature_celsius"), "°C"),
                "Trend": _sparkline(history.get("cpu.utilization_percent")),
            },
        )
    )
    layout["memory"].update(
        _panel(
            "MEMORY",
            {
                "Total": _bytes(memory_total),
                "Used": _bytes(memory_used),
                "Available": _bytes(memory_available),
                "Usage": _display(memory_percent, "%"),
                "Load": _bar(memory_percent),
                "Swap": _bytes(
                    memory.get("swap_total_bytes", 0) - memory.get("swap_free_bytes", 0)
                    if isinstance(memory.get("swap_total_bytes"), int)
                    and isinstance(memory.get("swap_free_bytes"), int)
                    else None
                ),
                "Trend": _sparkline(history.get("memory.available_percent")),
            },
        )
    )
    layout["storage"].update(
        _panel(
            "STORAGE",
            {
                "Filesystems": _display(len(filesystems)),
                "Used": _bytes(disk_used),
                "Available": _bytes(disk_available),
                "Usage": _display(disk_percent, "%"),
                "Load": _bar(disk_percent),
                "Read": _rate(disk.get("read_bytes_per_second")),
                "Write": _rate(disk.get("write_bytes_per_second")),
                "I/O in progress": _display(disk.get("io_in_progress")),
            },
        )
    )
    layout["network"].update(
        _panel(
            "NETWORK",
            {
                "Interfaces": _display(len(interfaces)),
                "RX rate": _rate(sum(rx_rate_values) if rx_rate_values else None),
                "TX rate": _rate(sum(tx_rate_values) if tx_rate_values else None),
                "RX total": _bytes(rx_bytes),
                "TX total": _bytes(tx_bytes),
            },
        )
    )

    table = Table(box=box.SIMPLE, expand=True, header_style="accent")
    table.add_column("PID", justify="right", width=8)
    table.add_column("PROCESS")
    table.add_column("USER", width=14)
    table.add_column("CPU", justify="right", width=8)
    table.add_column("MEMORY", justify="right", width=10)
    for process in list(processes)[:5]:
        row = _mapping(process)
        table.add_row(
            Text(safe_terminal_text(_display(row.get("pid")))),
            Text(safe_terminal_text(_display(row.get("name")))),
            Text(safe_terminal_text(_display(row.get("user")))),
            Text(safe_terminal_text(_display(row.get("cpu_percent"), "%"))),
            Text(safe_terminal_text(_display(row.get("memory_percent"), "%"))),
        )
    if not processes:
        table.add_row("—", "Process details unavailable", "—", "—", "—")
    insight_lines: list[Text] = []
    for alert in list(data.get("alerts") or [])[:3]:
        item = _mapping(alert)
        severity = str(item.get("severity", "UNKNOWN"))
        style = "error" if severity == "CRITICAL" else "warning"
        insight_lines.append(
            Text(
                safe_terminal_text(
                    f"{severity}  {item.get('name', 'alert')}  ({item.get('metric', 'N/A')})"
                ),
                style=style,
            )
        )
    for finding in list(data.get("diagnostics") or [])[:3]:
        item = _mapping(finding)
        severity = str(item.get("severity", "UNKNOWN"))
        evidence = ", ".join(item.get("evidence") or ())
        insight_lines.append(
            Text(
                safe_terminal_text(
                    f"{severity}  {item.get('rule_name', 'diagnostic')}: {evidence}"
                ),
                style="muted" if severity == "UNKNOWN" else "warning",
            )
        )
    if not insight_lines:
        insight_lines.append(Text("No active warnings.", style="success"))
    layout["processes"].update(
        Panel(
            Group(table, *insight_lines),
            title="[accent]PROCESSES & DIAGNOSTICS[/]",
            border_style="bright_blue",
            box=box.ROUNDED,
        )
    )
    layout["footer"].update(
        Panel(
            Text(
                f"REFRESH {interval:g}s    "
                f"UPDATED {datetime.now().astimezone():%H:%M:%S}    Ctrl+C to exit",
                style="muted",
                justify="center",
            ),
            box=box.SQUARE,
            border_style="bright_black",
        )
    )
    return layout


async def run_dashboard(collect: Callable[[], Awaitable[Any]], host: str, interval: float) -> None:
    if interval <= 0:
        raise ValueError("Refresh interval must be greater than zero")
    with Live(console=Console(theme=THEME), refresh_per_second=4, screen=True) as live:
        while True:
            snapshot = await collect()
            live.update(render_dashboard(snapshot, host, interval), refresh=True)
            await asyncio.sleep(interval)
