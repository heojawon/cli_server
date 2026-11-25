# ServerScope architecture

This note describes the Python implementation under `src/serverscope`; the
package responsibilities, flows, and security notes below are checked against
the current source. The short **Architectural interpretation** section is
explicitly inference, not a promise about APIs or future behavior.

## Package responsibilities

| Package/module | Responsibility visible in source |
| --- | --- |
| `main.py`, `cli.py` | `main()` invokes the Typer app. `cli.py` declares the root command, subcommands, configuration-file options, interactive menu, operation wiring, and Rich terminal output. Server, process, service, Docker, action, and network command groups are registered there. |
| `core/models.py` | Pydantic models for SSH server profiles and settings, plus metric and snapshot result shapes. Core models reject extra fields and validate assignment. A profile stores alias, host, port, user, optional private-key path, and an `AuthMethod` value; it has no password or key-content field. |
| `core/config.py`, `core/exceptions.py` | TOML settings loading/saving, platform-specific default config path, validation-error translation, and configuration exception types. An absent implicit default file yields default settings; an explicitly requested missing file is an error. |
| `core/logger.py` | Namespaced logger access and optional root-logger configuration. |
| `connection/ssh.py` | SSH profile/result dataclasses and connection, authentication, host-key, and timeout error types. `SSHProfile` is the resolved connection shape used by the SSH layer. |
| `connection/manager.py` | AsyncSSH connection creation, reuse keyed by endpoint/user/key, per-key connection locking, and connection cleanup. |
| `connection/executor.py` | `SSHExecutor`, the async `run(command, timeout)` interface used by collectors and action helpers. It returns stdout, stderr, exit status, and elapsed time in an `SSHResult`. |
| `connection/hostkeys.py` | Reads the user's `~/.ssh/known_hosts` by default and stores a user-approved public host key without overwriting an existing matching endpoint entry. |
| `collectors/` | Remote command collection and parsing into module-specific immutable dataclasses. `system.py` combines system information, CPU, memory, disk, and network collectors; other modules cover processes, systemd services, hardware/sensors, Docker inventory/logs, interfaces/ports, and network diagnostics. `_common.py` runs fixed read-only commands and checks their exit status. |
| `commands/` | Helpers for process and systemd service operations that change remote state. They validate identifiers and require a positive confirmation callback before executing. |
| `actions/registry.py` | Built-in and TOML-configured quick-action parsing, validation, confirmation policy, and execution through an executor. |
| `monitoring/` | `alerts.py` evaluates threshold rules and tracks state transitions; `diagnosis.py` derives metrics from collector snapshots and evaluates correlated rules; `history.py` keeps bounded metric samples in memory and optionally persists JSON Lines. |
| `ui/` | Rich dashboard rendering and its shared theme. The dashboard receives collected data through an async callback; it does not create SSH connections itself. |
| `utils/formatting.py` | Converts terminal control characters in displayed values to escaped text while preserving newlines and making tabs visible as spaces. |

## Runtime flows

### CLI to SSH and command output

1. The installed `serverscope` script targets `serverscope.main:main`; `main()`
   invokes the Typer app defined in `cli.py`. The CLI callback records optional
   settings and action-file paths, and opens the interactive menu when no
   subcommand is selected.
2. A server command loads validated `Settings`, resolves the requested alias to
   a `ServerProfile`, and constructs an `SSHExecutor`. The executor passes
   host, port, user, key path, connection timeout, and keepalive settings to
   `SSHConnectionManager`. The manager reuses a live connection for its cache
   key or connects through AsyncSSH. `SSHExecutor.run()` executes the supplied
   command and returns separate output streams, status, and elapsed time.
3. Most one-shot CLI operations use `_run_remote()`: it runs an async operation
   via `asyncio.run()` and closes the executor in a `finally` block. Other
   commands such as `ping`, `exec`, `info`, and `monitor` implement their own
   async wrapper and also close their executor. The interactive SSH shell
   creates a process on the SSH connection rather than using `run()`.
4. Collectors issue remote Linux utility commands, parse their output, and
   return typed records/snapshots. `SystemCollector.collect()` concurrently
   awaits its system, CPU, memory, disk, and network collectors. Collection
   errors are represented by module-specific error fields/statuses in several
   collectors; they are not all converted into one common result type.
5. `cli.py` formats results as Rich tables/text or passes them to the live
   dashboard. `safe_terminal_text()` is applied at selected display points,
   including remote command output, dashboard fields, and table rows.

### Monitoring and history

