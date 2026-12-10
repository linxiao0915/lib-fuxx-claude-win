"""离线验证 Windows 单独检查与严格启动共用目标地区设置。"""

import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import ccguard
import ccguard_win
import net_check


class WindowsRegionLaunchTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(sys, "platform", "win32"))
        stack.enter_context(patch.dict(os.environ, {
            "CCGUARD_EXPECT_COUNTRY": "JP",
            "CCGUARD_STRICT": "1",
        }))
        self.exit_info = net_check.ExitInfo(success=True, ip="8.8.8.8", ip_version=4, country="JP")
        self.detect = stack.enter_context(patch.object(net_check, "detect_exit_ip", return_value=self.exit_info))
        for name, report in (
            ("check_claude_routing", net_check.ClaudeRouteReport(status=net_check.PASS)),
            ("check_webrtc_leak", net_check.WebRTCReport(status=net_check.PASS)),
            ("check_ipv6_exposure", (net_check.ExitInfo(), net_check.IPv6Report(status=net_check.PASS))),
            ("check_dns_reachability", net_check.DNSReport(status=net_check.PASS)),
        ):
            stack.enter_context(patch.object(net_check, name, return_value=report))
        stack.enter_context(patch.object(subprocess, "run", side_effect=self.run_network_check))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.confirm = stack.enter_context(patch.object(ccguard_win, "confirm_launch", return_value=True))
        self.launch = stack.enter_context(patch.object(ccguard_win, "launch_cli", return_value=0))

    def run_network_check(self, command, *, check):
        self.assertEqual(command[:3], [sys.executable, "-B", str(ccguard_win.NET_CHECK)])
        self.assertFalse(check)
        with patch.object(sys, "argv", command[2:]):
            try:
                code = net_check.main()
            except SystemExit as error:
                code = error.code
        return subprocess.CompletedProcess(command, code)

    def test_check_and_strict_start_share_environment_default(self):
        self.assertEqual(ccguard.main(["check"]), 0)
        self.assertEqual(ccguard.main(["check", "--expect-country", "SG"]), 2)
        self.confirm.assert_not_called()
        self.assertEqual(ccguard.main(["cli", "--verbose"]), 0)
        self.launch.assert_called_once_with(["--verbose"])

    def test_strict_start_rejects_nonmatching_exit(self):
        self.exit_info.country = "SG"
        self.assertEqual(ccguard.main(["check"]), 2)
        self.assertEqual(ccguard.main(["cli"]), 1)
        self.confirm.assert_not_called()
        self.launch.assert_not_called()

    def test_invalid_region_stops_start_before_probing_even_without_strict(self):
        os.environ["CCGUARD_EXPECT_COUNTRY"] = "ZZ"
        os.environ.pop("CCGUARD_STRICT")
        self.assertEqual(ccguard.main(["check"]), 64)
        self.assertEqual(ccguard.main(["cli"]), 1)
        self.detect.assert_not_called()
        self.confirm.assert_not_called()
        self.launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
