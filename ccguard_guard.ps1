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
    [string]$InterfaceAlias = '',

    # 打开交互式防护菜单
    [switch]$Menu,

    # 菜单提升后的关闭操作只恢复本工具已有的备份
    [switch]$RequireSnapshot
)

$ErrorActionPreference = 'Stop'

$GuardScriptPath = $PSCommandPath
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

    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$Guid"
    $props = Get-ItemProperty -Path $key -ErrorAction Stop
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

    if (-not $State.NameServer) {
        Set-DnsClientServerAddress -InterfaceIndex $IfIndex -ResetServerAddresses -ErrorAction Stop
    }
    else {
        $servers = @($State.NameServer -split '[,\s]+' | Where-Object { $_ })
        Set-DnsClientServerAddress -InterfaceIndex $IfIndex -ServerAddresses $servers -ErrorAction Stop
    }
}

function Read-GuardSnapshot {
    if (-not (Test-Path -LiteralPath $StateFile)) { return $null }

    $saved = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $saved.CreatedAt -or -not $saved.Adapters) {
        throw "状态备份不完整，请检查 $StateFile"
    }

    $guids = @{}
    foreach ($adapter in $saved.Adapters) {
        $guid = $adapter.Guid -as [guid]
        if (-not $guid -or $guid -eq [guid]::Empty -or $guids.ContainsKey($guid) -or
            $adapter.NameServer -isnot [string] -or -not $adapter.PSObject.Properties['IPv6Enabled'] -or
            ($null -ne $adapter.IPv6Enabled -and $adapter.IPv6Enabled -isnot [bool])) {
            throw "状态备份中的网卡记录无效，请检查 $StateFile"
        }
        $guids[$guid] = $true
    }
    return $saved
}

function Write-GuardSnapshot {
    param($Snapshot)

    $dir = Split-Path -Parent $StateFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $temporary = Join-Path $dir ('.guard-state-' + [guid]::NewGuid().ToString() + '.tmp')
    try {
        $Snapshot | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $temporary -Encoding UTF8
        if (Test-Path -LiteralPath $StateFile) {
            [System.IO.File]::Replace($temporary, $StateFile, [NullString]::Value)
        }
        else {
            [System.IO.File]::Move($temporary, $StateFile)
        }
    }
    finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
    }
}

function Restore-GuardAdapters {
    param($Targets, $DnsAttempted, $Ipv6Attempted, [switch]$Rollback)

    $live = @{}
    foreach ($nic in Get-NetAdapter -ErrorAction Stop) {
        $guid = $nic.InterfaceGuid -as [guid]
        if ($guid) { $live[$guid] = $nic }
    }
    $complete = $true
    foreach ($target in $Targets) {
        $guid = [guid]$target.Guid
        if ($Rollback -and -not ($DnsAttempted[$guid] -or $Ipv6Attempted[$guid])) { continue }
        $nic = $live[$guid]
        if (-not $nic) {
            Write-Host ("[警告] 找不到备份中的网卡 {0}，稍后重试" -f $target.Name) -ForegroundColor Yellow
            $complete = $false
            continue
        }
        if (-not $Rollback -or $DnsAttempted[$guid]) {
            try {
                Restore-DnsState -IfIndex $nic.ifIndex -State $target
                Write-Host ("[DNS ] {0} 已恢复" -f $nic.Name) -ForegroundColor Green
            }
            catch {
                Write-Host ("[警告] {0} DNS 恢复失败: {1}" -f $nic.Name, $_.Exception.Message) -ForegroundColor Yellow
                $complete = $false
            }
        }
        if ($null -ne $target.IPv6Enabled -and (-not $Rollback -or $Ipv6Attempted[$guid])) {
            try {
                if ($target.IPv6Enabled) { Enable-NetAdapterBinding -Name $nic.Name -ComponentID ms_tcpip6 -ErrorAction Stop }
                else { Disable-NetAdapterBinding -Name $nic.Name -ComponentID ms_tcpip6 -ErrorAction Stop }
                Write-Host ("[IPv6] {0} 已恢复" -f $nic.Name) -ForegroundColor Green
            }
            catch {
                Write-Host ("[警告] {0} IPv6 恢复失败: {1}" -f $nic.Name, $_.Exception.Message) -ForegroundColor Yellow
                $complete = $false
            }
        }
    }
    return $complete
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
    Write-Host '  开关菜单：guard.bat' -ForegroundColor Gray
    Write-Host ''
}

