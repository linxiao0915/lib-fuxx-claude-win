# CCGuard 防泄漏总开关：一键启用 / 一键关闭 / 状态查询。
#
# 启用（-On）做四件事：把物理网卡 DNS 指向 TUN 内核、禁用物理网卡 IPv6、
# 安装自愈守护任务、验证解析可用。关闭（-Off）逐项还原到原始状态。
#
# 与 flclash_dns_guard.ps1 的分工：那个脚本负责「随 FlClash 启停自动切换」，
# 本脚本负责「手动一键开关」，两者操作同一组网卡设置，不要同时使用。

[CmdletBinding()]
param(
    # 启用防护：接管 DNS、禁用 IPv6、安装守护。要求 TUN 已就绪
    [switch]$On,

    # 关闭防护：恢复 DNS 与 IPv6、移除守护
    [switch]$Off,

    # 只读查看当前状态（默认动作）
    [switch]$Status,

    # 只处理指定网卡。留空则处理全部物理网卡
    [string]$InterfaceAlias = ''
)

$ErrorActionPreference = 'Stop'

$StateFile = Join-Path $env:LOCALAPPDATA 'ccguard\guard-state.json'
$SelfhealScript = Join-Path $env:LOCALAPPDATA 'ccguard\lib\ccguard\ccguard_dns_selfheal.ps1'
$TaskName = 'CCGuard DNS Self-Heal'
$VirtualPattern = 'wintun|mihomo|clash|tap-windows|wireguard|openvpn|loopback|bluetooth|virtual|hyper-v|vethernet'

function Test-IsAdmin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-TunInterface {
    Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
        $_.Status -eq 'Up' -and (
            $_.InterfaceDescription -match $VirtualPattern -or
            $_.Name -match 'flclash|mihomo|clash|tun'
        )
    } | Select-Object -First 1
}

function Get-PhysicalAdapters {
    param([string]$Alias)

    $all = Get-NetAdapter -ErrorAction SilentlyContinue

    # 排除虚拟网卡与蓝牙，它们不该被接管 DNS 或禁用 IPv6
    $physical = @($all | Where-Object {
        $_.InterfaceDescription -notmatch $VirtualPattern -and
        $_.Name -notmatch 'flclash|mihomo|clash|tun'
    })

    if ($Alias) {
        $hit = @($physical | Where-Object { $_.Name -eq $Alias })
        if ($hit.Count -eq 0) { throw "找不到名为 $Alias 的物理网卡，用 Get-NetAdapter 查看可用名称。" }
        return $hit
    }
    return $physical
}

function Get-DnsState {
    param([string]$Guid)

    # 注册表里的 EnableDHCP 决定该用 -ResetServerAddresses 还是写回原值
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$Guid"
    $props = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
    [pscustomobject]@{
        EnableDHCP = if ($null -ne $props.EnableDHCP) { [int]$props.EnableDHCP } else { 1 }
        NameServer = if ($null -ne $props.NameServer) { [string]$props.NameServer } else { '' }
    }
}

function Get-Ipv6BindingState {
    param([string]$Name)
    $b = Get-NetAdapterBinding -Name $Name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue
    if ($b) { return [bool]$b.Enabled }
    return $null
}

function Wait-TunDns {
    param([int]$Seconds)

    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $tun = Get-TunInterface
        if ($tun) {
            $servers = @((Get-DnsClientServerAddress -InterfaceIndex $tun.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)
            if ($servers.Count -gt 0) { return $servers[0] }

            # 网卡在但没下发 DNS 时，按 fake-ip 网段惯例取 .2
            $ip = (Get-NetIPAddress -InterfaceIndex $tun.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1).IPAddress
            if ($ip) {
                $parts = $ip.Split('.')
                return "$($parts[0]).$($parts[1]).$($parts[2]).2"
            }
        }
        Start-Sleep -Seconds 2
    }
    return $null
}

function Restore-DnsState {
    param([int]$IfIndex, [pscustomobject]$State)

    if ($State.EnableDHCP -eq 1 -or -not $State.NameServer) {
        Set-DnsClientServerAddress -InterfaceIndex $IfIndex -ResetServerAddresses -ErrorAction Stop
    }
    else {
        $servers = @($State.NameServer -split '[,\s]+' | Where-Object { $_ })
        Set-DnsClientServerAddress -InterfaceIndex $IfIndex -ServerAddresses $servers -ErrorAction Stop
    }
}

