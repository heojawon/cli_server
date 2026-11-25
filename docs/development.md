# Development guide

This guide covers the code and checks used to change ServerScope. User-facing
setup and command usage are in the [user guide](user-guide.md); system
boundaries and runtime flows are in the [architecture](architecture.md).

## Repository map

- `pyproject.toml` defines the Python 3.12+ package, dependencies, `serverscope`
  entry point, pytest defaults, and Ruff rules.
- `src/serverscope/` is the installable package.
  - `cli.py` defines the Typer root command, command groups, and interactive
    entry points; `main.py` starts the CLI.
  - `collectors/` contains asynchronous Linux data collectors and parsers.
    `system.py` combines core system, CPU, memory, disk, and network samples.
  - `commands/` contains process and systemd service operations.
  - `actions/` contains the quick-action registry and TOML validation.
  - `core/` contains settings/snapshot models, TOML persistence, exceptions,
    and logging.
  - `connection/` contains SSH connection and remote command execution.
  - `monitoring/` contains monitoring diagnosis logic.
- `tests/` contains offline tests using fake executors and command-output
  fixtures; configuration, CLI, SSH, collector, monitoring, and action behavior
  have focused test modules.
- `config/` contains example settings and quick-action TOML files.
- `docs/` contains the user, architecture, and development documentation.

## Local development and checks

The project declares Python `>=3.12`; its development extra includes pytest,
pytest-asyncio, and Ruff. The repository README uses `uv` for environment and
command execution:

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
```

Run a focused test module while iterating, for example:

```bash
uv run pytest tests/test_system_collectors.py
```

Pytest discovers tests under `tests/` and configures asyncio mode as `auto`.
Ruff targets Python 3.12, uses a 100-character line length, and enables `E`,
`F`, `I`, and `UP` rules. There is no separate formatter command configured in
`pyproject.toml`.

## Change patterns

### Collectors

Collectors accept an executor and expose asynchronous `collect()` methods.
Remote commands are sent through `executor.run(...)`; the shared
`collectors._common.run_readonly` helper checks the exit status for fixed,
read-only commands. Keep parsing separate from collection where practical, and
return the collector's existing snapshot/data shape. Follow neighboring
collectors for error reporting rather than making failed or unsupported data
look like a real measurement.

When adding or changing a collector:

1. Add or update the collector and its result types in the appropriate module
   under `collectors/`. Keep command output parsing independently testable.
2. Add fixture output and a fake-executor test in the relevant collector test
   module. Fake executors map exact command strings to results, so update those
   fixtures when commands change. Cover malformed or failed command output and
   any counter-delta behavior the collector introduces.
3. If it is part of the aggregate system snapshot, update
   `collectors/system.py` and `SystemSnapshot`; export public types from
   `collectors/__init__.py` when callers need package-level imports.

Existing collectors generally use frozen dataclasses for collected records.
Cross-cutting configuration and API models instead live in `core/models.py`.

### CLI commands and operations

Root commands and Typer sub-apps are declared in `cli.py`. Current sub-apps
include `server`, `process`, `service`, `docker`, `action`, and `network`.
Register a new command with its appropriate Typer app and keep orchestration
consistent with neighboring handlers. Reusable process and service operations
belong in `commands/process.py` or `commands/services.py`, rather than being
embedded in display code. Their mutating operations validate the identifier,
request an explicit confirmation callback, then call the executor.

Remote operations should use the existing executor protocol, not a local shell.
For quick actions, update `actions/registry.py` only when the registry behavior
itself changes; configured actions are parsed and validated there, then
executed through `ActionRegistry.run`. Keep action IDs unique and commands
static: the parser rejects shell operators and interpolation, and mutating or
recognized destructive actions require confirmation. Extend
`tests/test_quick_actions.py` for parser, confirmation, or execution changes.

### Settings and configuration

Add typed settings fields and validation in `core/models.py`, and update
TOML loading or saving in `core/config.py` only when serialization behavior
needs to change. These Pydantic models forbid unknown fields and validate
assignments; keep constraints and cross-field validation in the model. Add
round-trip, invalid-value, and relevant default cases to
`tests/test_core_config.py`. Do not add credentials to persisted settings:
server profiles deliberately model connection details without secret material.
