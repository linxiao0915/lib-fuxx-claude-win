"""用 Windows PowerShell 运行防护快照的离线回归。"""

import os
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
class WindowsGuardTests(unittest.TestCase):
    def test_state_snapshot_with_mocked_network(self):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = Path(__file__).with_suffix(".ps1")
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Windows guard offline checks passed.", result.stdout)
