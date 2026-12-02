# ServerScope user guide

ServerScope is a Python command-line tool for collecting Linux server
information and running selected management operations over SSH. It connects
directly to servers and does not install a monitoring agent.

## Requirements and installation

- Python 3.12 or later
- `uv`
- SSH access to the Linux hosts you manage

For a standalone Windows executable, build it from the repository on Windows:

```powershell
.\scripts\build.ps1
.\dist\serverscope.exe --help
```

The executable includes its Python dependencies and default quick actions;
Python is not needed to run it. Per-user settings are still created in the
normal configuration directory, and `--config` and `--actions` accept external
TOML files. PyInstaller output is specific to the operating system where it is
built.

From the project directory, install the application and its development
dependencies:

```bash
uv sync --extra dev
uv run serverscope --help
```

Running `uv run serverscope` without a command opens the interactive dashboard.
On first use it creates the per-user config file; later launches detect and load
that same file. The dashboard shows your primary SSH profile and Minecraft
server from config without probing the network, so startup stays fast. Use the
displayed config path to edit server details. Set `[general].default_server` to
choose the primary SSH profile; the first added SSH profile becomes the default.
Minecraft status is queried only when you choose its status action. Press `0`
or `q` to exit. You can also use commands directly from a terminal or scripts.

## Add a server and verify its identity

Create a profile containing connection details, but no password or private-key
contents:

```bash
uv run serverscope server add --alias home --host server.example.net --user ops --auth-method key --key-path ~/.ssh/id_ed25519
```

The profile accepts `key`, `agent`, or `password` as its `--auth-method` value.
In the current implementation, this value is saved and displayed but does not
select a distinct SSH authentication strategy. The SSH connector passes an
explicit key path when supplied and provides a password prompt callback when
requested by AsyncSSH. Passwords are never saved. A private-key path is
optional; check your SSH key and agent setup if authentication does not work.

Before connecting for the first time, fetch and verify the host key:

```bash
uv run serverscope server trust home
```

Compare the displayed SHA-256 fingerprint with the server administrator or
another trusted source before confirming. The approved key is added to your
local SSH `known_hosts` file (normally `~/.ssh/known_hosts`). Existing entries
are not replaced automatically. If a key has changed, verify that change
through a trusted channel rather than accepting it blindly.

Check the profile and connection:

```bash
uv run serverscope server list
uv run serverscope ping home
```

Use `server edit home --host server.example.net` to change connection details,
or `server remove home` to remove the local profile (the CLI asks you to
confirm). Removing a profile does not change the remote server.

## Common workflows

### Inspect system information

```bash
uv run serverscope info home
uv run serverscope info home --section cpu
uv run serverscope info home --section hardware
uv run serverscope network interfaces home
uv run serverscope network ports home
uv run serverscope network diagnostics home
```

`info --section` accepts `system`, `cpu`, `memory`, `disk`, `network`, or
`hardware`. Network diagnostics report routes and configured DNS servers.

### Monitor and diagnose

```bash
uv run serverscope monitor home --interval 2
uv run serverscope monitor-all --interval 2
uv run serverscope diagnose home
uv run serverscope history home
uv run serverscope history home --metric cpu.utilization_percent --limit 10
```

The live dashboard samples telemetry repeatedly until you stop it (for example,
with Ctrl+C). `monitor-all` samples configured servers concurrently. The
diagnostic command correlates system, process, sensor, and service observations;
its default counter-sampling window is one second and can be changed with
`--sample-window`.

History is stored locally as bounded JSONL data. By default, its directory is
under ServerScope's user configuration directory; set `general.data_dir` to
choose another location.

### Inspect and manage processes and services

```bash
uv run serverscope process list home --sort memory --limit 25
uv run serverscope process terminate home 1234
uv run serverscope service list home
uv run serverscope service restart home nginx
```

Process sorting accepts `cpu`, `memory`, `pid`, or `name`. Process termination
sends SIGTERM. Process termination and service start/stop/restart ask for
confirmation; add `--yes` (or `-y`) only when you intentionally want to skip
that prompt. Service operations use systemd and may require elevated privileges
on the remote host.

### Inspect Docker resources

```bash
uv run serverscope docker ps home
uv run serverscope docker stats home
uv run serverscope docker images home
uv run serverscope docker volumes home
uv run serverscope docker networks home
uv run serverscope docker logs home CONTAINER_ID --tail 100
```

Docker must be available to the SSH user on the remote host. If it is missing
or the user lacks permission, the command reports the feature as unavailable.

### Query Minecraft server status

Configure the Java Edition server separately from SSH server profiles:

```toml
[minecraft]
host = "play.example.net"
status_port = 25565
rcon_port = 25575
timeout = 5.0
# Optional: the name of an environment variable containing the RCON password.
rcon_password_env = "MINECRAFT_RCON_PASSWORD"
```

Then query the status endpoint:

```bash
uv run serverscope minecraft status
```

The command prints the configured host, online and maximum player counts, and
available sample player names. It reports a missing host, connection failure,
timeout, or malformed server response explicitly. RCON management commands use
the separate `rcon_port` setting.

Enable RCON in `server.properties` with `enable-rcon=true`, a port, and a
password. Keep the password outside the ServerScope TOML file: configure
`rcon_password_env` with the name of an environment variable and export that
variable before running RCON commands. For example:

