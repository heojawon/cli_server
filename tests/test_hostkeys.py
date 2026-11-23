import os
import stat
import tempfile
import unittest
from pathlib import Path

import asyncssh

from serverscope.connection.hostkeys import HostKeyStoreError, has_host_entry, store_host_key


class HostKeyStoreTests(unittest.TestCase):
    def test_trusted_host_key_is_written_and_existing_entry_is_not_overwritten(self) -> None:
        key = asyncssh.generate_private_key("ssh-ed25519")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".ssh" / "known_hosts"
            store_host_key("192.0.2.10", 2222, key, path)

            self.assertTrue(has_host_entry("192.0.2.10", 2222, path))
            self.assertIn("[192.0.2.10]:2222", path.read_text(encoding="ascii"))
            with self.assertRaises(HostKeyStoreError):
                store_host_key("192.0.2.10", 2222, key, path)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
