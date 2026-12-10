#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CCGuard 的 Windows 实现（仅标准库与系统自带命令）。

对应 ccguard.py 的四个子命令，替换 macOS 专有依赖：
codesign -> Authenticode 签名校验；
launchctl / sfltool -> 用户启动项检查；
libproc / ps -> WMI(CIM) 进程枚举、归属及创建时间核验；
osascript / SIGTERM -> taskkill 正常退出与强制清理。

行为与 macOS 版保持一致：检查结果由用户确认，默认不启动；
PASS / FAIL / WARN 都展示，只有检查被中断或程序异常才取消启动。
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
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
        """返回可区分 PID 复用的进程标识。"""
        return self.pid, self.created


SNAPSHOT_SCRIPT = r"""
$ErrorActionPreference='Stop'
try {
  $rows=@(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine,CreationDate |
    Select-Object @{n='pid';e={[int]$_.ProcessId}},
    @{n='ppid';e={[int]$_.ParentProcessId}},
    @{n='name';e={[string]$_.Name}},
    @{n='exe';e={[string]$_.ExecutablePath}},
    @{n='cmd';e={[string]$_.CommandLine}},
    @{n='created';e={ if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() } else { [int64]0 } }})
  @{ sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; rows=$rows } |
    ConvertTo-Json -Compress -Depth 3
} catch {
  Write-Output ('ERROR|' + $_.Exception.Message)
  exit 3
}
"""


