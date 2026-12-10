"""模拟 Windows 进程枚举和终止，无需真实进程或管理员权限。"""

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import Mock, call, patch

import ccguard_win as win


SID = "S-1-5-21-1000"
OTHER_SID = "S-1-5-21-1001"
CLI = PureWindowsPath(r"C:\Users\Fixture\.local\bin\claude.exe")
DESKTOP = PureWindowsPath(r"C:\Apps\Claude\Claude.exe")
NPM_ENTRY = PureWindowsPath(r"C:\Users\Fixture User\npm\node_modules\@anthropic-ai\claude-code\cli.js")


def process(pid, *, created=100, ppid=1, executable=CLI, cmdline="", name=None):
    return win.WinProcess(pid, ppid, name or executable.name, str(executable), cmdline, created)


class ProcessIdentityTests(unittest.TestCase):
    def test_node_matches_only_the_installed_cli_script_as_entry_point(self):
        node = PureWindowsPath(r"C:\Program Files\nodejs\node.exe")
        for arguments, expected in (
            (rf'"{NPM_ENTRY}" --help', "cli"),
            (r'"E:\work\claude-notes\preview.js"', ""),
            (rf'"E:\preview.js" "{NPM_ENTRY}"', ""),
            (r'"E:\other\node_modules\@anthropic-ai\claude-code\cli.js"', ""),
        ):
            with self.subTest(arguments=arguments):
                item = process(42, executable=node, cmdline=f'"{node}" {arguments}')
                self.assertEqual(win.classify(item, DESKTOP, {CLI}, {NPM_ENTRY}), expected)

    def test_same_name_outside_installed_paths_is_not_a_claude_process(self):
        lookalike = process(42, executable=PureWindowsPath(r"E:\work\claude.exe"))
        self.assertEqual(win.classify(lookalike, DESKTOP, {CLI}, set()), "")
        self.assertEqual(win.classify(process(43, executable=DESKTOP), DESKTOP, {CLI}, set()), "desktop")
        self.assertEqual(win.classify(process(44), DESKTOP, {CLI}, set()), "cli")

    def test_foreign_root_and_its_children_do_not_join_targets(self):
        child = process(43, ppid=42, created=110, executable=PureWindowsPath(r"C:\Tools\helper.exe"))
        with patch.object(win, "process_owners", return_value={42: OTHER_SID, 43: SID}):
            targets, unknown = win.verified_targets({42: process(42), 43: child}, {}, {42: "cli"},
                                                     set(), SID, set())
        self.assertEqual(targets, {})
        self.assertEqual(unknown, set())

    def test_snapshot_without_matching_creation_time_has_no_confirmed_owner(self):
        owners = {"42": {"sid": SID, "created": 101}, "43": {"sid": SID, "created": 100}}
        with patch.object(win, "powershell", return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(owners), stderr=""
        )):
            self.assertEqual(win.process_owners({42: process(42), 43: process(43)}), {43: SID})

    def test_reused_pid_and_child_of_previous_instance_are_not_inherited(self):
        other = PureWindowsPath(r"C:\Tools\editor.exe")
        original = process(42)
        reused = process(42, created=150, executable=other)
        child_of_previous = process(43, ppid=42, created=120, executable=other)
        processes = {42: reused, 43: child_of_previous}
        self.assertEqual(win.compute_targets(processes, {42: original}, {}, set()), {})
        self.assertEqual(win.compute_targets(processes, {}, {42: "cli"}, set()), {42: reused})

    def test_signal_checks_creation_time_and_owner_with_pid_pinned(self):
        output = subprocess.CompletedProcess([], 0, stdout="GONE\n", stderr="")
        with patch.object(win, "powershell", return_value=output) as run:
            win.signal_if_current(process(42), SID, force=True)
        script = run.call_args.args[0]
        self.assertLess(script.index("$target.Handle"), script.index("ToFileTimeUtc() -ne 100"))
        self.assertLess(script.index("GetOwnerSid"), script.index("taskkill.exe"))
        self.assertLess(script.index("taskkill.exe"), script.index("$target.Dispose()"))
        self.assertIn(f"$sid -ne '{SID}'", script)
        self.assertIn("@('/PID', '42')", script)
        self.assertNotIn("'/T'", script)


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.current_time = 0.0
        self.samples = [{}]
        self.owners = None
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(self.stdout))
            stack.enter_context(contextlib.redirect_stderr(self.stderr))
            stack.enter_context(patch.object(win, "powershell", side_effect=AssertionError("禁止执行真实操作")))
            self.snapshot = stack.enter_context(patch.object(win, "snapshot_processes", side_effect=self.next_sample))
            self.find_desktop = stack.enter_context(patch.object(win, "find_desktop", return_value=None))
            stack.enter_context(patch.object(win, "cli_paths", return_value=({CLI}, {NPM_ENTRY})))
            stack.enter_context(patch.object(win, "process_owners", side_effect=self.find_owners))
            self.signal = stack.enter_context(patch.object(win, "signal_if_current"))
            self.startup = stack.enter_context(patch.object(win, "read_startup_state", return_value=("", [])))
            stack.enter_context(patch.object(win.time, "monotonic", side_effect=lambda: self.current_time))
            stack.enter_context(patch.object(win.time, "sleep", side_effect=self.advance))
            stack.enter_context(patch.object(win.os, "getpid", return_value=8000))
            self.addCleanup(stack.pop_all().close)

    def next_sample(self):
        return SID, self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]

    def find_owners(self, processes):
        if self.owners is not None:
            return self.owners
        return dict.fromkeys(processes, SID)

    def advance(self, seconds):
        self.current_time += seconds

    def test_first_empty_snapshot_is_not_treated_as_quiet(self):
        restarted = process(42)
        self.samples = [{}, {42: restarted}, {}]
        self.assertEqual(win.kill_claude(), 0)
        self.signal.assert_called_once_with(restarted, SID, False)
        self.assertGreaterEqual(self.current_time, win.QUIET_SECONDS + 2 * win.POLL_SECONDS)

    def test_verified_residual_returns_failure_and_only_one_signal_per_phase(self):
        target = process(42)
        self.samples = [{42: target}]
        self.assertEqual(win.kill_claude(), 1)
        self.assertEqual(self.signal.call_args_list, [call(target, SID, False), call(target, SID, True)])
        self.assertIn("仍有残留 PID: 42", self.stderr.getvalue())

    def test_slow_snapshot_still_allows_each_termination_phase(self):
        target = process(42)

        def slow_sample():
            self.current_time += win.GRACE_SECONDS + win.KILL_WAIT_SECONDS + 1
            return SID, {42: target}

        self.snapshot.side_effect = slow_sample
        self.assertEqual(win.kill_claude(), 1)
        self.assertEqual(self.signal.call_args_list, [call(target, SID, False), call(target, SID, True)])

    def test_unconfirmed_owner_returns_warning_without_signaling(self):
        self.samples = [{42: process(42)}]
        self.owners = {}
        self.assertEqual(win.kill_claude(), 2)
        self.signal.assert_not_called()
        self.assertIn("进程归属未确认: 42", self.stderr.getvalue())

    def test_unverified_desktop_signature_is_never_used_to_classify_a_root(self):
        self.find_desktop.return_value = Mock(spec=Path)
        self.find_desktop.return_value.resolve.return_value = DESKTOP
        self.samples = [{42: process(42, executable=DESKTOP)}]
        with patch.object(win, "verify_signature", side_effect=RuntimeError("签名无效")):
            self.assertEqual(win.kill_claude(dry_run=True), 2)
        self.signal.assert_not_called()
        self.assertNotIn("[desktop]", self.stdout.getvalue())

    def test_dry_run_previews_verified_children_and_does_not_send_signals(self):
        helper = process(43, ppid=42, created=110, executable=PureWindowsPath(r"C:\Tools\helper.exe"))
        self.samples = [{42: process(42), 43: helper}]
        self.assertEqual(win.kill_claude(dry_run=True), 0)
        self.signal.assert_not_called()
        self.assertIn("PID 43 [child]", self.stdout.getvalue())

    def test_startup_check_cannot_mask_a_newly_restarted_process(self):
        def startup():
            self.samples = [{42: process(42)}]
            return "", []

        self.startup.side_effect = startup
        self.assertEqual(win.kill_claude(), 1)
        self.assertIn("仍有残留 PID: 42", self.stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
