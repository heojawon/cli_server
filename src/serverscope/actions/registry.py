"""TOML-backed registry for safe server quick actions."""

from __future__ import annotations

import inspect
import re
import tomllib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ConfirmationCallback = Callable[..., bool | Awaitable[bool]]


class ActionError(RuntimeError):
    """Base error for quick action operations."""


class ActionConfigError(ActionError, ValueError):
    """A quick action configuration is malformed."""


class ActionNotFoundError(ActionError):
    """The requested quick action identifier does not exist."""


class ConfirmationRequiredError(ActionError):
    """A mutating quick action needs explicit confirmation."""


class ConfirmationDeniedError(ActionError):
    """The user denied confirmation for a mutating quick action."""


class ActionExecutionError(ActionError):
    """The executor failed to run a quick action."""


@dataclass(frozen=True)
class QuickAction:
    id: str
    name: str
    description: str
    command: str
    timeout: float | None = None
    mutating: bool = False
    confirm_required: bool = False
    source: str = "custom"

    @property
    def requires_confirmation(self) -> bool:
        return self.confirm_required or self.mutating


@dataclass(frozen=True)
class QuickActionResult:
    stdout: str
    stderr: str
    exit_status: int

    @property
    def exit_code(self) -> int:
        return self.exit_status

    @property
    def status(self) -> int:
        return self.exit_status


_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_UNSAFE_COMMAND = re.compile(r"[;&|`<>$\r\n{}]")
_DESTRUCTIVE = re.compile(
    r"(^|[^\w])(reboot|shutdown|poweroff|halt|apt(-get)?\s+(update|upgrade|dist-upgrade)"
    r"|dnf\s+(upgrade|update)|yum\s+(update|upgrade)|pacman\s+-Syu"
    r"|systemctl\s+(restart|stop)|service\s+\S+\s+(restart|stop)"
    r"|docker\s+(restart|stop|rm|rmi)|podman\s+(restart|stop|rm|rmi)"
    r"|rm\s+-[^\n]*r|truncate\s+|journalctl\s+.*--vacuum|clean\b)",
    re.IGNORECASE,
)


# Static, read-only commands.  These never accept user-supplied interpolation.
BUILTIN_ACTIONS: dict[str, QuickAction] = {
    action.id: action
    for action in (
        QuickAction(
            id="uptime",
            name="System uptime",
            description="Show system uptime and load averages.",
            command="uptime",
            source="builtin",
        ),
        QuickAction(
            id="disk_usage",
            name="Disk usage",
            description="Show mounted filesystem disk usage.",
            command="df -h",
            source="builtin",
        ),
        QuickAction(
            id="memory_usage",
            name="Memory usage",
            description="Show memory usage.",
            command="free -m",
            source="builtin",
        ),
        QuickAction(
            id="hostname",
            name="Hostname",
            description="Show the server hostname.",
            command="hostname",
            source="builtin",
        ),
        QuickAction(
            id="kernel",
            name="Kernel information",
            description="Show kernel and system architecture information.",
            command="uname -a",
            source="builtin",
        ),
    )
}