def snapshot_processes() -> Tuple[str, Dict[int, WinProcess]]:
    """获取当前用户 SID 及进程快照，保留拓扑以核验关联进程。"""
    try:
        result = powershell(SNAPSHOT_SCRIPT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"无法枚举进程: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise RuntimeError("无法枚举进程，停止清理")
    try:
        data = json.loads(result.stdout)
        sid, rows = data["sid"], data["rows"]
        if not isinstance(sid, str) or not sid or not isinstance(rows, list) or not rows:
            raise ValueError("快照缺少当前用户或进程列表")
        processes = {
            row["pid"]: WinProcess(row["pid"], row["ppid"], row["name"], row["exe"],
                                   row["cmd"], row["created"])
            for row in rows
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("无法解析进程列表，停止清理") from exc
    return sid, processes


def cli_paths() -> Tuple[Set[PureWindowsPath], Set[PureWindowsPath]]:
    """读取已知原生 CLI 和已安装 npm CLI 的确切入口路径。"""
    home = Path.home()
    native_paths = [home / ".local" / "bin" / "claude.exe"]
    npm_dirs = [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "npm"]
    command = shutil.which("claude")
    if command:
        path = Path(command).absolute()
        path_dirs = {Path(entry.strip('"')).absolute() for entry in os.get_exec_path() if entry}
        if path.parent in path_dirs:
            if path.suffix.lower() == ".exe":
                native_paths.append(path)
            elif path.suffix.lower() in (".cmd", ".bat"):
                npm_dirs.append(path.parent)
    versions = home / ".local" / "share" / "claude" / "versions"
    native_paths.extend(path for path in versions.glob("*")
                        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:\.exe)?", path.name, re.IGNORECASE))
    npm_paths = [folder / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
                 for folder in npm_dirs]

    def installed_paths(candidates: List[Path]) -> Set[PureWindowsPath]:
        return {PureWindowsPath(candidate.resolve()) for candidate in candidates if candidate.is_file()}

    return installed_paths(native_paths), installed_paths(npm_paths)


def classify(process: WinProcess, desktop: Optional[PureWindowsPath],
             native_paths: Set[PureWindowsPath], npm_paths: Set[PureWindowsPath]) -> str:
    """通过已核验入口路径识别根进程。"""
    executable = PureWindowsPath(process.executable)
    if not executable.is_absolute():
        return ""
    if desktop is not None and executable == desktop:
        return "desktop"
    if executable in native_paths:
        return "cli"
    if executable.name.lower() == "node.exe":
        # 官方 npm shim 把 cli.js 作为 node 的首个参数。其余参数属于 CLI 本身。
        match = re.match(r'^\s*(?:"[^"]+"|[^\s"]+)\s+(?:"([^"]+)"|([^\s"]+))(?:\s|$)',
                         process.cmdline)
        if match and PureWindowsPath(match[1] or match[2]) in npm_paths:
            return "cli"
    return ""


def protected_pids(processes: Dict[int, WinProcess]) -> Set[int]:
    """保护当前进程和仍与其有真实父子关系的祖先进程。"""
    protected = {0, 4}
    pid = os.getpid()
    while pid not in protected:
        protected.add(pid)
        process = processes.get(pid)
        parent = processes.get(process.ppid) if process else None
        if parent is None or not 0 < parent.created <= process.created:
            break
        pid = parent.pid
    return protected


def compute_targets(processes: Dict[int, WinProcess], tracked: Dict[int, WinProcess],
                    roots: Dict[int, str], protected: Set[int]) -> Dict[int, WinProcess]:
    """选择根进程、仍登记在册的同一进程及其当前后代。"""
    targets: Dict[int, WinProcess] = {}
    for pid, process in processes.items():
        if pid in protected or process.created <= 0:
            continue
        if pid in roots:
            targets[pid] = process
        elif pid in tracked and process.identity == tracked[pid].identity:
            targets[pid] = process
    changed = True
    while changed:
        changed = False
        for pid, process in processes.items():
            if pid in targets or pid in protected or process.created <= 0:
                continue
            parent = targets.get(process.ppid)
            if parent is not None and parent.created <= process.created:
                targets[pid] = process
                changed = True
    return targets


OWNER_SCRIPT = r"""
$ErrorActionPreference='Stop'
$rows=@(Get-CimInstance Win32_Process -Filter '__FILTER__')
$owners=@{}
foreach ($row in $rows) {
  $owner=Invoke-CimMethod -InputObject $row -MethodName GetOwnerSid -ErrorAction SilentlyContinue
  if ($owner -and $owner.ReturnValue -eq 0 -and $row.CreationDate) {
    $owners[[string]$row.ProcessId]=@{ sid=$owner.Sid; created=$row.CreationDate.ToFileTimeUtc() }
  }
}
$owners | ConvertTo-Json -Compress -Depth 3
"""


def process_owners(processes: Dict[int, WinProcess]) -> Dict[int, str]:
    """批量核对候选的创建时间和所有者，返回仍可核验的 SID。"""
    if not processes:
        return {}
    filter_ = " OR ".join(f"ProcessId = {pid:d}" for pid in processes)
    try:
        result = powershell(OWNER_SCRIPT.replace("__FILTER__", filter_), timeout=10)
        if result.returncode != 0:
            return {}
        data = json.loads(result.stdout)
        return {pid: data[str(pid)]["sid"] for pid, process in processes.items()
                if str(pid) in data and data[str(pid)]["created"] == process.created
                and data[str(pid)]["sid"]}
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        return {}


SIGNAL_SCRIPT = r"""
$ErrorActionPreference='Stop'
$target=Get-Process -Id __PID__ -ErrorAction SilentlyContinue
if (-not $target) { 'GONE'; exit 0 }
try {
  # 保留句柄直至 taskkill 返回，阻止切换到复用相同 PID 的另一进程。
  $null=$target.Handle
  $row=Get-CimInstance Win32_Process -Filter 'ProcessId = __PID__'
  if (-not $row -or -not $row.CreationDate -or $row.CreationDate.ToFileTimeUtc() -ne __CREATED__) {
    'GONE'; exit 0
  }
  $owner=Invoke-CimMethod -InputObject $row -MethodName GetOwnerSid
  $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
  if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $sid -or $sid -ne __SID__) {
    'UNVERIFIED'; exit 1
  }
  $arguments=@('/PID', '__PID__')
  if (__FORCE__) { $arguments += '/F' }
  & (Join-Path ([Environment]::SystemDirectory) 'taskkill.exe') @arguments | Out-Null
  if ($LASTEXITCODE -ne 0) { exit 1 }
  'SIGNALED'
} finally {
  $target.Dispose()
}
"""


def signal_if_current(process: WinProcess, sid: str, force: bool) -> None:
    """核验进程仍为同一用户的同一实例，再请求终止单个目标。"""
    if process.pid in (0, 4, os.getpid()) or process.created <= 0:
        return
    script = (SIGNAL_SCRIPT.replace("__PID__", str(process.pid))
              .replace("__CREATED__", str(process.created))
              .replace("__FORCE__", "$true" if force else "$false")
              .replace("__SID__", ps_literal(sid)))
    try:
        result = powershell(script, timeout=10)
        if result.returncode == 0 and result.stdout.strip() in ("SIGNALED", "GONE"):
            return
    except (OSError, subprocess.SubprocessError):
        pass
    print(f"未能确认或终止 PID {process.pid}，将复核其状态。", file=sys.stderr)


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


def verified_targets(processes: Dict[int, WinProcess], tracked: Dict[int, WinProcess],
                     roots: Dict[int, str], protected: Set[int], sid: str,
                     unverified: Set[int]) -> Tuple[Dict[int, WinProcess], Set[int]]:
    """以当前用户的已确认进程构成清理目标，并记录缺少身份的候选。"""
    candidates = compute_targets(processes, tracked, roots, protected)
    owners = process_owners({pid: processes[pid] for pid in candidates.keys() | unverified})
    possible = {pid: process for pid, process in candidates.items() if owners.get(pid) in (sid, None)}
    owned = {pid: process for pid, process in possible.items() if owners.get(pid) == sid}
    targets = compute_targets(owned, tracked, roots, protected)
    unresolved = compute_targets(possible, tracked, roots, protected).keys() - targets.keys()
    unresolved.update(pid for pid in unverified if owners.get(pid) in (sid, None))
    return targets, unresolved


def report_cleanup(remaining: Dict[int, WinProcess], unresolved: Set[int], observed_quiet: bool,
                   startup_state: Tuple[str, List[str]]) -> int:
    """输出启动项及进程观察结果，返回既有的清理状态码。"""
    label, errors = startup_state
    print(label, flush=True)
    for error in errors:
        print(error, file=sys.stderr)
    if unresolved:
        print("进程归属未确认: " + ", ".join(map(str, sorted(unresolved))), file=sys.stderr)
    if remaining:
        print("仍有残留 PID: " + ", ".join(map(str, sorted(remaining))), file=sys.stderr)
        return 1
    if errors or unresolved or not observed_quiet:
        print("启动项或进程清理状态仍有未确认项。", file=sys.stderr)
        return 2
    print(f"当前用户可识别的 Claude 进程连续 {QUIET_SECONDS:g} 秒未检出。", flush=True)
    return 0


def kill_claude(dry_run: bool = False) -> int:
    """仅终止已核验归属的当前用户 Claude 进程，并观察重启和残留。"""
    try:
        return _kill_claude(dry_run)
    except (OSError, RuntimeError) as exc:
        print(f"{exc}；请确认 WMI 服务可用，或以当前用户身份重试。", file=sys.stderr)
        return 2


def _kill_claude(dry_run: bool) -> int:
    desktop = find_desktop()
    desktop_path = PureWindowsPath(desktop.resolve()) if desktop is not None else None
    unverified_desktop = None
    if desktop is not None:
        try:
            verify_signature(desktop)
        except RuntimeError:
            unverified_desktop, desktop_path = desktop_path, None
    native_paths, npm_paths = cli_paths()
    tracked: Dict[int, WinProcess] = {}

    def observe() -> Tuple[str, Dict[int, WinProcess], Dict[int, str], Set[int]]:
        sid, processes = snapshot_processes()
        protected = protected_pids(processes)
        roots = {pid: kind for pid, process in processes.items()
                 if (kind := classify(process, desktop_path, native_paths, npm_paths))}
        for pid in tracked.keys() & processes.keys():
            if tracked[pid].identity != processes[pid].identity:
                del tracked[pid]
        unverified = {pid for pid, process in processes.items() if pid not in protected and (
            (pid in roots and process.created <= 0)
            or (process.name.lower() == "claude.exe" and not process.executable)
            or PureWindowsPath(process.executable) == unverified_desktop
        )}
        targets, unresolved = verified_targets(processes, tracked, roots, protected, sid, unverified)
        tracked.update(targets)
        return sid, targets, roots, unresolved

    sid, targets, roots, unresolved = observe()
    if dry_run:
        for process in sorted(targets.values(), key=lambda item: item.pid):
            kind = roots.get(process.pid, "child")
            print(f"PID {process.pid} [{kind}]: {process.executable or process.name}")
        label, errors = read_startup_state()
        print(label, flush=True)
        for error in errors:
            print(error, file=sys.stderr)
        if unresolved:
            print("进程归属未确认: " + ", ".join(map(str, sorted(unresolved))), file=sys.stderr)
        print("仅预览，未发送退出请求或信号。")
        return 2 if errors or unresolved else 0

    print(f"请求正常退出已核验的 Claude 进程，并连续观察 {QUIET_SECONDS:g} 秒…", flush=True)
    phase_deadline = time.monotonic() + GRACE_SECONDS
    force = False
    attempted: Set[Tuple[int, int]] = set()
    quiet_since = None
    observed_quiet = False
    while True:
        now = time.monotonic()
        if targets or unresolved:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        elif now - quiet_since >= QUIET_SECONDS:
            observed_quiet = True
            break
        if now >= phase_deadline:
            if force:
                break
            force = True
            phase_deadline = now + KILL_WAIT_SECONDS
            attempted.clear()
        for process in targets.values():
            if process.identity not in attempted:
                attempted.add(process.identity)
                signal_if_current(process, sid, force)
        time.sleep(POLL_SECONDS)
        sid, targets, _, unresolved = observe()
    startup_state = read_startup_state()
    if observed_quiet:
        _, targets, _, unresolved = observe()
    return report_cleanup(targets, unresolved, observed_quiet, startup_state)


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
