import importlib.machinery
import importlib.util
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader("farrier", str(Path(__file__).resolve().parents[1] / "farrier"))
farrier = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(farrier)


class Guards(unittest.TestCase):
    def test_denied_plans_stop_before_snapshot(self):
        for result in [(0, "Purg pve-kernel-6.8\n"), (0, "Remv libc6:amd64 [1]"), (100, "")]:
            with self.subTest(result=result), patch.object(farrier, "run", side_effect=[(0, ""), result]), \
                    patch.object(farrier, "snapshot") as snap, self.assertRaises(RuntimeError):
                try:
                    farrier._apply_locked({"ssh": "example.net"})
                finally:
                    snap.assert_not_called()

    def test_actual_transaction_hook(self):
        cmd = shlex.split(farrier.transaction_guard())[-1].split("::=", 1)[1]
        for stream, allowed in [("VERSION 2\nconfig=value\n\nlibc6 1 > - **REMOVE**\n", False),
                                ("VERSION 2\n\nopenssh-server 1 < 2 **CONFIGURE**\n", True),
                                ("VERSION 2\n\nunused-package 1 > - **REMOVE**\n", True),
                                ("some-package.deb\n", False)]:
            with self.subTest(stream=stream):
                result = subprocess.run(shlex.split(cmd), input=stream, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, allowed)

    def test_hypervisor_probe(self):
        for probe, may_reboot in [((0, "pve"), False), ((255, ""), False), ((0, "guest"), True)]:
            def run(host, command, **kwargs):
                if "command -v pveversion" in command:
                    return probe
                return (0, "__REBOOT_REQUIRED__") if "rc=$?" in command else (0, "")
            with patch.object(farrier, "run", side_effect=run) as calls:
                farrier._apply_locked({"ssh": "example.net"})
                self.assertEqual(any("systemctl reboot" in c.args[1] for c in calls.call_args_list), may_reboot)

    def test_competing_invocations_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            with farrier.host_lock("first@example.net"), self.assertRaises(RuntimeError):
                with farrier.host_lock("second@example.net"):
                    self.fail()
            with farrier.host_lock("second@example.net"):
                pass

    def test_config_fails_closed(self):
        with patch.object(Path, "open", side_effect=PermissionError), self.assertRaises(PermissionError):
            farrier.load_host("example.net", require_config=True)
        with patch.object(Path, "open", side_effect=FileNotFoundError), self.assertRaises(RuntimeError):
            farrier.load_host("example.net", require_config=True)
