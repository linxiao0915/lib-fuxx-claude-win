<#
  文件：ccguard_dns_selfheal.ps1
  说明：DNS 自愈守护。检测网卡 DNS 是否指向已不存在的 TUN 内核地址，
        是则交回 DHCP 自动获取，避免「FlClash 没开却上不了网」。
        由计划任务 CCGuard DNS Self-Heal 定时调用，也可手工运行。
  依赖：Windows PowerShell 5.1+，需管理员权限。
  注意：本文件必须以 UTF-8 with BOM 保存，否则 PowerShell 5.1 会按 ANSI 解析导致中文乱码。
#>

[CmdletBinding()]
param(
    # 只检查不修改，返回码表示状态：0 正常，1 发现异常（未修复）
    [switch]$CheckOnly,

    # 部署自愈守护：复制脚本到安装目录并注册计划任务
    [switch]$Install,

    # 移除自愈守护的计划任务（不删除脚本文件）
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'

$LogFile = Join-Path $env:LOCALAPPDATA 'ccguard\dns-selfheal.log'
$VirtualPattern = 'wintun|mihomo|clash|tap-windows|wireguard|openvpn|loopback|bluetooth|virtual|hyper-v|vethernet'

function Write-Log {
    param([string]$Message)

    $dir = Split-Path -Parent $LogFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }

    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8

    # 日志只保留最近 200 行，避免无限增长
    $lines = Get-Content -LiteralPath $LogFile -ErrorAction SilentlyContinue
    if ($lines -and $lines.Count -gt 200) {
        $lines | Select-Object -Last 200 | Set-Content -LiteralPath $LogFile -Encoding UTF8
    }
}

function Get-TunInterface {
    Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        $_.Status -eq 'Up' -and (
            $_.InterfaceDescription -match $VirtualPattern -or
            $_.Name -match 'flclash|mihomo|clash|tun'
        )
    } | Select-Object -First 1
}

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Verbose "[错误] 需要管理员权限"
    exit 4
}

$TaskName = 'CCGuard DNS Self-Heal'

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        Write-Host "[OK] 已移除计划任务：$TaskName" -ForegroundColor Green
    }
    else {
        Write-Host "[提示] 未找到计划任务：$TaskName" -ForegroundColor Yellow
    }
    exit 0
}

if ($Install) {
    $dstDir = Join-Path $env:LOCALAPPDATA 'ccguard\lib\ccguard'
    $dst = Join-Path $dstDir 'ccguard_dns_selfheal.ps1'

    if (-not (Test-Path -LiteralPath $dstDir)) {
        New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
    }
    if ($PSCommandPath -ne $dst) {
        Copy-Item -LiteralPath $PSCommandPath -Destination $dst -Force
        Write-Host "[OK] 脚本已复制到 $dst" -ForegroundColor Green
    }

    $user = "$env:USERDOMAIN\$env:USERNAME"
    $start = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')

    # Repetition 只给 Interval、不给 Duration，即为无限重复。
    # 用 New-ScheduledTaskTrigger -RepetitionDuration ([TimeSpan]::MaxValue)
    # 会生成超出 XML 范围的 P99999999DT23H59M59S，报 0x80041318。
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Restore DHCP DNS when it points at a TUN address that no longer exists, so FlClash being closed never breaks name resolution.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>$user</UserId>
    </LogonTrigger>
    <CalendarTrigger>
      <StartBoundary>$start</StartBoundary>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$user</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT2M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "$dst"</Arguments>
    </Exec>
  </Actions>
</Task>
"@

    Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force -ErrorAction Stop | Out-Null

    Write-Host "[OK] 已注册计划任务：$TaskName" -ForegroundColor Green
    Write-Host "     触发：登录时一次，之后每 5 分钟" -ForegroundColor Gray
    Write-Host "     脚本：$dst" -ForegroundColor Gray
    Write-Host "     日志：$LogFile" -ForegroundColor Gray
    exit 0
}

$tun = Get-TunInterface
$problems = @()
foreach ($nic in (Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Up' })) {
    if ($tun -and $nic.ifIndex -eq $tun.ifIndex) { continue }

    $servers = @((Get-DnsClientServerAddress -InterfaceIndex $nic.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)
    if ($servers.Count -eq 0) { continue }

    # fake-ip 段（198.18.0.0/16）只由 TUN 提供。TUN 不在，这些地址必然无人应答。
    $stale = @($servers | Where-Object { $_ -like '198.18.*' })
    if ($stale.Count -gt 0 -and -not $tun) {
        $problems += [pscustomobject]@{
            InterfaceIndex = $nic.ifIndex
            InterfaceAlias = $nic.Name
            Servers        = $servers
            Reason         = 'DNS 指向 TUN 内核地址，但 TUN 网卡不存在'
        }
    }
}

if ($problems.Count -eq 0) {
    Write-Verbose "[正常] 未发现失效的 TUN DNS 配置"
    exit 0
}

foreach ($p in $problems) {
    $msg = '{0} (ifIndex={1}) 当前 DNS {2}：{3}' -f $p.InterfaceAlias, $p.InterfaceIndex, ($p.Servers -join ','), $p.Reason

    if ($CheckOnly) {
        Write-Verbose "[异常] $msg"
        continue
    }

    try {
        Set-DnsClientServerAddress -InterfaceIndex $p.InterfaceIndex -ResetServerAddresses -ErrorAction Stop
        Clear-DnsClientCache -ErrorAction SilentlyContinue
        $after = @((Get-DnsClientServerAddress -InterfaceIndex $p.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)

        if ($after.Count -eq 0 -or ($after | Where-Object { $_ -like '198.18.*' })) {
            Write-Log "[失败] $msg；恢复后仍为 $($after -join ',')"
            Write-Verbose "[失败] $msg"
            exit 1
        }

        Write-Log "[修复] $msg；已交回 DHCP，现为 $($after -join ',')"
        Write-Verbose "[修复] $msg -> $($after -join ',')"
    }
    catch {
        Write-Log "[异常] $msg；恢复失败 $($_.Exception.Message)"
        Write-Verbose "[异常] $($_.Exception.Message)"
        exit 1
    }
}

if ($CheckOnly) { exit 1 }
exit 0
