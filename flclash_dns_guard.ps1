<#
  文件：flclash_dns_guard.ps1
  说明：FlClash 启动包装脚本。启动 FlClash 并等待 TUN 就绪后，把物理网卡的 DNS
        临时指向内核 DNS 地址；FlClash 退出（或被中断）后自动恢复原 DNS 状态。
        目的：解决「网卡 DNS 写死 198.18.0.2，FlClash 一停就全站解析失败」的脆弱环节。
  依赖：Windows PowerShell 5.1+，需管理员权限（修改网卡 DNS 所需）。
  注意：本文件必须以 UTF-8 with BOM 保存，否则 PowerShell 5.1 会按 ANSI 解析导致中文乱码。
#>

[CmdletBinding()]
param(
    # 物理网卡名，留空则自动选取带默认路由的非虚拟网卡
    [string]$InterfaceAlias = '',

    # FlClash 主程序路径，留空则按常见路径与运行中进程推断
    [string]$FlClashExe = '',

    # 等待 TUN 就绪的最长秒数
    [int]$WaitSeconds = 90,

    # TUN 消失持续多少秒判定为代理已关闭（FlClash 关窗口只缩到托盘，TUN 会拆掉）
    [int]$TunGoneSeconds = 10,

    # 只打印将要执行的动作，不修改任何配置、不启动程序
    [switch]$DryRun,
    # FlClash 退出后保留内核 DNS 不恢复（仅调试用，会导致断网）
    [switch]$KeepDns,

    # 只做恢复：读取上次中断留下的状态文件并还原 DNS
    [switch]$Recover
)

$ErrorActionPreference = 'Stop'

$StateDir = Join-Path $env:LOCALAPPDATA 'ccguard'
$StateFile = Join-Path $StateDir 'dns-state.json'

# 虚拟网卡描述关键词，用于把它们排除在物理网卡之外
$VirtualPattern = 'wintun|mihomo|clash|tap-windows|wireguard|openvpn|loopback|bluetooth|virtual|hyper-v|vethernet'

function Test-Admin {
    return ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-TunInterface {
    # 识别 TUN 虚拟网卡：描述或名称命中关键词且处于 Up 状态
    Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        $_.Status -eq 'Up' -and (
            $_.InterfaceDescription -match $VirtualPattern -or
            $_.Name -match 'flclash|mihomo|clash|tun'
        )
    } | Select-Object -First 1
}

function Get-PhysicalInterface {
    param([string]$Alias)

    if ($Alias) {
        $byName = Get-NetAdapter -Name $Alias -ErrorAction SilentlyContinue
        if (-not $byName) { throw "找不到名为 $Alias 的网卡，用 Get-NetAdapter 查看可用名称。" }
        return $byName
    }

    $tun = Get-TunInterface
    $tunIndex = if ($tun) { $tun.ifIndex } else { -1 }

    $candidates = Get-NetAdapter | Where-Object {
        $_.Status -eq 'Up' -and
        $_.ifIndex -ne $tunIndex -and
        $_.InterfaceDescription -notmatch $VirtualPattern -and
        $_.Name -notmatch 'flclash|mihomo|clash|tun'
    }

    foreach ($nic in $candidates) {
        $route = Get-NetRoute -InterfaceIndex $nic.ifIndex -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue
        if ($route) { return $nic }
    }

    throw "没有找到带默认路由的物理网卡，请用 -InterfaceAlias 指定。"
}

