#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CCGuard 的 Windows 实现（仅标准库与系统自带命令）。

对应 ccguard.py 的四个子命令，替换 macOS 专有依赖：
codesign -> Authenticode 签名校验；
launchctl / sfltool -> 用户启动项检查；
libproc / ps -> WMI(CIM) 进程枚举与 tasklist 存活探测；
osascript / SIGTERM -> taskkill 正常退出与强制清理。

行为与 macOS 版保持一致：检查结果由用户确认，默认不启动；
PASS / FAIL / WARN 都展示，只有检查被中断或程序异常才取消启动。
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

NET_CHECK = Path(__file__).resolve().with_name("net_check.py")
GRACE_SECONDS = 5.0
KILL_WAIT_SECONDS = 8.0
QUIET_SECONDS = 3.0
POLL_SECONDS = 0.5
PS_TIMEOUT = 30.0


# ============================================================================
# PowerShell 调用与文本工具
# ============================================================================

def ps_literal(value: str) -> str:
    """把 Python 字符串转成 PowerShell 单引号字面量，避免路径空格和引号问题。"""
    return "'" + value.replace("'", "''") + "'"


def powershell(script: str, timeout: float = PS_TIMEOUT) -> subprocess.CompletedProcess:
    """用 EncodedCommand 执行 PowerShell，规避命令行引号转义与空格路径问题。"""
    preamble = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8\n"
    encoded = base64.b64encode((preamble + script).encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        capture_output=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )


def confirm_launch(label: str) -> bool:
    while True:
        try:
            answer = input(f"是否启动 {label}？[y/N] ").strip().lower()
        except EOFError:
            return False
        if answer in ("", "n"):
            return False
        if answer == "y":
            return True
        print("请输入 y 或 n；直接回车为 n。", flush=True)


# ============================================================================
# 网络检查
# ============================================================================

def check_network(arguments: List[str]) -> int:
    """只运行网络检查，保持输出与参数；不询问或操作 Claude。"""
    if not NET_CHECK.is_file():
        print(f"找不到网络检查脚本: {NET_CHECK}", file=sys.stderr)
        return 1
    result = subprocess.run([sys.executable, "-B", str(NET_CHECK), *arguments], check=False)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


# ============================================================================
# 定位 Claude Desktop 与签名核验
# ============================================================================