```powershell
$env:MINECRAFT_RCON_PASSWORD = "use-a-secret-value"
uv run serverscope minecraft status
uv run serverscope minecraft command "say Server maintenance in 5 minutes"
uv run serverscope minecraft kick Alex_1 "maintenance"
uv run serverscope minecraft whitelist add Steve
uv run serverscope minecraft whitelist list
uv run serverscope minecraft save-all
uv run serverscope minecraft stop --yes
```

RCON commands are sent directly to the server; no local shell is invoked.
Player names must contain 3-16 ASCII letters, digits, or underscores.
Stopping a server requires confirmation unless `--yes` (`-y`) is supplied.

For repeated commands, open one authenticated session:

```bash
uv run serverscope minecraft console
```

Enter `quit`, `q`, or `0` to exit. Ctrl+C and EOF also close the console cleanly.
The RCON password is read only from the configured environment variable and is
never written by ServerScope or printed in command output.

### Open a shell or run a command

```bash
uv run serverscope shell home
uv run serverscope exec home "uptime"
```

`shell` opens an interactive SSH terminal. `exec` sends the supplied command to
the remote host and asks for confirmation by default. Review commands carefully:
commands execute remotely with the privileges of the SSH account. `--yes` or
`-y` skips the confirmation prompt.

### Use quick actions

```bash
uv run serverscope action list
uv run serverscope action run home uptime
```

Built-in actions include uptime, disk and memory usage, hostname, and kernel
information. Additional fixed commands can be defined in a TOML file and loaded
with the global `--actions` option. For example:

```toml
[[actions]]
id = "recent-errors"
name = "Recent journal errors"
description = "Show recent error-level journal entries."
command = "journalctl -p err -n 50 --no-pager"
timeout = 15
```

```bash
uv run serverscope --actions ./actions.toml action list
uv run serverscope --actions ./actions.toml action run home recent-errors
```

Action commands must be static: shell operators, newlines, and interpolation
are rejected. Actions marked mutating, and commands recognized as destructive,
require confirmation. Review custom commands before running them.

## Configuration

On first run, ServerScope uses defaults if its implicit configuration file does
not yet exist. Use `--config PATH` before a command to use a specific TOML
configuration. If the explicit file does not exist, create it by adding a
server:

```bash
uv run serverscope --config ./servers.toml server add --alias home --host server.example.net --user ops
uv run serverscope --config ./servers.toml server list
```

The default configuration file is platform-specific:

- Windows: `%APPDATA%\serverscope\config.toml` (or the user's roaming
  application-data directory if `APPDATA` is unset)
- macOS: `~/Library/Application Support/serverscope/config.toml`
- Linux and other Unix-like systems: `$XDG_CONFIG_HOME/serverscope/config.toml`,
  or `~/.config/serverscope/config.toml` when `XDG_CONFIG_HOME` is unset

The TOML file supports `[general]`, `[ssh]`, `[minecraft]`, `[monitoring]`, and
`[servers.<alias>]` sections. For example:

```toml
[general]
refresh_interval = 2
theme = "dark"
log_level = "INFO"
default_server = "home"

[ssh]
connect_timeout = 10
command_timeout = 30
keepalive_interval = 30
max_retries = 2

[minecraft]
host = "play.example.net"
status_port = 25565
rcon_port = 25575
timeout = 5.0
rcon_password_env = "MINECRAFT_RCON_PASSWORD"

[monitoring]
enabled = true
history_limit = 1440
cpu_warning = 80
cpu_critical = 95

[servers.home]
host = "server.example.net"
port = 22
user = "ops"
auth_method = "key"
# Absolute private-key path on the computer running ServerScope.
key_path = "/home/ops/.ssh/id_ed25519"
```

The `general` settings include a refresh interval, theme, log level, optional
data directory, and optional default server. SSH settings include connect and
command timeouts, keepalive interval, and retry count. Monitoring settings
include enablement, history retention, metric names, and warning/critical
thresholds for CPU, memory, disk, and temperature. Server profiles contain an
alias, host, port, user, authentication method, and optional private-key path.
Unknown fields and invalid values are reported rather than silently ignored.

Configuration files store profile metadata and paths only; do not put passwords
or private-key contents in them. On POSIX systems, ServerScope creates the
configuration file with owner-only permissions.

## Remote requirements and limitations

Remote collectors target Linux and use common commands such as `uname`,
`lscpu`, `ps`, `df`, `ip`, and `systemctl`. Docker, `sensors`, `lspci`, and
`lsusb` are optional. Some metrics require suitable permissions or utilities;
unsupported values are shown as unavailable rather than fabricated. Commands
that depend on systemd or Docker will not work where those tools are absent.

All SSH connections verify host keys against known hosts. Remote output has
terminal control characters escaped before display. A real connection requires
an authorized profile, accepted host key, and reachable server.

## Troubleshooting

- **Unknown server alias:** run `server list` with the same `--config` path used
  to create the profile.
- **Authentication failed:** confirm the SSH username, authentication method,
  key path, or agent state, and test access with your normal SSH tooling.
- **Unknown or changed host key:** run `server trust` only after independently
  verifying the fingerprint. Existing known-host entries require careful
  manual investigation; ServerScope will not overwrite them automatically.
- **Timeout or unreachable host:** verify network access, SSH port, DNS/IP,
  firewall rules, and the configured SSH timeouts.
- **A metric or feature is unavailable:** check whether its remote utility is
  installed and whether the SSH account can run it.
- **Malformed configuration or action file:** correct the TOML and field names;
  configuration validation errors are reported explicitly.

For code layout, tests, and extension patterns, see the
[development guide](development.md). For system design, see
[architecture](architecture.md).