function Get-DnsState {
    param([int]$IfIndex)

    $nic = Get-NetAdapter -InterfaceIndex $IfIndex
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($nic.InterfaceGuid)"
    $props = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue

    # EnableDHCP=1 表示 DNS 来自 DHCP，恢复时应交回自动获取而非写回固定地址
    $dhcp = 1
    if ($null -ne $props -and $null -ne $props.EnableDHCP) { $dhcp = [int]$props.EnableDHCP }

    $servers = @((Get-DnsClientServerAddress -InterfaceIndex $IfIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)

    return [pscustomobject]@{
        InterfaceIndex = $IfIndex
        InterfaceAlias = $nic.Name
        InterfaceGuid  = $nic.InterfaceGuid
        EnableDHCP     = $dhcp
        NameServer     = [string]$props.NameServer
        DnsServers     = $servers
    }
}

function Restore-DnsState {
    param($State)

    if ($KeepDns) {
        Write-Host "[跳过] -KeepDns 已指定，保留当前内核 DNS" -ForegroundColor Yellow
        return
    }

    if ($State.EnableDHCP -eq 1) {
        Set-DnsClientServerAddress -InterfaceIndex $State.InterfaceIndex -ResetServerAddresses -ErrorAction Stop
        Write-Host "[恢复] $($State.InterfaceAlias) DNS 已交回 DHCP 自动获取" -ForegroundColor Green
    }
    elseif ($State.DnsServers.Count -gt 0) {
        Set-DnsClientServerAddress -InterfaceIndex $State.InterfaceIndex -ServerAddresses $State.DnsServers -ErrorAction Stop
        Write-Host "[恢复] $($State.InterfaceAlias) DNS 已还原为静态地址 $($State.DnsServers -join ', ')" -ForegroundColor Green
    }
    else {
        Set-DnsClientServerAddress -InterfaceIndex $State.InterfaceIndex -ResetServerAddresses -ErrorAction Stop
        Write-Host "[恢复] $($State.InterfaceAlias) 原状态未知，已交回 DHCP" -ForegroundColor Yellow
    }

    Clear-DnsClientCache -ErrorAction SilentlyContinue
}

function Wait-TunDns {
    param([int]$Seconds)

    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $tun = Get-TunInterface
        if ($tun) {
            $servers = @((Get-DnsClientServerAddress -InterfaceIndex $tun.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)
            if ($servers.Count -gt 0) { return $servers[0] }

            # 网卡已出现但没下发 DNS 时，按 fake-ip 网段惯例取 .2
            $ip = (Get-NetIPAddress -InterfaceIndex $tun.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1).IPAddress
            if ($ip) {
                $parts = $ip.Split('.')
                Write-Host "[提示] TUN 网卡未下发 DNS，按网段推断: $($parts[0]).$($parts[1]).$($parts[2]).2" -ForegroundColor Yellow
                return "$($parts[0]).$($parts[1]).$($parts[2]).2"
            }
        }
        Start-Sleep -Milliseconds 500
    }
    return $null
}

function Resolve-FlClashExe {
    param([string]$Hint)

    # 显式指定的路径若不存在，直接报错而不是静默回退到默认位置
    if ($Hint) {
        if (Test-Path -LiteralPath $Hint) { return (Resolve-Path -LiteralPath $Hint).Path }
        throw "指定的 FlClash 路径不存在：$Hint"
    }

    $candidates = @(
        (Join-Path $env:ProgramFiles 'FlClash\FlClash.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'FlClash\FlClash.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\FlClash\FlClash.exe'),
        (Join-Path $env:LOCALAPPDATA 'FlClash\FlClash.exe')
    )

    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return (Resolve-Path -LiteralPath $c).Path }
    }

    $running = Get-Process -Name 'FlClash' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($running -and $running.Path) { return $running.Path }

    throw "未找到 FlClash.exe，请用 -FlClashExe 指定完整路径。"
}

# ---------- 主流程 ----------

if (-not (Test-Admin)) {
    Write-Host "[错误] 需要管理员权限修改网卡 DNS。" -ForegroundColor Red
    Write-Host "       右键 flclash-start.bat 选择「以管理员身份运行」，或在管理员 PowerShell 里执行。" -ForegroundColor Red
    exit 4
}

# 恢复模式：从状态文件还原，不启动任何程序
if ($Recover) {
    if (-not (Test-Path -LiteralPath $StateFile)) {
        Write-Host "[提示] 没有待恢复的状态文件，无需处理：$StateFile" -ForegroundColor Yellow
        exit 0
    }
    $saved = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    Write-Host "[恢复] 读取状态文件，网卡 $($saved.InterfaceAlias) 原 EnableDHCP=$($saved.EnableDHCP)" -ForegroundColor Cyan
    Restore-DnsState -State $saved
    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    exit 0
}

try {
    $nic = Get-PhysicalInterface -Alias $InterfaceAlias
    $state = Get-DnsState -IfIndex $nic.ifIndex
    $exe = Resolve-FlClashExe -Hint $FlClashExe
}
catch {
    Write-Host "[错误] $($_.Exception.Message)" -ForegroundColor Red
    exit 2
}

Write-Host "网卡: $($state.InterfaceAlias) (ifIndex=$($state.InterfaceIndex))" -ForegroundColor Cyan
Write-Host "当前 DNS: $(if ($state.DnsServers.Count) { $state.DnsServers -join ', ' } else { '(空)' }) | EnableDHCP=$($state.EnableDHCP)" -ForegroundColor Cyan
Write-Host "FlClash: $exe" -ForegroundColor Cyan

