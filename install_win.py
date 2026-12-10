#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CCGuard 的 Windows 安装器：复制程序、生成 .cmd 入口、登记用户 PATH。

与 macOS 版 install.py 的行为对齐：只安装文件与 PATH，不联网、不启动或关闭 Claude。
macOS 专有依赖的替代：
  ~/.local 前缀        -> %LOCALAPPDATA%\\ccguard
  /bin/sh 包装脚本     -> bin\\*.cmd（引号包裹，兼容路径空格）
  .zshrc PATH 区块     -> HKCU\\Environment 的 Path（保留原值类型与用户条目）
  sudoers / 符号链接   -> 不做提权，全部在用户目录内完成
"""
from __future__ import annotations

import argparse
import hashlib
import json
import ntpath
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

APP_ID = "personal-ccguard"
COMMANDS = {
    "ccguard-check": "check",
    "ccguard-cli": "cli",
    "ccguard-desktop": "desktop",
    "ccguard-kill": "kill",
}
PAYLOAD = ("ccguard.py", "ccguard_win.py", "net_check.py", "install_win.py", "VERSION")


# ============================================================================
# 基础工具
# ============================================================================

def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize(entry: str) -> str:
    return ntpath.normcase(ntpath.normpath(entry.strip().strip('"'))).rstrip("\\")


def default_prefix() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ccguard"


def resolve_python(explicit: Optional[str]) -> Path:
    """按 --python、CCGUARD_PYTHON、当前解释器的顺序确定要登记的 Python。"""
    candidate = explicit or os.environ.get("CCGUARD_PYTHON")
    if candidate:
        path = Path(candidate).expanduser()
        if not path.is_file():
            raise ValueError(f"指定的 Python 不存在: {path}")
        return path.resolve()
    return Path(sys.executable).resolve()


def check_python_version(python: Path) -> None:
    try:
        result = subprocess.run(
            [str(python), "-c", "import sys;print('%d.%d' % sys.version_info[:2])"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"无法执行指定的 Python: {exc}") from exc
    text = result.stdout.strip()
    if result.returncode != 0 or not text:
        raise ValueError("指定的 Python 无法运行")
    major, _, minor = text.partition(".")
    if not major.isdigit() or int(major) < 3 or (int(major) == 3 and minor.isdigit() and int(minor) < 9):
        raise ValueError(f"指定的 Python 版本过低: {text}，需要 3.9 及以上")


def python_warning(python: Path) -> Optional[str]:
    """登记的 Python 若在临时目录或工具内置目录，随工具卸载会失效。"""
    text = os.path.normcase(str(python))
    if "workbuddy" in text or (os.sep + "temp" + os.sep) in text:
        return ("警告：当前 Python 位于工具内置或临时目录，卸载/升级该工具后命令会失效。"
                "建议改用 --python 指定长期安装的 python.exe，或设置 CCGUARD_PYTHON。")
    return None


def shim(python: Path, controller: Path, kind: str) -> bytes:
    """生成 .cmd 入口：路径全部加引号，%* 原样转发参数。"""
    text = (
        "@echo off\r\n"
        "setlocal\r\n"
        'set "PYTHONIOENCODING=utf-8"\r\n'
        f'"{python}" -B "{controller}" {kind} %*\r\n'
        "exit /b %errorlevel%\r\n"
    )
    return text.encode("utf-8")


def read_regular_file(path: Path) -> Optional[bytes]:
    """读取受管理文件，拒绝目录、链接和重解析点。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or is_reparse_point(info):
        raise ValueError(f"保留已有链接或非普通文件: {path}")
    return path.read_bytes()


def is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_manifest(path: Path) -> Tuple[Optional[dict], Optional[bytes]]:
    """读取清单及其原始内容，以便验证并进行原子替换。"""
    original = read_regular_file(path)
    if original is None:
        return None, None
    try:
        manifest = json.loads(original.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"安装记录无法解析，已停止: {path}") from exc
    if not isinstance(manifest, dict) or manifest.get("app_id") != APP_ID:
        raise ValueError(f"无法确认现有目录属于本工具: {path.parent}")
    if not isinstance(manifest.get("files"), dict):
        raise ValueError("安装记录缺少有效文件清单")
    return manifest, original


