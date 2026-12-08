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
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ccguard_win import powershell, ps_literal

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
    return os.path.normcase(os.path.normpath(entry.strip())).rstrip("\\")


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


def read_manifest(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"安装记录无法解析，已停止: {path}") from exc
    if not isinstance(manifest, dict) or manifest.get("app_id") != APP_ID:
        raise ValueError(f"无法确认现有目录属于本工具: {path.parent}")
    if not isinstance(manifest.get("files"), dict):
        raise ValueError("安装记录缺少有效文件清单")
    return manifest


def write_if_safe(path: Path, data: bytes, previous: Dict[str, str], relative: str) -> None:
    """重复安装可覆盖未修改文件；本地修改、目录或链接一律保留并停止。"""
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"保留已有链接或非普通文件，未覆盖: {path}")
        current = path.read_bytes()
        if current != data and digest(current) != previous.get(relative):
            raise ValueError(f"已有同名文件或本地修改，已保留且停止安装: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


# ============================================================================
# 用户 PATH（注册表）
# ============================================================================

READ_PATH_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $key=[Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment',$false)
  if ($null -eq $key) { 'KIND=REG_SZ'; 'VALUE='; exit 0 }
  $kind='REG_SZ'
  if ($key.GetValueNames() -contains 'Path') {
    if ($key.GetValueKind('Path') -eq 'ExpandString') { $kind='REG_EXPAND_SZ' }
  }
  $value=$key.GetValue('Path','',[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
  'KIND=' + $kind
  'VALUE=' + [string]$value
  $key.Close()
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""

WRITE_PATH_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $key=[Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment',$true)
  if ($null -eq $key) { throw 'HKCU Environment 键不存在' }
  $kind=[Microsoft.Win32.RegistryValueKind]::__KIND__
  $key.SetValue('Path', __VALUE__, $kind)
  $key.Close()
  'OK'
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def user_path_entries() -> Tuple[List[str], str]:
    result = powershell(READ_PATH_SCRIPT, timeout=20)
    if result.returncode != 0:
        raise ValueError("无法读取当前用户 PATH")
    kind, value = "REG_SZ", ""
    for line in result.stdout.splitlines():
        if line.startswith("KIND="):
            kind = line[5:].strip() or "REG_SZ"
        elif line.startswith("VALUE="):
            value = line[6:]
    return [entry for entry in value.split(";") if entry.strip()], kind


def write_user_path(entries: List[str], kind: str) -> None:
    script = WRITE_PATH_SCRIPT.replace("__VALUE__", ps_literal(";".join(entries))).replace(
        "__KIND__", "ExpandString" if kind == "REG_EXPAND_SZ" else "String")
    result = powershell(script, timeout=20)
    if result.returncode != 0:
        raise ValueError("写入当前用户 PATH 失败（可能被组策略限制）")


def register_path(bin_dir: Path) -> Optional[str]:
    """把 bin 目录加入用户 PATH；返回警告文本，成功返回 None。"""
    try:
        entries, kind = user_path_entries()
        target = normalize(str(bin_dir))
        if target in {normalize(entry) for entry in entries}:
            return None
        write_user_path(entries + [str(bin_dir)], kind)
        return None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return f"未能自动修改 PATH（{exc}）；可手动把 {bin_dir} 加入用户 PATH。"


def unregister_path(bin_dir: Path) -> None:
    entries, kind = user_path_entries()
    target = normalize(str(bin_dir))
    remaining = [entry for entry in entries if normalize(entry) != target]
    if len(remaining) != len(entries):
        write_user_path(remaining, kind)


# ============================================================================
# 安装与卸载
# ============================================================================

def install(package: Path, prefix: Path, python: Path, modify_path: bool) -> Tuple[List[str], Optional[str]]:
    app_dir = prefix / "lib" / "ccguard"
    bin_dir = prefix / "bin"
    manifest_path = app_dir / "manifest.json"
    previous = read_manifest(manifest_path)
    if previous is None and app_dir.exists() and any(app_dir.iterdir()):
        raise ValueError(f"目标目录已有未识别内容，未覆盖: {app_dir}")
    hashes = previous.get("files", {}) if previous else {}
    new_hashes: Dict[str, str] = {}
    for name in PAYLOAD:
        source = package / name
        if not source.is_file():
            raise ValueError(f"安装包缺少文件: {source}")
        data = source.read_bytes()
        relative = f"lib/ccguard/{name}"
        write_if_safe(prefix / relative, data, hashes, relative)
        new_hashes[relative] = digest(data)
    for name, kind in COMMANDS.items():
        data = shim(python, app_dir / "ccguard.py", kind)
        relative = f"bin/{name}.cmd"
        write_if_safe(prefix / relative, data, hashes, relative)
        new_hashes[relative] = digest(data)
    manifest = {
        "app_id": APP_ID,
        "version": (package / "VERSION").read_text(encoding="utf-8").strip(),
        "prefix": str(prefix),
        "python": str(python),
        "files": new_hashes,
        "path_modified": bool(modify_path),
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    warning = register_path(bin_dir) if modify_path else None
    return [str(bin_dir / f"{name}.cmd") for name in COMMANDS], warning


def uninstall(prefix: Path) -> List[str]:
    app_dir = prefix / "lib" / "ccguard"
    manifest_path = app_dir / "manifest.json"
    manifest = read_manifest(manifest_path)
    if manifest is None:
        return []
    allowed = ({f"lib/ccguard/{name}" for name in PAYLOAD}
               | {f"bin/{name}.cmd" for name in COMMANDS})
    if set(manifest["files"]) - allowed:
        raise ValueError("安装记录含未知路径，停止卸载")
    preserved: List[str] = []
    for relative, expected in manifest["files"].items():
        path = prefix / relative
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != expected:
            preserved.append(str(path))
        else:
            path.unlink()
    if manifest.get("path_modified"):
        try:
            unregister_path(prefix / "bin")
        except (OSError, ValueError, subprocess.SubprocessError):
            preserved.append(f"{prefix / 'bin'}（PATH 条目未能自动移除）")
    if not preserved:
        try:
            manifest_path.unlink()
        except OSError:
            preserved.append(str(manifest_path))
    return preserved


# ============================================================================
# 命令行入口
# ============================================================================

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
    prefix = args.prefix.expanduser().resolve()
    try:
        if args.uninstall:
            preserved = uninstall(prefix)
            if preserved:
                print("已移除未修改的工具文件；以下本地修改已保留:\n" + "\n".join(preserved))
                return 1
            print("已卸载 CCGuard；Claude 应用、登录信息和对话数据未改动。")
            return 0
        python = resolve_python(args.python)
        check_python_version(python)
        installed, warning = install(Path(__file__).resolve().parent, prefix,
                                     python, not args.no_path)
        print("已安装（仅复制文件和设置 PATH，未运行网络检查或 Claude）:\n" + "\n".join(installed))
        if warning:
            print(warning)
        else:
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