function Remove-GuardSelfheal {
    if (Test-Path -LiteralPath $SelfhealScript) {
        & $SelfhealScript -Uninstall | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "自愈任务卸载返回 $LASTEXITCODE" }
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        throw '自愈任务仍在，请检查后重试'
    }
}

function Enable-Guard {
    $saved = Read-GuardSnapshot
    $tunDns = Wait-TunDns -Seconds 5
    if (-not $tunDns) {
        Write-Host '[失败] TUN 未就绪，DNS 与 IPv6 均未修改。' -ForegroundColor Red
        Write-Host '       请先打开 FlClash 并点击连接，确认 TUN 模式已开启，再重试。' -ForegroundColor Yellow
        return 3
    }

    $adapters = @(Get-PhysicalAdapters -Alias $InterfaceAlias)
    if ($adapters.Count -eq 0) { Write-Host '[失败] 未找到可处理的物理网卡。' -ForegroundColor Red; return 2 }

    # 关防护使用首次启用的状态；本次失败只恢复本次运行前的状态。
    $original = @()
    $known = @{}
    if ($saved) {
        $original = @($saved.Adapters)
        foreach ($adapter in $original) { $known[[guid]$adapter.Guid] = $adapter }
    }
    $before = @{}
    foreach ($nic in $adapters) {
        $guid = [guid]$nic.InterfaceGuid
        if ($guid -eq [guid]::Empty) { throw "无法确认网卡 $($nic.Name) 的身份" }
        $dns = Get-DnsState -Guid $nic.InterfaceGuid
        $current = [pscustomobject]@{
            Name        = $nic.Name
            IfIndex     = $nic.ifIndex
            Guid        = $guid.ToString()
            EnableDHCP  = $dns.EnableDHCP
            NameServer  = $dns.NameServer
            IPv6Enabled = Get-Ipv6BindingState -Name $nic.Name
        }
        $before[$guid] = $current
        if (-not $known.ContainsKey($guid)) {
            $original += $current
            $known[$guid] = $current
        }
    }
    $snapshot = [pscustomobject]@{
        CreatedAt = if ($saved) { $saved.CreatedAt } else { Get-Date -Format 'yyyy-MM-dd HH:mm:ss' }
        TunDns    = $tunDns
        Adapters  = $original
    }
    Write-GuardSnapshot -Snapshot $snapshot
    Write-Host "[备份] 原始状态已写入 $StateFile" -ForegroundColor Gray

    $dnsAttempted = @{}
    $ipv6Attempted = @{}
    $installAttempted = $false
    try {
        Write-Host "[切换] 内核 DNS 地址: $tunDns" -ForegroundColor Cyan
        foreach ($nic in $adapters) {
            if ($nic.Status -ne 'Up') {
                Write-Host ("[跳过] {0} 当前 {1}，连接后请重新启用防护" -f $nic.Name, $nic.Status) -ForegroundColor Gray
                continue
            }
            $dnsAttempted[[guid]$nic.InterfaceGuid] = $true
            Set-DnsClientServerAddress -InterfaceIndex $nic.ifIndex -ServerAddresses $tunDns -ErrorAction Stop
            Write-Host ("[DNS ] {0} -> {1}" -f $nic.Name, $tunDns) -ForegroundColor Green
        }
        foreach ($nic in $adapters) {
            $guid = [guid]$nic.InterfaceGuid
            if ($null -eq $known[$guid].IPv6Enabled -or $null -eq $before[$guid].IPv6Enabled) {
                Write-Host ("[警告] {0} 的 IPv6 状态无法确认，跳过切换" -f $nic.Name) -ForegroundColor Yellow
                continue
            }
            $ipv6Attempted[$guid] = $true
            Disable-NetAdapterBinding -Name $nic.Name -ComponentID ms_tcpip6 -ErrorAction Stop
            Write-Host ("[IPv6] {0} 已禁用" -f $nic.Name) -ForegroundColor Green
        }

        Clear-DnsClientCache
        Start-Sleep -Seconds 1
        $null = Resolve-DnsName 'example.com' -Type A -ErrorAction Stop
        Write-Host '[验证] 域名解析正常' -ForegroundColor Green

        if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
            Write-Host '[守护] 自愈任务已就绪' -ForegroundColor Green
        }
        elseif (Test-Path -LiteralPath $SelfhealScript) {
            $installAttempted = $true
            & $SelfhealScript -Install | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "自愈任务安装返回 $LASTEXITCODE" }
            Write-Host '[守护] 自愈任务已就绪' -ForegroundColor Green
        }
        else {
            Write-Host "[警告] 未找到自愈脚本：$SelfhealScript" -ForegroundColor Yellow
        }
    }
    catch {
        Write-Host ("[失败] 启用未完成，正在回滚本次改动：{0}" -f $_.Exception.Message) -ForegroundColor Red
        $complete = Restore-GuardAdapters -Targets $before.Values -DnsAttempted $dnsAttempted -Ipv6Attempted $ipv6Attempted -Rollback
        if ($installAttempted) {
            try { Remove-GuardSelfheal }
            catch {
                Write-Host ("[警告] 自愈任务回滚失败: {0}" -f $_.Exception.Message) -ForegroundColor Yellow
                $complete = $false
            }
        }
        Clear-DnsClientCache -ErrorAction SilentlyContinue
        if (-not $complete) {
            Write-Host "[失败] 回滚未完成，已保留状态备份：$StateFile" -ForegroundColor Red
            return 6
        }
        if ($saved) { Write-GuardSnapshot -Snapshot $saved }
        else { Remove-Item -LiteralPath $StateFile -Force }
        return 5
    }

    Write-Host ''
    Write-Host '[完成] 防泄漏已启用。可在 guard.bat 菜单中关闭。' -ForegroundColor Green
    return 0
}