def desktop_candidates() -> List[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    program_files = Path(os.environ.get("ProgramFiles", ""))
    program_files_x86 = Path(os.environ.get("ProgramFiles(x86)", ""))
    layouts = [
        ("AnthropicClaude", "claude.exe"),
        ("Programs", "claude", "Claude.exe"),
        ("Programs", "Claude", "Claude.exe"),
        ("Claude", "Claude.exe"),
    ]
    candidates: List[Path] = []
    for root in (local, program_files, program_files_x86):
        if not str(root):
            continue
        candidates.extend(root.joinpath(*layout) for layout in layouts)
    return candidates


UNINSTALL_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $roots=@(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')
  $hits=@(Get-ItemProperty $roots -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -match '(?i)claude' } |
    ForEach-Object { $_.InstallLocation; $_.DisplayIcon })
  $hits | Where-Object { $_ } | ForEach-Object { [string]$_ }
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def _clean_registry_path(text: str) -> Optional[Path]:
    cleaned = text.strip().strip('"').strip()
    if not cleaned:
        return None
    # DisplayIcon 常见形式是 "C:\...\claude.exe,0"。
    if "," in cleaned:
        cleaned = cleaned.rsplit(",", 1)[0].strip().strip('"')
    return Path(cleaned)


def registry_desktop_paths() -> List[Path]:
    try:
        result = powershell(UNINSTALL_SCRIPT, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    found: List[Path] = []
    for line in result.stdout.splitlines():
        candidate = _clean_registry_path(line)
        if candidate is None:
            continue
        if candidate.suffix.lower() == ".exe" and candidate.is_file():
            found.append(candidate)
        elif candidate.is_dir():
            for name in ("claude.exe", "Claude.exe"):
                executable = candidate / name
                if executable.is_file():
                    found.append(executable)
                    break
    return found


def find_desktop() -> Optional[Path]:
    """按固定候选路径与卸载注册表定位 Desktop；不做通配搜索。"""
    for path in desktop_candidates():
        if path.is_file():
            return path
    for path in registry_desktop_paths():
        if path.is_file():
            return path
    return None


SIGNATURE_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $s = Get-AuthenticodeSignature -LiteralPath __PATH__
  if ($s.Status -ne 'Valid') { Write-Output ('INVALID|' + $s.Status); exit 0 }
  $subject = if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { '' }
  Write-Output ('VALID|' + $subject)
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def verify_signature(executable: Path) -> None:
    script = SIGNATURE_SCRIPT.replace("__PATH__", ps_literal(str(executable)))
    try:
        result = powershell(script, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Claude Desktop 签名核验超时，已取消启动。") from exc
    except OSError as exc:
        raise RuntimeError("无法执行 Claude Desktop 签名核验，已取消启动。") from exc
    text = result.stdout.strip()
    if not text.startswith("VALID|"):
        raise RuntimeError(f"Claude Desktop 签名或发布者核验失败（{text or '无结果'}），已取消启动。")
    subject = text.split("|", 1)[1]
    if "anthropic" not in subject.lower():
        raise RuntimeError("Claude Desktop 的签名发布者不是 Anthropic，已取消启动。")


# ============================================================================
# 启动
# ============================================================================

def launch(kind: str, arguments: List[str]) -> int:
    if not NET_CHECK.is_file():
        print(f"找不到网络检查脚本: {NET_CHECK}", file=sys.stderr)
        return 1
    # 不改变 cwd，Claude CLI 仍从用户当前项目目录启动。
    result = subprocess.run([sys.executable, "-B", str(NET_CHECK)], check=False)
    if result.returncode not in (0, 1, 2):
        print("网络检查被中断或未正常完成，已取消启动。", file=sys.stderr)
        return 1
    label = "Claude CLI" if kind == "cli" else "Claude Desktop"
    if kind == "desktop":
        target = find_desktop()
        print(f"桌面启动目标（探测）: {target or '未找到'}", flush=True)
    if os.environ.get("CCGUARD_STRICT") == "1" and result.returncode != 0:
        print("严格模式：网络检查未全部通过，已取消启动。", file=sys.stderr)
        return 1
    if not confirm_launch(label):
        print("已取消启动。", flush=True)
        return 0
    return launch_cli(arguments) if kind == "cli" else launch_desktop(arguments)


def launch_cli(arguments: List[str]) -> int:
    command = shutil.which("claude")
    if not command:
        print("未找到 claude，请先安装 Claude CLI。", file=sys.stderr)
        return 127
    path = Path(command)
    if path.suffix.lower() in (".cmd", ".bat"):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        argv = [comspec, "/d", "/c", str(path), *arguments]
    else:
        argv = [str(path), *arguments]
    # Windows 无法用 exec 替换当前进程，改为等待子进程并透传退出码。
    return subprocess.run(argv, cwd=os.getcwd(), check=False).returncode


def launch_desktop(arguments: List[str]) -> int:
    executable = find_desktop()
    if executable is None:
        print("未找到 Claude Desktop；请从 https://claude.ai/download 安装后重试。",
              file=sys.stderr)
        return 127
    verify_signature(executable)
    subprocess.Popen([str(executable), *arguments], cwd=str(executable.parent))
    print(f"已启动: {executable}", flush=True)
    return 0


# ============================================================================
# 进程枚举与清理
# ============================================================================

@dataclass(frozen=True)
class WinProcess:
    pid: int
    ppid: int
    name: str
    executable: str
    cmdline: str
    created: int

    @property
    def identity(self) -> Tuple[int, int]:
        # 每次发信号前核对 PID 与创建时间，避免 PID 复用误杀。
        return self.pid, self.created


SNAPSHOT_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $rows=@(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '(?i)^claude\.exe$' -or
    ($_.Name -match '(?i)^node\.exe$' -and $_.CommandLine -match '(?i)claude') -or
    ($_.Name -match '(?i)^cmd\.exe$' -and $_.CommandLine -match '(?i)claude')
  } | Select-Object @{n='pid';e={[int]$_.ProcessId}},
    @{n='ppid';e={[int]$_.ParentProcessId}},
    @{n='name';e={[string]$_.Name}},
    @{n='exe';e={[string]$_.ExecutablePath}},
    @{n='cmd';e={[string]$_.CommandLine}},
    @{n='created';e={ if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() } else { [int64]0 } }})
  $rows | ConvertTo-Json -Compress -Depth 3
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def snapshot_processes() -> Dict[int, WinProcess]:
    try:
        result = powershell(SNAPSHOT_SCRIPT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"无法枚举进程: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise RuntimeError("无法枚举进程，停止清理")
    text = result.stdout.strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError("无法解析进程列表，停止清理") from exc
    rows = data if isinstance(data, list) else [data]
    processes: Dict[int, WinProcess] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        processes[pid] = WinProcess(
            pid=pid,
            ppid=int(row.get("ppid") or 0),
            name=str(row.get("name") or ""),
            executable=str(row.get("exe") or ""),
            cmdline=str(row.get("cmd") or ""),
            created=int(row.get("created") or 0),
        )
    return processes


def _is_under(path: str, root: Path) -> bool:
    try:
        base = os.path.normcase(os.path.abspath(str(root)))
        target = os.path.normcase(os.path.abspath(path))
    except (OSError, ValueError):
        return False
    return target == base or target.startswith(base + os.sep)


def classify(process: WinProcess, desktop_root: Optional[Path]) -> str:
    if process.executable and desktop_root is not None and _is_under(process.executable, desktop_root):
        return "desktop"
    name = process.name.lower()
    if name == "claude.exe":
        return "cli"
    if name == "node.exe" and "claude" in process.cmdline.lower():
        return "cli"
    return ""


def protected_pids(processes: Dict[int, WinProcess]) -> Set[int]:
    protected = {0, 4}
    pid = os.getpid()
    while pid not in protected:
        protected.add(pid)
        process = processes.get(pid)
        if process is None:
            break
        pid = process.ppid
    return protected


def compute_targets(processes: Dict[int, WinProcess], tracked: Dict[int, WinProcess],
                    desktop_root: Optional[Path], protected: Set[int]) -> Dict[int, WinProcess]:
    targets: Dict[int, WinProcess] = {}
    for pid, process in processes.items():
        if pid in protected:
            continue
        if classify(process, desktop_root):
            targets[pid] = process
        elif pid in tracked and process.identity == tracked[pid].identity:
            targets[pid] = process
    changed = True
    while changed:
        changed = False
        for pid, process in processes.items():
            if pid in targets or pid in protected:
                continue
            if process.ppid in targets:
                targets[pid] = process
                changed = True
    return targets


def pid_alive(pid: int) -> bool:
    try:
        result = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV", "/FI", f"PID eq {pid}"],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return f'"{pid}"' in result.stdout


def taskkill(pid: int, force: bool) -> bool:
    command = ["taskkill", "/PID", str(pid), "/T"]
    if force:
        command.append("/F")
    try:
        result = subprocess.run(command, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode == 0:
        return True
    print(f"无法终止 PID {pid}（返回码 {result.returncode}）；可能需要管理员权限。",
          file=sys.stderr)
    return False


def wait_for_exit(tracked: Dict[int, WinProcess], seconds: float,
                  force: bool = False) -> Dict[int, WinProcess]:
    deadline = time.monotonic() + seconds
    history = dict(tracked)
    quiet_since = None
    while True:
        alive = {pid: process for pid, process in history.items() if pid_alive(pid)}
        now = time.monotonic()
        if alive:
            quiet_since = None
            if force:
                for pid in alive:
                    taskkill(pid, force=True)
            if now >= deadline:
                return alive
        else:
            if quiet_since is None:
                quiet_since = now
            if now - quiet_since >= QUIET_SECONDS:
                return {}
        time.sleep(POLL_SECONDS)


STARTUP_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $hits=@()
  $run='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  if (Test-Path $run) {
    (Get-ItemProperty $run).PSObject.Properties | Where-Object {
      $_.Name -notlike 'PS*' -and (($_.Name + ' ' + [string]$_.Value) -match '(?i)claude')
    } | ForEach-Object { $hits += ('注册表 Run: ' + $_.Name) }
  }
  $startup=[Environment]::GetFolderPath('Startup')
  Get-ChildItem -LiteralPath $startup -Filter '*.lnk' -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '(?i)claude' } |
    ForEach-Object { $hits += ('启动文件夹: ' + $_.Name) }
  if ($hits.Count -eq 0) { 'NONE' } else { $hits -join "`n" }
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def read_startup_state() -> Tuple[str, List[str]]:
    try:
        result = powershell(STARTUP_SCRIPT, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "[WARN] 开机启动项: 未确认", ["无法读取开机启动项"]
    if result.returncode != 0:
        return "[WARN] 开机启动项: 未确认", [f"开机启动项读取失败（返回码 {result.returncode}）"]
    text = result.stdout.strip()
    if not text or text == "NONE":
        return "[OK] 开机启动项: 未发现 Claude 启动项", []
    entries = [line.strip() for line in text.splitlines() if line.strip()]
    detail = "⚠️ 检测到 Claude 开机自启项，建议到「设置 → 应用 → 启动」中关闭：\n  - "
    return detail + "\n  - ".join(entries), []


def terminate(targets: Dict[int, WinProcess]) -> int:
    if targets:
        print(f"请求正常退出 Claude（含关联进程共 {len(targets)} 个），"
              f"最多等待 {GRACE_SECONDS:g} 秒…", flush=True)
    else:
        print(f"暂未发现 Claude 进程，继续观察 {QUIET_SECONDS:g} 秒…", flush=True)
    for process in targets.values():
        taskkill(process.pid, force=False)
    remaining = wait_for_exit(targets, GRACE_SECONDS, force=False)
    if remaining:
        print(f"发现 {len(remaining)} 个残留进程，强制清理并观察重新出现的进程…", flush=True)
        for pid in remaining:
            taskkill(pid, force=True)
        remaining = wait_for_exit({**targets, **remaining}, KILL_WAIT_SECONDS, force=True)
    label, errors = read_startup_state()
    print(label, flush=True)
    for error in errors:
        print(error, file=sys.stderr)
    if remaining:
        print("仍有残留 PID: " + ", ".join(map(str, sorted(remaining))), file=sys.stderr)
        return 1
    if errors:
        print("进程已清理，但启动项或归属仍有未确认项。", file=sys.stderr)
        return 2
    print(f"当前用户可识别的 Claude 进程连续 {QUIET_SECONDS:g} 秒未检出。", flush=True)
    return 0


def kill_claude(dry_run: bool = False) -> int:
    try:
        processes = snapshot_processes()
    except RuntimeError as exc:
        print(f"{exc}；请确认 WMI 服务可用，或以当前用户身份重试。", file=sys.stderr)
        return 2
    desktop = find_desktop()
    desktop_root = desktop.parent if desktop is not None else None
    protected = protected_pids(processes)
    targets = compute_targets(processes, {}, desktop_root, protected)
    if dry_run:
        for process in sorted(targets.values(), key=lambda item: item.pid):
            kind = classify(process, desktop_root) or "child"
            print(f"PID {process.pid} [{kind}]: {process.executable or process.name}")
        label, errors = read_startup_state()
        print(label, flush=True)
        for error in errors:
            print(error, file=sys.stderr)
        print("仅预览，未发送退出请求或信号。")
        return 2 if errors else 0
    return terminate(targets)


# ============================================================================
# 入口
# ============================================================================

def main_windows(kind: str, forwarded: List[str]) -> int:
    try:
        if kind == "check":
            return check_network(forwarded)
        if kind == "kill":
            if forwarded not in ([], ["--dry-run"]):
                print("用法: ccguard-kill [--dry-run]", file=sys.stderr)
                return 2
            return kill_claude(dry_run=bool(forwarded))
        return launch(kind, forwarded)
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"操作未完成: {exc}", file=sys.stderr)
        return 1