function Show-Status {
    $tun = Get-TunInterface
    $adapters = @(Get-PhysicalAdapters -Alias $InterfaceAlias)
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

    Write-Host ''
    Write-Host '=== CCGuard 防泄漏状态 ===' -ForegroundColor Cyan

    if ($tun) {
        Write-Host ("  TUN 网卡      : {0} (Up)" -f $tun.Name) -ForegroundColor Green
    }
    else {
        Write-Host '  TUN 网卡      : 未就绪（FlClash 未连接或未开 TUN）' -ForegroundColor Yellow
    }

    foreach ($nic in $adapters) {
        $dns = @((Get-DnsClientServerAddress -InterfaceIndex $nic.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)
        $v6 = Get-Ipv6BindingState -Name $nic.Name

        $dnsText = if ($dns.Count -eq 0) { '自动（未取到）' } else { $dns -join ', ' }
        $dnsMark = if ($dns | Where-Object { $_ -like '198.18.*' }) { '已接管' } else { '未接管' }
        $v6Text = if ($null -eq $v6) { '未知' } elseif ($v6) { '启用' } else { '已禁用' }

        Write-Host ("  {0,-12} : {1} [{2}] | {3} | IPv6 {4}" -f $nic.Name, $dnsText, $nic.Status, $dnsMark, $v6Text)
    }

    if ($task) {
        Write-Host ("  自愈守护      : 已安装 ({0})" -f $task.State) -ForegroundColor Green
    }
    else {
        Write-Host '  自愈守护      : 未安装' -ForegroundColor Gray
    }

    if (Test-Path -LiteralPath $StateFile) {
        $saved = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json
        Write-Host ("  原始状态备份  : {0}" -f $saved.CreatedAt) -ForegroundColor Gray
    }
    else {
        Write-Host '  原始状态备份  : 无（未通过本脚本启用过）' -ForegroundColor Gray
    }

    Write-Host ''
    Write-Host '  启用：guard-on.bat    关闭：guard-off.bat' -ForegroundColor Gray
    Write-Host ''
}

function Enable-Guard {
    $tunDns = Wait-TunDns -Seconds 5
    if (-not $tunDns) {
        Write-Host '[失败] TUN 未就绪，DNS 与 IPv6 均未修改。' -ForegroundColor Red
        Write-Host '       请先打开 FlClash 并点击连接，确认 TUN 模式已开启，再重试。' -ForegroundColor Red
        exit 3
    }

    $adapters = @(Get-PhysicalAdapters -Alias $InterfaceAlias)
    if ($adapters.Count -eq 0) { Write-Host '[失败] 未找到可处理的物理网卡。' -ForegroundColor Red; exit 2 }

    # 先落盘再动手：脚本被强杀时可按备份还原
    $snapshot = [pscustomobject]@{
        CreatedAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        TunDns    = $tunDns
        Adapters  = @($adapters | ForEach-Object {
                $dns = Get-DnsState -Guid $_.InterfaceGuid
                [pscustomobject]@{
                    Name        = $_.Name
                    IfIndex     = $_.ifIndex
                    Guid        = $_.InterfaceGuid
                    EnableDHCP  = $dns.EnableDHCP
                    NameServer  = $dns.NameServer
                    IPv6Enabled = Get-Ipv6BindingState -Name $_.Name
                }
            })
    }
    $dir = Split-Path -Parent $StateFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $snapshot | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $StateFile -Encoding UTF8
    Write-Host "[备份] 原始状态已写入 $StateFile" -ForegroundColor Gray

    Write-Host "[切换] 内核 DNS 地址: $tunDns" -ForegroundColor Cyan
    foreach ($nic in $adapters) {
        if ($nic.Status -ne 'Up') {
            Write-Host ("[跳过] {0} 当前 {1}，DNS 待连接后生效" -f $nic.Name, $nic.Status) -ForegroundColor Gray
            continue
        }
        try {
            Set-DnsClientServerAddress -InterfaceIndex $nic.ifIndex -ServerAddresses $tunDns -ErrorAction Stop
            Write-Host ("[DNS ] {0} -> {1}" -f $nic.Name, $tunDns) -ForegroundColor Green
        }
        catch {
            Write-Host ("[失败] {0} DNS 切换失败: {1}" -f $nic.Name, $_.Exception.Message) -ForegroundColor Red
        }
    }

    foreach ($nic in $adapters) {
        try {
            Disable-NetAdapterBinding -Name $nic.Name -ComponentID ms_tcpip6 -ErrorAction Stop
            Write-Host ("[IPv6] {0} 已禁用" -f $nic.Name) -ForegroundColor Green
        }
        catch {
            Write-Host ("[警告] {0} IPv6 禁用失败: {1}" -f $nic.Name, $_.Exception.Message) -ForegroundColor Yellow
        }
    }

    if (Test-Path -LiteralPath $SelfhealScript) {
        & $SelfhealScript -Install | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Host '[守护] 自愈任务已就绪' -ForegroundColor Green
        }
        else {
            Write-Host ("[警告] 自愈任务安装返回 {0}" -f $LASTEXITCODE) -ForegroundColor Yellow
        }
    }
    else {
        Write-Host "[警告] 未找到自愈脚本：$SelfhealScript" -ForegroundColor Yellow
    }

    Clear-DnsClientCache
    Start-Sleep -Seconds 1
    try {
        $null = Resolve-DnsName 'example.com' -Type A -ErrorAction Stop
        Write-Host '[验证] 域名解析正常' -ForegroundColor Green
    }
    catch {
        Write-Host '[失败] 切换后解析异常，正在回滚 ...' -ForegroundColor Red
        foreach ($a in $snapshot.Adapters) {
            try { Restore-DnsState -IfIndex $a.IfIndex -State ([pscustomobject]@{ EnableDHCP = $a.EnableDHCP; NameServer = $a.NameServer }) } catch { }
            if ($null -ne $a.IPv6Enabled) {
                try {
                    if ($a.IPv6Enabled) { Enable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip6 -ErrorAction Stop }
                    else { Disable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip6 -ErrorAction Stop }
                }
                catch { }
            }
        }
        Clear-DnsClientCache
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
        exit 5
    }

    Write-Host ''
    Write-Host '[完成] 防泄漏已启用。关闭用 guard-off.bat' -ForegroundColor Green
    exit 0
}

