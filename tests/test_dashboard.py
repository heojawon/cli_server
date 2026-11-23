from rich.console import Console

from serverscope.ui.dashboard import render_dashboard
from serverscope.ui.theme import THEME


def test_dashboard_renders_real_metrics_and_unavailable_values() -> None:
    dashboard = render_dashboard(
        {
            "system": {"pretty_name": "Example Linux", "kernel_release": "6.8"},
            "cpu": {"model_name": "Example CPU", "logical_cpus": 8, "mhz": 2400.0},
            "memory": {
                "total_bytes": 1024**3,
                "available_bytes": 512 * 1024**2,
                "swap_total_bytes": 512 * 1024**2,
                "swap_free_bytes": 256 * 1024**2,
            },
            "disk": {
                "filesystems": [
                    {
                        "size_bytes": 1024**3,
                        "used_bytes": 256 * 1024**2,
                        "available_bytes": 768 * 1024**2,
                    }
                ]
            },
            "network": {"interfaces": [{"rx_bytes": 2048, "tx_bytes": 4096}]},
            "processes": [{"pid": 7, "name": "worker", "cpu_percent": 5.2}],
        },
        host="node-a",
        interval=2,
    )
    console = Console(record=True, width=160, theme=THEME)
    console.print(dashboard)

    rendered = console.export_text()
    assert "node-a" in rendered
    assert "Example CPU" in rendered
    assert "Example Linux" in rendered
    assert "50.0%" in rendered
    assert "1.0 GiB" in rendered
    assert "worker" in rendered
    assert "N/A" in rendered
