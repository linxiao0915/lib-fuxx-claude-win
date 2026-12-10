"""Windows 安装事务与 PATH 归属测试。注册表操作使用内存替身。"""

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import install_win as installer


class Registry:
    HKEY_CURRENT_USER = 1
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self):
        self.value = (r"%TOOLS%\bin;;C:\User tools\;", self.REG_EXPAND_SZ)
        self.environment = {"%TOOLS%": r"C:\Tools"}
        self.deny_write = False
        self.writes = []

    def OpenKey(self, root, key, *args):
        assert (root, key) == (self.HKEY_CURRENT_USER, "Environment")
        return contextlib.nullcontext(key)

    def QueryValueEx(self, key, name):
        assert (key, name) == ("Environment", "Path")
        if self.value == (None, None):
            raise FileNotFoundError
        return self.value

    def SetValueEx(self, key, name, reserved, kind, raw):
        assert (key, name, reserved) == ("Environment", "Path", 0)
        if self.deny_write:
            raise PermissionError("拒绝写入测试 PATH")
        self.value = raw, kind
        self.writes.append(self.value)

    def DeleteValue(self, key, name):
        assert (key, name) == ("Environment", "Path")
        if self.deny_write:
            raise PermissionError("拒绝删除测试 PATH")
        self.value = None, None
        self.writes.append(self.value)

    def ExpandEnvironmentStrings(self, value):
        for variable, expanded in self.environment.items():
            value = value.replace(variable, expanded)
        return value


