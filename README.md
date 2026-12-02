# ServerScope

ServerScope is a Python 3.12+ CLI for managing and monitoring multiple Linux
servers over SSH.
It collects information through standard remote commands; no
monitoring agent is installed on managed hosts.

# Requirements

- Python 3.12 or later
- uv 0.9.18 or later
- For the standalone Windows executable build: Windows and uv

# Start

```bash
uv sync --extra dev
uv run serverscope --help
```

To build a standalone Windows command-line executable that does not require
Python on the target machine:

```powershell
.\scripts\build.ps1
.\dist\serverscope.exe --help
```

The executable bundles the default quick actions. Settings and server profiles
remain in the user's configuration directory; optional custom actions can be
provided with `--actions PATH`. PyInstaller builds are platform-specific, so
run the build script on Windows for a Windows executable.

Running `serverscope` with no arguments opens the interactive control-center
dashboard. On first use, ServerScope creates the per-user configuration file
and loads it on startup. The dashboard shows the configured primary SSH and
Minecraft servers without making network requests; live status is checked only
when requested. `config/settings.toml` and `config/actions.toml` are examples.

## First connection

```bash
uv run serverscope server add --alias home --host 192.0.2.10 --user ops --auth-method key --key-path ~/.ssh/id_ed25519
uv run serverscope server trust home
uv run serverscope ping home
```

On first use, `server trust` displays the server's SHA-256 host-key fingerprint.
Compare it with a trusted source before accepting it. Existing known-host entries
are never replaced automatically. SSH host-key checking remains enabled for all
connections. Passwords are prompted for when needed and are never saved.

## Common commands

```bash
uv run serverscope server list
uv run serverscope info home
uv run serverscope info home --section hardware
uv run serverscope monitor home --interval 2
uv run serverscope monitor-all --interval 2
uv run serverscope diagnose home
uv run serverscope history home
uv run serverscope process list home --sort memory
uv run serverscope process terminate home 1234
uv run serverscope service list home
uv run serverscope network interfaces home
uv run serverscope network ports home
uv run serverscope docker ps home
uv run serverscope action list
uv run serverscope minecraft status
uv run serverscope minecraft command "say Hello"
uv run serverscope minecraft console
uv run serverscope exec home "uptime"
uv run serverscope shell home
```

Mutating process, service, and quick-action operations require confirmation.
`exec` asks for confirmation by default; `--yes` explicitly skips it. Remote
command output is rendered with terminal control characters escaped.

## Configuration and telemetry

The default user TOML configuration includes SSH timeouts, refresh interval,
server profiles, monitoring history limits, alert thresholds, and theme settings.
Passwords and private-key contents are not stored. Quick actions can be extended
with `--actions path/to/actions.toml`; commands are sent through SSH and never
executed by a local shell. Mutating actions require an explicit confirmation.

The live dashboard samples CPU, memory, filesystem usage, disk I/O, network
traffic, processes, CPU sensor temperatures, and periodically checks systemd
services. History is kept in a bounded local JSONL file with restrictive POSIX
permissions. Unsupported commands, missing sensors, and permission failures are
shown as unavailable instead of being replaced with fabricated values.

Remote hosts should provide a compatible POSIX shell and common Linux tools such
as `uname`, `lscpu`, `ps`, `df`, `ip`, and `systemctl`. Docker, `sensors`, `lspci`,
and `lsusb` are optional. Unsupported optional features do not block other
collectors.

## Development

```bash
uv run pytest
uv run ruff check .
```

All collection and SSH behavior has offline unit coverage. Connecting to an
actual host requires an authorized SSH profile and a reachable server.

## Documentation

See the [user guide](docs/user-guide.md) for detailed usage, the
[architecture](docs/architecture.md) and [development guide](docs/development.md)
for code-focused documentation, or the [documentation index](docs/README.md)
for the complete guide list.
