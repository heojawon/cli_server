import os
import stat
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from serverscope.core.config import load_settings, save_settings
from serverscope.core.exceptions import (
    ConfigNotFoundError,
    ConfigValidationError,
)
from serverscope.core.models import (
    AuthMethod,
    MetricValue,
    ServerProfile,
    ServerSnapshot,
    Settings,
    SnapshotResult,
)


class CoreConfigTests(unittest.TestCase):
    def test_settings_validate_profiles_and_defaults(self) -> None:
        settings = Settings(
            servers={
                "prod": {
                    "alias": "prod",
                    "host": "example.net",
                    "user": "ops",
                    "auth_method": "agent",
                }
            }
        )

        self.assertEqual(settings.servers["prod"].port, 22)
        self.assertIs(settings.servers["prod"].auth_method, AuthMethod.AGENT)
        self.assertGreater(settings.monitoring.interval_seconds, 0)
        self.assertEqual(settings.general.refresh_interval, 2)

        with self.assertRaises(ValidationError):
            ServerProfile(alias="prod", host="example.net", user="ops", password="secret")
        with self.assertRaises(ValidationError):
            ServerProfile(alias="prod", host="example.net", user="ops", port=65536)
        with self.assertRaises(ValidationError):
            ServerProfile(alias="prod", host="example.net\nother", user="ops")
        with self.assertRaises(ValidationError):
            ServerProfile(alias="prod", host="user@example.net", user="ops")
        with self.assertRaises(ValidationError):
            Settings(monitoring={"cpu_warning": 95, "cpu_critical": 90})

    def test_toml_round_trip_and_restrictive_file_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "config.toml"
            settings = Settings(
                general={"log_level": "DEBUG"},
                servers={
                    "prod.eu": {
                        "alias": "prod.eu",
                        "host": "example.net",
                        "user": "ops",
                        "key_path": r"C:\Users\ops\.ssh\id_ed25519",
                    }
                },
            )

            save_settings(settings, path)
            loaded = load_settings(path)

            self.assertEqual(loaded, settings)
            self.assertNotIn("password", path.read_text(encoding="utf-8").lower())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_explicit_missing_and_invalid_configs_are_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.toml"
            with self.assertRaises(ConfigNotFoundError):
                load_settings(missing)

            invalid = Path(directory) / "invalid.toml"
            invalid.write_text(
                '[servers.prod]\nalias = "prod"\nhost = "example.net"\n'
                'user = "ops"\npassword = "secret"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigValidationError) as error:
                load_settings(invalid)
            self.assertNotIn("secret", str(error.exception))

    def test_snapshot_models_accept_metric_values(self) -> None:
        result = SnapshotResult(
            snapshots=[
                ServerSnapshot(
                    alias="prod",
                    metrics={"cpu": MetricValue(value=32.5, unit="%")},
                )
            ]
        )

        self.assertEqual(result.snapshots[0].metrics["cpu"].value, 32.5)