function Disable-Guard {
    $saved = Read-GuardSnapshot
    if ($saved) {
        $targets = @($saved.Adapters)
    }
    else {
        Write-Host '[提示] 没有找到状态备份，按「交回 DHCP + 启用 IPv6」还原。' -ForegroundColor Yellow
        $targets = @(Get-PhysicalAdapters -Alias $InterfaceAlias | ForEach-Object {
            [pscustomobject]@{ Name = $_.Name; Guid = $_.InterfaceGuid; NameServer = ''; IPv6Enabled = $true }
        })
    }

    if (-not (Restore-GuardAdapters -Targets $targets)) {
        Write-Host '[失败] 网卡恢复未完成，请检查上面的错误后重试。' -ForegroundColor Red
        return 6
    }

    Remove-GuardSelfheal
    Clear-DnsClientCache
    if ($saved) { Remove-Item -LiteralPath $StateFile -Force }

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
    return 0
}

function Invoke-ElevatedGuardChange {
    param([ValidateSet('On', 'Off')][string]$Action, [switch]$RequireSnapshot)

    $shell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $scriptPath = [System.Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($GuardScriptPath)
    $alias = [System.Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($InterfaceAlias)
    $options = if ($RequireSnapshot) { "-$Action -RequireSnapshot" } else { "-$Action" }

    # 编码后的 PowerShell 命令不会经过 cmd 的引号解析。
    $command = @(
        '$code = 1'
        'try {'
        "    if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne '$sid') {"
        "        throw '防护备份按用户保存，请使用当前账户批准管理员权限。'"
        '    }'
        "    & '$scriptPath' $options -InterfaceAlias '$alias'"
        '    $code = $LASTEXITCODE'
        '}'
        'catch { Write-Host $_.Exception.Message -ForegroundColor Red }'
        'Write-Host ""'
        '$null = Read-Host "按回车返回开关菜单"'
        'exit $code'
    ) -join [Environment]::NewLine
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    $arguments = @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded)

    Write-Host '[权限] 请在 Windows 提示中批准管理员权限。'
    try {
        $process = Start-Process -FilePath $shell -Verb RunAs -Wait -PassThru -ErrorAction Stop -ArgumentList $arguments
        if ($process.ExitCode -ne 0) {
            Write-Host ("[失败] 操作返回 {0}，原因见管理员窗口。" -f $process.ExitCode) -ForegroundColor Red
        }
        return $process.ExitCode
    }
    catch {
        $reason = $_.Exception
        while ($reason -and $reason -isnot [System.ComponentModel.Win32Exception]) { $reason = $reason.InnerException }
        if ($reason -and $reason.NativeErrorCode -eq 1223) {
            Write-Host '[取消] 已取消管理员权限请求，未更改防护设置。' -ForegroundColor Yellow
            return 1223
        }
        Write-Host ("[失败] 无法取得管理员权限：{0}" -f $_.Exception.Message) -ForegroundColor Red
        return 1
    }
}

function Invoke-GuardChange {
    param([ValidateSet('On', 'Off')][string]$Action, [switch]$RequestElevation, [switch]$RequireSnapshot)

    $noSnapshotMessage = '[提示] 当前没有可恢复的防护备份，未更改网卡设置。'
    if (-not (Test-IsAdmin)) {
        if ($RequestElevation) {
            if ($RequireSnapshot -and -not (Test-Path -LiteralPath $StateFile)) {
                Write-Host $noSnapshotMessage -ForegroundColor Yellow
                return 0
            }
            return (Invoke-ElevatedGuardChange -Action $Action -RequireSnapshot:$RequireSnapshot)
        }
        Write-Host '[错误] 更改防护状态需要管理员权限' -ForegroundColor Red
        return 4
    }

    $mutex = $null
    $locked = $false
    try {
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $mutex = [System.Threading.Mutex]::new($false, "Global\CCGuard-Guard-$sid")
        try { $locked = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
        if (-not $locked) { throw '已有防护操作运行中，请稍后重试' }

        if ($RequireSnapshot -and -not (Test-Path -LiteralPath $StateFile)) {
            Write-Host $noSnapshotMessage -ForegroundColor Yellow
            return 0
        }
        $code = if ($Action -eq 'On') { Enable-Guard } else { Disable-Guard }
    }
    catch {
        Write-Host ("[失败] {0}" -f $_.Exception.Message) -ForegroundColor Red
        $code = 6
    }
    finally {
        if ($locked) { $mutex.ReleaseMutex() }
        if ($mutex) { $mutex.Dispose() }
    }
    return $code
}

function Read-GuardMenuInput {
    # 明确区分空行和 EOF，读取时不为每一行输入重新显示提示。
    return [Console]::ReadLine()
}

function Confirm-GuardMenuChange {
    param([ValidateSet('On', 'Off')][string]$Action)

    if ([Console]::IsInputRedirected) { return $false }

    $label = if ($Action -eq 'On') { '开启' } else { '关闭' }
    Write-Host "按 F10 确认${label}防护，按 Esc 取消。" -ForegroundColor Yellow
    do {
        $key = [Console]::ReadKey($true).Key
    } until ($key -in @([ConsoleKey]::F10, [ConsoleKey]::Escape))

    if ($key -eq [ConsoleKey]::F10) { return $true }

    Write-Host '已取消。输入 1、2、3 或 0 后按回车。'
    return $false
}

function Show-GuardMenu {
    Write-Host ''
    Write-Host '=== CCGuard Windows 防泄漏开关 ===' -ForegroundColor Cyan
    Write-Host '  1  开启防护'
    Write-Host '  2  关闭防护'
    Write-Host '  3  查看状态'
    Write-Host '  0  退出'
    $prompt = '输入 1、2、3 或 0 后按回车。'
    Write-Host $prompt

    while ($true) {
        $choice = Read-GuardMenuInput
        if ($null -eq $choice) { return 0 }
        try {
            switch ($choice.Trim()) {
                '1' {
                    if (Confirm-GuardMenuChange -Action On) {
                        $null = Invoke-GuardChange -Action On -RequestElevation
                        Write-Host $prompt
                    }
                }
                '2' {
                    if (Confirm-GuardMenuChange -Action Off) {
                        $null = Invoke-GuardChange -Action Off -RequestElevation -RequireSnapshot
                        Write-Host $prompt
                    }
                }
                '3' { Show-Status; Write-Host $prompt }
                '0' { return 0 }
            }
        }
        catch {
            Write-Host ("[失败] {0}" -f $_.Exception.Message) -ForegroundColor Red
        }
    }
}

if ($On) { exit (Invoke-GuardChange -Action On) }
if ($Off) { exit (Invoke-GuardChange -Action Off -RequireSnapshot:$RequireSnapshot) }
if ($Menu) { exit (Show-GuardMenu) }

Show-Status
exit 0