`monitor` constructs shared system, process, and service collectors over one
executor, plus a sensor collector during sampling. Each refresh gathers the
system, process, and sensor snapshots; service data is refreshed on a slower
30-second cadence. It derives metrics for diagnosis, evaluates configured
threshold rules when monitoring is enabled, records available metric values in
`MetricHistory`, and sends the assembled values to `run_dashboard()`. History
samples for CPU and memory are also included in the dashboard data.

The history file is JSON Lines, keyed by a truncated SHA-256 digest of the
server alias rather than the alias itself. Its directory is `general.data_dir`
when configured, otherwise the `history` directory beside the default config
directory. `MetricHistory` bounds samples per metric and the number of metrics;
it appends records and compacts the file by replacing it with a temporary file
in the same directory. The `history` CLI command reads the corresponding file.
On POSIX, the config and history writers request user-only file permissions;
history also restricts its parent directory permissions.

`monitor-all` gathers system snapshots for configured servers concurrently,
with a semaphore limiting simultaneous collection to five. It renders a fleet
table and closes each executor when monitoring exits; unlike `monitor`, this
flow does not attach the per-server persisted history/alert pipeline.

### Actions and state-changing commands

Configured quick actions are loaded from the explicit `--actions` path or the
repository's `config/actions.toml` when that file exists; built-in actions are
also registered. The registry rejects configured command strings containing
selected shell metacharacters/interpolation syntax, marks certain destructive
command patterns as requiring confirmation, and checks for confirmation again
at execution time. The CLI supplies the confirmation callback and displays the
action result.

Process termination and systemd start/stop/restart are separate command
helpers. They validate PID or service-name input, ask for confirmation through
a callback, and then invoke the executor. The top-level `exec` command is a
separate arbitrary-command path and prompts unless `--yes` is supplied.

## Core models and configuration

`Settings` groups `GeneralSettings`, `SSHSettings`, `MonitoringSettings`, and
server profiles. General settings include logging level, optional data
directory, refresh interval, theme, and default server. SSH settings include
connection/command timeouts, keepalive interval, and retry count. Monitoring
settings include enablement, interval/history limits, metric names, and
warning/critical thresholds. Pydantic validators enforce ranges and require
critical thresholds to exceed warning thresholds.

`MetricValue`, `ServerSnapshot`, and `SnapshotResult` are also defined in
`core/models.py`; collectors additionally define their own dataclasses for
collected data. Settings are persisted as TOML, while metric history is JSONL.
Quick actions use a separate TOML format and registry rather than being part of
`Settings`.

## Security boundaries observed in source

- **Secrets and profile persistence:** `ServerProfile` deliberately contains
  no credential value. The CLI's profile add/edit help text says credentials
  are not stored. `_executor()` provides a password callback that prompts via
  `getpass`; key paths, not private-key contents, are passed to SSH. Although
  profiles store `auth_method`, `_executor()` does not branch on that field;
  this document therefore does not claim that the setting selects a particular
  authentication mechanism.
- **SSH host identity:** `SSHConnectionManager` leaves AsyncSSH host-key
  verification enabled by not passing `known_hosts=None`. The explicit
  `server trust` path displays the discovered SHA-256 fingerprint, asks the
  operator to compare it through another trusted channel, and requires
  confirmation before storing it. The store refuses to replace an existing
  known-host entry for the endpoint.
- **Remote command execution:** collectors use fixed commands; the general
  `exec` command accepts a command string and requires an interactive
  confirmation unless `--yes` is set. Quick actions apply their own parsing,
  selected shell-syntax restrictions, destructive-command confirmation rules,
  and execution-time confirmation. These checks are distinct from a general
  shell sandbox: `exec` and the interactive SSH shell intentionally provide
  remote command execution.
- **Mutations:** process and service helpers reject invalid target identifiers
  and require explicit affirmative confirmation before sending the remote
  operation.
- **Local file handling and terminal display:** configuration validation errors
  omit rejected input values. On POSIX, config/history/known-host writers set
  restrictive user-only file modes (and history/known-host directories are
  restricted). Display paths escape terminal control characters in selected
  untrusted text fields.

These are source-level behaviors, not a claim that all local filesystem
permissions, SSH-server policies, remote command semantics, or every output
path are secured by ServerScope.

## Architectural interpretation (inference)

The imports and call sites indicate a layered implementation: Typer commands
compose core configuration, SSH execution, collectors/operation helpers,
monitoring, and terminal presentation. Collectors appear designed for reuse
outside the CLI because they accept an executor object and return structured
data; the source inspected here does not establish a separate public API or
stability guarantee for that use.
