"""用 Windows PowerShell 运行防护快照的离线回归。"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
class WindowsGuardTests(unittest.TestCase):
    def test_state_snapshot_with_mocked_network(self):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = Path(__file__).with_suffix(".ps1")
        paste = ["ccguard-offline-paste", ""]
        paste += ["", " \t", "1 Enable", "2 Disable", "13", "03", "1", "2", "copied output"] * 40
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script)],
            input="\n".join(paste) + "\n",
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Windows guard offline checks passed.", result.stdout)

    def test_guard_batch_forwards_menu_and_direct_flags(self):
        wrapper = Path(__file__).resolve().parents[1] / "guard.bat"
        with tempfile.TemporaryDirectory(prefix="ccguard entry ") as directory:
            target = Path(directory)
            (target / wrapper.name).write_bytes(wrapper.read_bytes())
            (target / "ccguard_guard.ps1").write_text(
                "param([switch]$Menu, [switch]$On, [switch]$Off, "
                "[switch]$Status, [string]$InterfaceAlias)\n"
                'Write-Output "$Menu|$On|$Off|$Status|$InterfaceAlias"\n'
                "exit 9\n",
                encoding="ascii",
            )
            for args, expected in (
                ("", "True|False|False|False|"),
                (" -On", "False|True|False|False|"),
                (" -Off", "False|False|True|False|"),
                (' -Status -InterfaceAlias "Office Wi-Fi & LAN\'s adapter"',
                 "False|False|False|True|Office Wi-Fi & LAN's adapter"),
            ):
                with self.subTest(args=args):
                    command = f'"{os.environ["ComSpec"]}" /d /s /c "guard.bat{args}"'
                    result = subprocess.run(
                        command,
                        cwd=directory,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=20,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
                    self.assertEqual(result.stdout.strip(), expected)