function Disable-Guard {
    $saved = $null
    if (Test-Path -LiteralPath $StateFile) {
        try { $saved = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json } catch { $saved = $null }
    }
    else {
        Write-Host '[提示] 没有找到状态备份，按「交回 DHCP + 启用 IPv6」还原。' -ForegroundColor Yellow
    }

    # 先恢复 DNS，断网的根因在这里，优先处理
    $targets = if ($saved) { @($saved.Adapters) } else { @(Get-PhysicalAdapters -Alias $InterfaceAlias | ForEach-Object {
                [pscustomobject]@{ Name = $_.Name; IfIndex = $_.ifIndex; EnableDHCP = 1; NameServer = ''; IPv6Enabled = $true }
            })
    }

    foreach ($a in $targets) {
        try {
            Restore-DnsState -IfIndex $a.IfIndex -State ([pscustomobject]@{ EnableDHCP = $a.EnableDHCP; NameServer = $a.NameServer })
            $now = @((Get-DnsClientServerAddress -InterfaceIndex $a.IfIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses)
            $text = if ($now.Count -eq 0) { '自动获取' } else { $now -join ', ' }
            Write-Host ("[DNS ] {0} -> {1}" -f $a.Name, $text) -ForegroundColor Green
        }
        catch {
            Write-Host ("[警告] {0} DNS 恢复失败: {1}" -f $a.Name, $_.Exception.Message) -ForegroundColor Yellow
        }
    }

    foreach ($a in $targets) {
        try {
            if ($null -eq $a.IPv6Enabled -or $a.IPv6Enabled) {
                Enable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip6 -ErrorAction Stop
                Write-Host ("[IPv6] {0} 已恢复启用" -f $a.Name) -ForegroundColor Green
            }
            else {
                Write-Host ("[IPv6] {0} 原本就是禁用，保持" -f $a.Name) -ForegroundColor Gray
            }
        }
        catch {
            Write-Host ("[警告] {0} IPv6 恢复失败: {1}" -f $a.Name, $_.Exception.Message) -ForegroundColor Yellow
        }
    }

    if (Test-Path -LiteralPath $SelfhealScript) {
        & $SelfhealScript -Uninstall | Out-Null
        if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
            Write-Host '[警告] 自愈任务仍在，请手工检查' -ForegroundColor Yellow
        }
        else {
            Write-Host '[守护] 自愈任务已移除' -ForegroundColor Green
        }
    }

    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue

    Clear-DnsClientCache
    Start-Sleep -Seconds 1
    try {
        $null = Resolve-DnsName 'example.com' -Type A -ErrorAction Stop
        Write-Host '[验证] 域名解析正常' -ForegroundColor Green
    }
    catch {
        Write-Host '[警告] 解析仍异常，检查网卡是否已连上网络' -ForegroundColor Yellow
    }

    Write-Host ''
    Write-Host '[完成] 防护已关闭，系统回到默认上网状态。' -ForegroundColor Green
    exit 0
}

if ($On) {
    if (-not (Test-IsAdmin)) { Write-Host '[错误] 启用防护需要管理员权限' -ForegroundColor Red; exit 4 }
    Enable-Guard
}

if ($Off) {
    if (-not (Test-IsAdmin)) { Write-Host '[错误] 关闭防护需要管理员权限' -ForegroundColor Red; exit 4 }
    Disable-Guard
}

Show-Status
exit 0