class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ccguard-win-install-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "package"
        self.package.mkdir()
        for name in installer.PAYLOAD:
            (self.package / name).write_text(name, encoding="utf-8")
        self.prefix = self.root / "installed"
        self.app_dir = self.prefix / "lib" / "ccguard"
        self.bin_dir = self.prefix / "bin"
        self.manifest = self.app_dir / "manifest.json"
        self.python = Path(sys.executable)
        self.registry = Registry()
        registry = patch.dict(sys.modules, {"winreg": self.registry})
        registry.start()
        self.addCleanup(registry.stop)

    def install(self, modify_path=True):
        return installer.install(self.package, self.prefix, self.python, modify_path)

    def installed_bytes(self):
        return {str(path.relative_to(self.prefix)): path.read_bytes()
                for path in self.prefix.rglob("*") if path.is_file()}

    def manifest_data(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def mark_legacy(self, path_modified):
        previous = self.manifest_data()
        previous.pop("path_registration")
        previous.pop("path_registration_unknown")
        previous["path_modified"] = path_modified
        self.manifest.write_text(json.dumps(previous), encoding="utf-8")

    def test_preflight_rejects_last_wrapper_conflict_before_touching_payload(self):
        self.bin_dir.mkdir(parents=True)
        conflict = self.bin_dir / "ccguard-kill.cmd"
        identical = installer.shim(self.python, self.app_dir / "ccguard.py", "kill")
        conflict.write_bytes(identical)
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.app_dir.exists())
        self.assertEqual(conflict.read_bytes(), identical)
        self.assertEqual(self.registry.writes, [])

    def test_missing_payload_or_invalid_manifest_stops_without_writes(self):
        (self.package / "VERSION").unlink()
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.prefix.exists())
        (self.package / "VERSION").write_text("2.0", encoding="utf-8")
        self.app_dir.mkdir(parents=True)
        self.manifest.write_text("{invalid", encoding="utf-8")
        before = self.installed_bytes()
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(self.installed_bytes(), before)
        self.assertEqual(self.registry.writes, [])

    def test_preflight_rejects_reparse_point_in_managed_directory(self):
        lstat = Path.lstat

        def reparse(path, *args, **kwargs):
            if path == self.app_dir.parent:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return lstat(path, *args, **kwargs)

        with patch.object(type(self.app_dir.parent), "lstat", reparse), self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.prefix.exists())
        self.assertEqual(self.registry.writes, [])

    def test_owned_path_is_idempotent_preserved_through_no_path_and_removed_on_uninstall(self):
        original = self.registry.value
        expected = f"{original[0]};{self.bin_dir}", original[1]
        self.assertIsNone(self.install()[1])
        self.install()
        self.install(modify_path=False)
        self.assertEqual(self.registry.writes, [expected])
        self.assertEqual(self.manifest_data()["path_registration"]["entry"], str(self.bin_dir))
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, original)
        self.assertFalse(self.manifest.exists())

    def test_preexisting_environment_variable_entry_is_not_claimed(self):
        self.registry.environment["%MY_CCGUARD%"] = str(self.prefix)
        original = r'%MY_CCGUARD%\bin;C:\Users\Fixture Space\other', self.registry.REG_EXPAND_SZ
        self.registry.value = original
        self.assertIsNone(self.install()[1])
        self.assertIsNone(self.manifest_data()["path_registration"])
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, original)
        self.assertEqual(self.registry.writes, [])

    def test_missing_owned_path_can_be_reregistered_and_missing_value_restored(self):
        self.registry.value = None, None
        self.install()
        self.registry.value = None, None
        self.install()
        self.assertEqual(self.registry.value, (str(self.bin_dir), self.registry.REG_SZ))
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, (None, None))

    def test_failed_path_addition_does_not_make_later_manual_addition_owned(self):
        self.registry.deny_write = True
        self.assertIn("未能自动修改 PATH", self.install()[1])
        self.assertIsNone(self.manifest_data()["path_registration"])
        manual = str(self.bin_dir), self.registry.REG_SZ
        self.registry.value = manual
        self.registry.deny_write = False
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, manual)

    def test_upgrade_preserves_ambiguous_legacy_path_regardless_of_old_flag(self):
        for old_flag in (False, True):
            with self.subTest(old_flag=old_flag):
                self.install(modify_path=False)
                self.mark_legacy(old_flag)
                original = str(self.bin_dir), self.registry.REG_SZ
                self.registry.value = original
                self.assertIn("无法确认", self.install()[1])
                self.assertIsNone(self.manifest_data()["path_registration"])
                self.assertTrue(self.manifest_data()["path_registration_unknown"])
                with contextlib.redirect_stderr(io.StringIO()) as messages:
                    self.assertEqual(installer.uninstall(self.prefix), [])
                self.assertIn("无法确认", messages.getvalue())
                self.assertEqual(self.registry.value, original)
        self.assertEqual(self.registry.writes, [])

    def test_uninstall_preserves_exact_duplicates_where_identity_is_ambiguous(self):
        self.install()
        raw, kind = self.registry.value
        duplicates = f"{raw};{self.bin_dir}", kind
        self.registry.value = duplicates
        with contextlib.redirect_stderr(io.StringIO()) as messages:
            self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, duplicates)
        self.assertIn("无法确认", messages.getvalue())

    def test_uninstall_removes_exact_owned_entry_but_keeps_other_case_spelling(self):
        original = self.registry.value
        self.install()
        raw, kind = self.registry.value
        manual = str(self.bin_dir).upper()
        self.registry.value = f"{raw};{manual}", kind
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, (f"{original[0]};{manual}", kind))

    def test_manifest_write_failure_restores_path_and_rolls_back_first_install(self):
        original = self.registry.value
        atomic_write = installer.atomic_write

        def reject_manifest(path, data):
            if path == self.manifest:
                raise PermissionError("拒绝提交安装清单")
            atomic_write(path, data)

        with patch.object(installer, "atomic_write", side_effect=reject_manifest), self.assertRaises(PermissionError):
            self.install()
        self.assertFalse(self.prefix.exists())
        self.assertEqual(self.registry.value, original)
        self.assertEqual(len(self.registry.writes), 2)

    def test_manifest_serialization_failure_compensates_path_before_rolling_back_files(self):
        original = self.registry.value
        with patch.object(installer, "manifest_bytes", side_effect=ValueError("清单序列化失败")), \
                self.assertRaisesRegex(ValueError, "清单序列化失败"):
            self.install()
        self.assertFalse(self.prefix.exists())
        self.assertEqual(self.registry.value, original)
        self.assertEqual(len(self.registry.writes), 2)

    def test_uninstall_keeps_new_registry_type_when_removing_last_owned_entry(self):
        self.registry.value = None, None
        self.install()
        self.registry.value = str(self.bin_dir), self.registry.REG_EXPAND_SZ
        self.assertEqual(installer.uninstall(self.prefix), [])
        self.assertEqual(self.registry.value, ("", self.registry.REG_EXPAND_SZ))

    def test_failed_upgrade_restores_prior_files_manifest_and_path(self):
        self.install(modify_path=False)
        before = self.installed_bytes()
        original = self.registry.value
        for name in installer.PAYLOAD:
            (self.package / name).write_text(f"新版 {name}", encoding="utf-8")
        atomic_write = installer.atomic_write

        def reject_manifest(path, data):
            if path == self.manifest:
                raise PermissionError("拒绝提交升级清单")
            atomic_write(path, data)

        with patch.object(installer, "atomic_write", side_effect=reject_manifest), self.assertRaises(PermissionError):
            self.install()
        self.assertEqual(self.installed_bytes(), before)
        self.assertEqual(self.registry.value, original)

    def test_uninstall_path_failure_keeps_installation_available_for_retry(self):
        self.install()
        before = self.installed_bytes()
        original = self.registry.value
        self.registry.deny_write = True
        with self.assertRaises(PermissionError):
            installer.uninstall(self.prefix)
        self.assertEqual(self.installed_bytes(), before)
        self.assertEqual(self.registry.value, original)
        self.registry.deny_write = False
        self.assertEqual(installer.uninstall(self.prefix), [])

    def test_uninstall_file_failure_restores_removed_files_and_path(self):
        self.install()
        before = self.installed_bytes()
        original = self.registry.value
        apply = installer.FileChange.apply

        def reject_removed_file(change, *, reverse=False):
            if not reverse and change.path == self.app_dir / "net_check.py":
                raise PermissionError("拒绝移除安装文件")
            apply(change, reverse=reverse)

        with patch.object(installer.FileChange, "apply", reject_removed_file), self.assertRaises(PermissionError):
            installer.uninstall(self.prefix)
        self.assertEqual(self.installed_bytes(), before)
        self.assertEqual(self.registry.value, original)
        self.assertEqual(installer.uninstall(self.prefix), [])

    def test_rollback_failure_does_not_stop_other_restorations(self):
        self.install(modify_path=False)
        before = self.installed_bytes()
        for name in installer.PAYLOAD:
            (self.package / name).write_text(f"新版 {name}", encoding="utf-8")
        apply = installer.FileChange.apply

        def reject_apply_and_one_rollback(change, *, reverse=False):
            if not reverse and change.path == self.app_dir / "VERSION":
                raise PermissionError("主文件写入失败")
            if reverse and change.path == self.app_dir / "net_check.py":
                raise PermissionError("指定文件回滚失败")
            apply(change, reverse=reverse)

        with patch.object(installer.FileChange, "apply", reject_apply_and_one_rollback), \
                self.assertRaisesRegex(ValueError, "主文件写入失败.*指定文件回滚失败"):
            self.install(modify_path=False)
        after = self.installed_bytes()
        self.assertNotEqual(after.pop(os.path.join("lib", "ccguard", "net_check.py")),
                            before.pop(os.path.join("lib", "ccguard", "net_check.py")))
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