def _require_string(data: Mapping[str, Any], field: str, action_id: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ActionConfigError(f"action '{action_id}' has invalid or missing '{field}'")
    return value.strip()


def _parse_action(raw: Mapping[str, Any], *, source: str = "custom") -> QuickAction:
    if not isinstance(raw, Mapping):
        raise ActionConfigError("each action must be a TOML table")
    allowed = {
        "id",
        "name",
        "description",
        "command",
        "timeout",
        "mutating",
        "confirm_required",
        "confirm",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise ActionConfigError(f"action contains unknown field(s): {', '.join(sorted(unknown))}")

    action_id = _require_string(raw, "id", "<unknown>")
    if not _ID_PATTERN.fullmatch(action_id):
        raise ActionConfigError(
            f"invalid action identifier '{action_id}'; use letters, digits, '-' or '_'"
        )
    name = _require_string(raw, "name", action_id)
    description = _require_string(raw, "description", action_id)
    command = _require_string(raw, "command", action_id)
    if _UNSAFE_COMMAND.search(command):
        raise ActionConfigError(
            f"action '{action_id}' command contains unsafe shell syntax or interpolation"
        )

    timeout = raw.get("timeout")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ActionConfigError(f"action '{action_id}' timeout must be a positive number")
        timeout = float(timeout)
        if timeout <= 0:
            raise ActionConfigError(f"action '{action_id}' timeout must be a positive number")

    mutating = raw.get("mutating", False)
    confirm_required = raw.get("confirm_required", raw.get("confirm", False))
    if not isinstance(mutating, bool):
        raise ActionConfigError(f"action '{action_id}' mutating must be a boolean")
    if not isinstance(confirm_required, bool):
        raise ActionConfigError(f"action '{action_id}' confirm_required must be a boolean")

    if _DESTRUCTIVE.search(command):
        mutating = True
        confirm_required = True
    elif mutating:
        confirm_required = True

    return QuickAction(
        id=action_id,
        name=name,
        description=description,
        command=command,
        timeout=timeout,
        mutating=mutating,
        confirm_required=confirm_required,
        source=source,
    )


def parse_actions_toml(
    text: str,
    *,
    include_builtins: bool = True,
) -> dict[str, QuickAction]:
    """Parse TOML text and return a validated action mapping."""
    if not isinstance(text, str):
        raise ActionConfigError("TOML configuration must be text")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ActionConfigError(f"invalid TOML: {exc}") from exc

    root = document.get("actions")
    raws: list[Any]
    if isinstance(root, list):
        raws = root
    elif isinstance(root, dict):
        # Support [actions] plus [actions.<id>] table syntax.
        table_items = root
        if "actions" in table_items and isinstance(table_items["actions"], list):
            raws = table_items["actions"]
        else:
            raws = []
            for action_id, values in table_items.items():
                if not isinstance(values, dict):
                    raise ActionConfigError(f"action '{action_id}' must be a TOML table")
                values = dict(values)
                values.setdefault("id", action_id)
                raws.append(values)
    else:
        root = document.get("action")
        if isinstance(root, list):
            raws = root
        elif root is not None:
            raise ActionConfigError("'action' must be an array of TOML tables")
        else:
            raws = []

    actions = dict(BUILTIN_ACTIONS) if include_builtins else {}
    for raw in raws:
        action = _parse_action(raw)
        if action.id in actions:
            raise ActionConfigError(f"duplicate action identifier '{action.id}'")
        actions[action.id] = action
    return actions


class ActionRegistry:
    """Validated built-in and configured quick actions."""

    def __init__(
        self,
        actions: Mapping[str, QuickAction] | None = None,
        *,
        include_builtins: bool = True,
    ) -> None:
        self._actions = dict(BUILTIN_ACTIONS) if include_builtins else {}
        if actions is not None:
            for action in actions.values():
                if action.id in self._actions:
                    if action.source == "builtin":
                        continue
                    raise ActionConfigError(f"duplicate action identifier '{action.id}'")
                self._actions[action.id] = action

    @classmethod
    def from_toml(
        cls,
        text: str,
        *,
        include_builtins: bool = True,
    ) -> ActionRegistry:
        return cls(
            parse_actions_toml(text, include_builtins=include_builtins),
            include_builtins=include_builtins,
        )

    @classmethod
    def load(cls, path: str | Path, *, include_builtins: bool = True) -> ActionRegistry:
        config_path = Path(path)
        try:
            text = config_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ActionConfigError(
                f"could not read action configuration '{config_path}': {exc}"
            ) from exc
        return cls.from_toml(text, include_builtins=include_builtins)

    def list(self) -> list[QuickAction]:
        return sorted(self._actions.values(), key=lambda action: action.id)

    def get(self, action_id: str) -> QuickAction:
        try:
            return self._actions[action_id]
        except KeyError as exc:
            raise ActionNotFoundError(f"unknown quick action identifier '{action_id}'") from exc

    @property
    def actions(self) -> dict[str, QuickAction]:
        return dict(self._actions)

    def get_action(self, action_id: str) -> QuickAction:
        return self.get(action_id)

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        *,
        include_builtins: bool = True,
    ) -> ActionRegistry:
        return cls.load(path, include_builtins=include_builtins)

    @classmethod
    def load_config(
        cls,
        path: str | Path,
        *,
        include_builtins: bool = True,
    ) -> ActionRegistry:
        return cls.load(path, include_builtins=include_builtins)

    async def run(
        self,
        executor: Any,
        action_id: str,
        *,
        confirmation: ConfirmationCallback | None = None,
        timeout: float | None = None,
    ) -> QuickActionResult:
        action = self.get(action_id)
        if action.requires_confirmation:
            if confirmation is None:
                raise ConfirmationRequiredError(
                    f"quick action '{action.id}' requires explicit confirmation"
                )
            approved = await _confirm(confirmation, action)
            if not approved:
                raise ConfirmationDeniedError(f"quick action '{action.id}' was denied")

        effective_timeout = action.timeout if timeout is None else timeout
        if effective_timeout is not None and effective_timeout <= 0:
            raise ActionExecutionError("timeout must be greater than zero")
        if not hasattr(executor, "run"):
            raise ActionExecutionError(
                "executor does not provide an async run(command, timeout=None) method"
            )

        try:
            result = await executor.run(action.command, timeout=effective_timeout)
        except Exception as exc:
            raise ActionExecutionError(f"quick action '{action.id}' failed: {exc}") from exc

        if isinstance(result, Mapping):
            stdout = result.get("stdout", "")
            stderr = result.get("stderr", "")
            exit_status = result.get(
                "exit_status",
                result.get("exit_code", result.get("status", 0)),
            )
        else:
            stdout = getattr(result, "stdout", "")
            stderr = getattr(result, "stderr", "")
            exit_status = getattr(
                result,
                "exit_status",
                getattr(result, "exit_code", getattr(result, "status", 0)),
            )
        if not isinstance(stdout, str) or not isinstance(stderr, str):
            raise ActionExecutionError(
                f"quick action '{action.id}' returned invalid stdout or stderr"
            )
        if isinstance(exit_status, bool) or not isinstance(exit_status, int):
            raise ActionExecutionError(f"quick action '{action.id}' returned invalid exit status")
        return QuickActionResult(
            stdout=stdout,
            stderr=stderr,
            exit_status=exit_status,
        )

    async def execute(
        self,
        executor: Any,
        action_id: str,
        *,
        confirmation: ConfirmationCallback | None = None,
        timeout: float | None = None,
    ) -> QuickActionResult:
        return await self.run(
            executor,
            action_id,
            confirmation=confirmation,
            timeout=timeout,
        )


async def _confirm(callback: ConfirmationCallback, action: QuickAction) -> bool:
    try:
        parameters = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        parameters = {}
    value = callback(action) if len(parameters) else callback()
    if inspect.isawaitable(value):
        value = await value
    return value is True


def load_actions(
    path: str | Path,
    *,
    include_builtins: bool = True,
) -> ActionRegistry:
    return ActionRegistry.load(path, include_builtins=include_builtins)


def parse_actions(text: str, *, include_builtins: bool = True) -> ActionRegistry:
    return ActionRegistry.from_toml(text, include_builtins=include_builtins)