if ($DryRun) {
    Write-Host "[DryRun] 未修改任何配置。计划：" -ForegroundColor Yellow
    Write-Host "  1. 启动 FlClash（若未运行），等待 TUN 就绪（最多 $WaitSeconds 秒）"
    Write-Host "  2. 把 $($state.InterfaceAlias) 的 DNS 指向内核地址"
    Write-Host "  3. 等待 FlClash 退出；若 TUN 消失超过 ${TunGoneSeconds} 秒也判定代理已关闭"
    Write-Host "  4. 恢复 DNS：$(if ($state.EnableDHCP -eq 1) { '交回 DHCP 自动获取' } else { '写回 ' + ($state.DnsServers -join ', ') })"
    exit 0
}

$alreadyRunning = $null -ne (Get-Process -Name 'FlClash' -ErrorAction SilentlyContinue)
if ($alreadyRunning) {
    Write-Host "[信息] FlClash 已在运行，脚本将接管并等待其退出。" -ForegroundColor Yellow
}

# 先落盘状态，即使脚本被强行结束，也能用 -Recover 补救
if (-not (Test-Path -LiteralPath $StateDir)) { New-Item -ItemType Directory -Path $StateDir -Force | Out-Null }
$state | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $StateFile -Encoding UTF8

$proc = $null
$switched = $false

try {
    if (-not $alreadyRunning) {
        Write-Host "[启动] FlClash ..." -ForegroundColor Cyan
        # -ArgumentList 为空即可；用 Start-Process 让 GUI 独立运行
        $proc = Start-Process -FilePath $exe -PassThru
        if (-not $proc) {
            $proc = Get-Process -Name 'FlClash' -ErrorAction SilentlyContinue | Select-Object -First 1
        }
    }

    Write-Host "[等待] TUN 网卡就绪 ..." -ForegroundColor Cyan
    if (-not $alreadyRunning) {
        Write-Host "       若 FlClash 启动后停在未连接状态，请在界面点一下开启。" -ForegroundColor Yellow
    }
    $kernelDns = Wait-TunDns -Seconds $WaitSeconds
    if (-not $kernelDns) {
        Write-Host "[失败] ${WaitSeconds}s 内未检测到 TUN 网卡，DNS 未修改。" -ForegroundColor Red
        Write-Host "       常见原因：FlClash 未开启 TUN 模式；或启动后停在未连接状态，需在界面点一下开启。" -ForegroundColor Red
        Write-Host "       确认 FlClash 已连接后重跑本脚本，或加大 -WaitSeconds。" -ForegroundColor Red
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
        exit 3
    }
    Write-Host "[就绪] 内核 DNS 地址: $kernelDns" -ForegroundColor Green

    Write-Host "[切换] $($state.InterfaceAlias) DNS -> $kernelDns" -ForegroundColor Cyan
    Set-DnsClientServerAddress -InterfaceIndex $state.InterfaceIndex -ServerAddresses $kernelDns -ErrorAction Stop
    Clear-DnsClientCache -ErrorAction SilentlyContinue
    $switched = $true

    # 切换后立即验证解析，失败就地回滚，避免留在一个断网状态
    Start-Sleep -Milliseconds 800
    try {
        $null = Resolve-DnsName 'example.com' -Type A -ErrorAction Stop
        Write-Host "[验证] 域名解析正常" -ForegroundColor Green
    }
    catch {
        Write-Host "[失败] 切换后解析异常，立即回滚: $($_.Exception.Message)" -ForegroundColor Red
        Restore-DnsState -State $state
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
        exit 5
    }

    if ($proc) {
        $procId = $proc.Id
    }
    else {
        $procId = $null
    }

    Write-Host "[等待] FlClash 退出后自动恢复 DNS（Ctrl+C 也会恢复）..." -ForegroundColor Cyan

    # 双重判据：进程结束，或 TUN 消失超过阈值。
    # FlClash 关闭窗口只会缩到托盘、进程仍在，但 TUN 已拆除——
    # 此时 DNS 指着已不存在的内核地址，若不处理就是断网。
    $tunGoneSince = $null
    while ($true) {
        $alive = if ($procId) {
            [bool](Get-Process -Id $procId -ErrorAction SilentlyContinue)
        }
        else {
            [bool](Get-Process -Name 'FlClash' -ErrorAction SilentlyContinue)
        }
        if (-not $alive) { break }

        if (Get-TunInterface) {
            $tunGoneSince = $null
        }
        elseif ($null -eq $tunGoneSince) {
            $tunGoneSince = Get-Date
        }
        elseif (((Get-Date) - $tunGoneSince).TotalSeconds -ge $TunGoneSeconds) {
            Write-Host "[提示] TUN 网卡已消失 ${TunGoneSeconds}s，判定代理已关闭，恢复 DNS。" -ForegroundColor Yellow
            break
        }

        Start-Sleep -Seconds 2
    }
}
finally {
    if ($switched) {
        Restore-DnsState -State $state
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "已退出。" -ForegroundColor Cyan
exit 0