def atomic_write(path: Path, data: bytes) -> None:
    """使用同目录临时文件原子替换目标。"""
    descriptor, temporary = tempfile.mkstemp(prefix=".ccguard-", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class FileChange:
    path: Path
    original: Optional[bytes]
    desired: Optional[bytes]

    def apply(self, *, reverse: bool = False) -> None:
        """核对原始状态，再执行变更或其逆操作。"""
        before, after = (self.desired, self.original) if reverse else (self.original, self.desired)
        if read_regular_file(self.path) != before:
            raise ValueError(f"文件在操作过程中已变化，已保留: {self.path}")
        if before == after:
            return
        if after is None:
            self.path.unlink()
        else:
            atomic_write(self.path, after)


def plan_write(path: Path, data: bytes, registered_digest: Optional[str]) -> FileChange:
    """预检写入目标，确保重新安装仅覆盖已登记或内容相同的文件。"""
    original = read_regular_file(path)
    if original is not None and (registered_digest is None or
                                 (original != data and digest(original) != registered_digest)):
        raise ValueError(f"已有同名文件或本地修改，已保留且停止安装: {path}")
    return FileChange(path, original, data)


def require_directory(path: Path) -> bool:
    """判断托管目录是否存在，拒绝链接或非目录。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or is_reparse_point(info):
        raise ValueError(f"托管目录不是普通目录: {path}")
    return True


@contextmanager
def file_transaction(changes: List[FileChange]):
    """应用已预检的变更，在后续操作失败时逆序恢复。"""
    applied: List[FileChange] = []
    created_dirs: List[Path] = []

    def make_parents(path: Path) -> None:
        if not require_directory(path):
            make_parents(path.parent)
            path.mkdir()
            created_dirs.append(path)

    def apply(change: FileChange) -> None:
        if change.desired is not None:
            make_parents(change.path.parent)
        change.apply()
        if change.desired != change.original:
            applied.append(change)

    try:
        for change in changes:
            apply(change)
        yield apply
    except BaseException as exc:
        rollback_errors = []
        for change in reversed(applied):
            try:
                change.apply(reverse=True)
            except (OSError, ValueError) as error:
                rollback_errors.append(str(error))
        for path in reversed(created_dirs):
            try:
                path.rmdir()
            except OSError:
                pass  # 保留在此期间加入的内容。
        if rollback_errors:
            raise ValueError(f"{exc}；文件回滚未完成: {'；'.join(rollback_errors)}") from exc
        raise


# ============================================================================
# 用户 PATH（注册表）
# ============================================================================

PathValue = Tuple[Optional[str], Optional[int]]
PathChange = Tuple[PathValue, PathValue]


def _read_path_value(key) -> PathValue:
    import winreg

    try:
        raw, kind = winreg.QueryValueEx(key, "Path")
    except FileNotFoundError:
        return None, None
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(raw, str):
        raise ValueError("当前用户 PATH 不是支持的字符串类型")
    return raw, kind


def user_path_value() -> PathValue:
    """获取用户 PATH 的原始文本及注册表类型。"""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return _read_path_value(key)
    except FileNotFoundError:
        return None, None


def write_user_path(before: PathValue, after: PathValue) -> None:
    """复核待修改的 PATH 原值，再同步写入或恢复原先不存在的值。"""
    import winreg

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, access)
    except FileNotFoundError:
        if before != (None, None) or after == (None, None):
            raise
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, access)
    with key as handle:
        if _read_path_value(handle) != before:
            raise ValueError("用户 PATH 在操作期间已变化，已保留当前值")
        raw, kind = after
        if raw is None:
            winreg.DeleteValue(handle, "Path")
        else:
            winreg.SetValueEx(handle, "Path", 0, kind, raw)


def _path_matches(entries: List[str], kind: Optional[int], entry: str) -> bool:
    import winreg

    if kind == winreg.REG_EXPAND_SZ:
        entries = [winreg.ExpandEnvironmentStrings(item) for item in entries]
    target = normalize(entry)
    return any(normalize(item) == target for item in entries)


def register_path(entry: str, registration: Optional[dict], unknown: bool
                  ) -> Tuple[Optional[dict], bool, Optional[str], Optional[PathChange]]:
    """仅认领工具实际新增的 PATH 原始条目，返回可用于回滚的变更。"""
    import winreg

    try:
        if ";" in entry:
            raise ValueError("目录路径含有 PATH 分隔符")
        before = user_path_value()
        raw, kind = before
        entries = raw.split(";") if raw else []
        if registration and entries.count(entry) == 1:
            return registration, False, None, None
        if _path_matches(entries, kind, entry):
            unknown = unknown or registration is not None
            warning = f"无法确认现有 PATH 条目的归属，已保留: {entry}" if unknown else None
            return None, unknown, warning, None
        after = ";".join(entries + [entry]), winreg.REG_SZ if kind is None else kind
        write_user_path(before, after)
        return {"entry": entry, "created_value": raw is None}, False, None, (before, after)
    except (OSError, ValueError) as exc:
        return registration, unknown, f"未能自动修改 PATH（{exc}）；可手动把 {entry} 加入用户 PATH。", None


def unregister_path(entry: str, registration: Optional[dict], unknown: bool
                    ) -> Tuple[Optional[str], Optional[PathChange]]:
    """仅移除唯一匹配的已登记原始条目，保留无法确认归属的路径。"""
    if registration is None and not unknown:
        return None, None
    try:
        before = user_path_value()
    except (OSError, ValueError):
        if registration is not None:
            raise
        return f"旧版未记录 PATH 归属，已保留可能存在的条目: {entry}", None
    raw, kind = before
    entries = raw.split(";") if raw else []
    if registration is not None and entries.count(entry) == 1:
        import winreg

        entries.remove(entry)
        if not entries and registration["created_value"] and kind == winreg.REG_SZ:
            after = (None, None)
        else:
            after = (";".join(entries), kind)
        write_user_path(before, after)
        return None, (before, after)
    if _path_matches(entries, kind, entry):
        return f"无法确认现有 PATH 条目的归属，已保留: {entry}", None
    return None, None


def rollback_path(change: Optional[PathChange], failure: BaseException) -> None:
    """恢复本轮 PATH 变更，若用户同时修改则保留其当前值并提示。"""
    if change is not None:
        before, after = change
        try:
            write_user_path(after, before)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{failure}；PATH 回滚未完成: {exc}") from failure


# ============================================================================
# 安装与卸载
# ============================================================================

def installation_paths(prefix: Path) -> Tuple[Path, Path]:
    """检查托管路径的目录边界。"""
    app_dir = prefix / "lib" / "ccguard"
    bin_dir = prefix / "bin"
    for directory in (prefix, app_dir.parent, app_dir, bin_dir):
        require_directory(directory)
    return app_dir, bin_dir


def previous_registration(manifest: dict, bin_dir: Path) -> Tuple[Optional[dict], bool]:
    """校验 PATH 记录。旧的安装选项无法证明哪一项由工具添加。"""
    registration = manifest.get("path_registration")
    if registration is not None and (not isinstance(registration, dict) or
                                     registration.get("entry") != str(bin_dir) or
                                     type(registration.get("created_value")) is not bool):
        raise ValueError("安装记录包含无效的 PATH 归属")
    unknown = manifest.get("path_registration_unknown", "path_registration" not in manifest)
    if type(unknown) is not bool:
        raise ValueError("安装记录包含无效的 PATH 归属")
    return registration, unknown


def validate_file_records(manifest: dict) -> None:
    """限制清单的文件范围与摘要格式。"""
    allowed = {f"lib/ccguard/{name}" for name in PAYLOAD} | {f"bin/{name}.cmd" for name in COMMANDS}
    if set(manifest["files"]) - allowed:
        raise ValueError("安装记录含未知路径，已停止")
    if any(not isinstance(value, str) or len(value) != 64 for value in manifest["files"].values()):
        raise ValueError("安装记录含无效文件摘要，已停止")


def manifest_bytes(manifest: dict) -> bytes:
    """将清单序列化为 UTF-8 字节。"""
    return (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def install(package: Path, prefix: Path, python: Path, modify_path: bool) -> Tuple[List[str], Optional[str]]:
    """预检所有目标后安装；失败时恢复之前的文件及 PATH。"""
    app_dir, bin_dir = installation_paths(prefix)
    manifest_path = app_dir / "manifest.json"
    previous, original_manifest = read_manifest(manifest_path)
    if previous is None and app_dir.exists() and any(app_dir.iterdir()):
        raise ValueError(f"目标目录已有未识别内容，未覆盖: {app_dir}")
    if previous is not None:
        validate_file_records(previous)
        registration, unknown = previous_registration(previous, bin_dir)
    else:
        registration, unknown = None, False
    hashes = previous["files"] if previous is not None else {}
    payload = {}
    for name in PAYLOAD:
        source = package / name
        data = read_regular_file(source)
        if data is None:
            raise ValueError(f"安装包缺少文件: {source}")
        payload[f"lib/ccguard/{name}"] = data
    version = payload["lib/ccguard/VERSION"].decode("utf-8").strip()
    payload.update({f"bin/{name}.cmd": shim(python, app_dir / "ccguard.py", kind)
                    for name, kind in COMMANDS.items()})
    writes = [plan_write(prefix / relative, data, hashes.get(relative))
              for relative, data in payload.items()]
    manifest = {
        "app_id": APP_ID, "version": version, "prefix": str(prefix), "python": str(python),
        "files": {relative: digest(data) for relative, data in payload.items()},
    }
    warning, path_change = None, None
    with file_transaction(writes) as apply:
        try:
            if modify_path:
                registration, unknown, warning, path_change = register_path(str(bin_dir), registration, unknown)
            manifest.update(path_registration=registration, path_registration_unknown=unknown)
            apply(FileChange(manifest_path, original_manifest, manifest_bytes(manifest)))
        except BaseException as exc:
            rollback_path(path_change, exc)
            raise
    return [str(bin_dir / f"{name}.cmd") for name in COMMANDS], warning


def uninstall(prefix: Path) -> List[str]:
    """仅卸载已登记且未修改的文件和明确由工具添加的 PATH 项。"""
    app_dir, bin_dir = installation_paths(prefix)
    manifest_path = app_dir / "manifest.json"
    manifest, original_manifest = read_manifest(manifest_path)
    if manifest is None:
        return []
    validate_file_records(manifest)
    registration, unknown = previous_registration(manifest, bin_dir)
    preserved: List[str] = []
    removals: List[FileChange] = []
    for relative, expected in manifest["files"].items():
        path = prefix / relative
        try:
            original = read_regular_file(path)
        except ValueError:
            preserved.append(str(path))
            continue
        if original is None:
            continue
        if digest(original) != expected:
            preserved.append(str(path))
        else:
            removals.append(FileChange(path, original, None))
    warning, path_change = None, None
    try:
        warning, path_change = unregister_path(str(bin_dir), registration, unknown)
        manifest.pop("path_modified", None)
        manifest.update(path_registration=None, path_registration_unknown=False)
        desired_manifest = manifest_bytes(manifest) if preserved else None
        removals.append(FileChange(manifest_path, original_manifest, desired_manifest))
        with file_transaction(removals):
            pass
    except BaseException as exc:
        rollback_path(path_change, exc)
        raise
    if warning:
        print(warning, file=sys.stderr)
    return preserved


# ============================================================================
# 命令行入口
# ============================================================================

@contextmanager
def installation_lock():
    """避免同一用户的安装和卸载同时使用共享 PATH。"""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    user = digest(os.fsencode(normalize(str(Path.home()))))[:24]
    handle = kernel.CreateMutexW(None, False, f"Global\\CCGuardInstaller-{user}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        state = kernel.WaitForSingleObject(handle, 0)
        if state == 0x102:  # WAIT_TIMEOUT
            raise ValueError("同一用户已有 CCGuard 安装或卸载任务运行")
        if state not in (0, 0x80):  # WAIT_OBJECT_0 或 WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def main(arguments: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="安装/卸载 CCGuard（Windows）；不会运行网络检查或操作 Claude")
    parser.add_argument("--uninstall", action="store_true", help="卸载本工具")
    parser.add_argument("--prefix", type=Path, default=default_prefix(),
                        help="安装目录，默认 %LOCALAPPDATA%\\ccguard")
    parser.add_argument("--no-path", action="store_true",
                        help="不修改用户 PATH，手动把 PREFIX\\bin 加入 PATH")
    parser.add_argument("--python", default=None,
                        help="登记到 .cmd 入口的 Python 路径；默认用 CCGUARD_PYTHON 或当前解释器")
    args = parser.parse_args(arguments)
    if sys.platform != "win32":
        print("此安装器仅用于 Windows。", file=sys.stderr)
        return 1
    if sys.version_info < (3, 9):
        print("需要 Python 3.9 或以上版本。", file=sys.stderr)
        return 1
    try:
        prefix = args.prefix.expanduser().resolve()
        if args.uninstall:
            with installation_lock():
                preserved = uninstall(prefix)
            if preserved:
                print("已移除未修改的工具文件；以下本地修改已保留:\n" + "\n".join(preserved))
                return 1
            print("已卸载 CCGuard；Claude 应用、登录信息和对话数据未改动。")
            return 0
        python = resolve_python(args.python)
        check_python_version(python)
        with installation_lock():
            installed, warning = install(Path(__file__).resolve().parent, prefix,
                                         python, not args.no_path)
        print("已安装（仅复制文件和设置 PATH，未运行网络检查或 Claude）:\n" + "\n".join(installed))
        if warning:
            print(warning)
        elif not args.no_path:
            print("请新开一个命令提示符窗口，使 PATH 生效；也可直接用完整路径调用。")
        note = python_warning(python)
        if note:
            print(note)
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"操作未完成: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
