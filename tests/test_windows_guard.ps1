# 无副作用地测试防护开关：载入函数定义，将网卡、DNS 和计划任务调用替换为内存模拟。
$ErrorActionPreference = 'Stop'
$tokens = $parseErrors = $null
$source = Join-Path (Split-Path -Parent $PSScriptRoot) 'ccguard_guard.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors -join [Environment]::NewLine) }
foreach ($definition in $ast.EndBlock.Statements) {
    if ($definition -is [System.Management.Automation.Language.FunctionDefinitionAst]) {
        . ([scriptblock]::Create($definition.Extent.Text))
    }
}

function Assert-Equal {
    param($Actual, $Expected, [string]$Message)
    if ($Actual -ne $Expected) { throw "$Message (expected '$Expected', got '$Actual')" }
}

function New-TestNic {
    param([string]$Name, [int]$Index, [string]$Dns, [bool]$IPv6)
    [pscustomobject]@{
        Name = $Name; ifIndex = $Index; InterfaceGuid = [guid]::NewGuid().ToString('B')
        Status = 'Up'; InterfaceDescription = 'Test physical network adapter'
        NameServer = $Dns; IPv6Enabled = $IPv6
    }
}

function Get-NetAdapter {
    [CmdletBinding()] param()
    $script:nics
}

function Get-ItemProperty {
    [CmdletBinding()] param([string]$Path)
    $nic = $script:nics | Where-Object InterfaceGuid -eq ($Path.Split('\')[-1])
    if ($nic.Name -eq $script:failDnsBackupFor) { throw 'Simulated backup read failure' }
    [pscustomobject]@{ EnableDHCP = 1; NameServer = $nic.NameServer }
}

function Get-NetAdapterBinding {
    [CmdletBinding()] param([string]$Name, [string]$ComponentID)
    $nic = $script:nics | Where-Object Name -eq $Name
    if ($nic.Name -ne $script:missingIpv6For) { [pscustomobject]@{ Enabled = $nic.IPv6Enabled } }
}

function Set-DnsClientServerAddress {
    [CmdletBinding()] param([int]$InterfaceIndex, [string[]]$ServerAddresses, [switch]$ResetServerAddresses)
    $nic = $script:nics | Where-Object ifIndex -eq $InterfaceIndex
    if (-not $nic) { throw 'Test interface index not found' }
    $value = if ($ResetServerAddresses) { '' } else { $ServerAddresses -join ',' }
    if ($script:failDnsAddress -eq $value) { throw 'Simulated DNS update failure' }
    $nic.NameServer = $value
}

function Enable-NetAdapterBinding {
    [CmdletBinding()] param([string]$Name, [string]$ComponentID)
    ($script:nics | Where-Object Name -eq $Name).IPv6Enabled = $true
}
function Disable-NetAdapterBinding {
    [CmdletBinding()] param([string]$Name, [string]$ComponentID)
    ($script:nics | Where-Object Name -eq $Name).IPv6Enabled = $false
}
function Get-ScheduledTask {
    [CmdletBinding()] param([string]$TaskName)
    if ($script:taskPresent) { [pscustomobject]@{ State = 'Ready' } }
}
function Wait-TunDns { param([int]$Seconds) $script:tunAddress }
function Clear-DnsClientCache { [CmdletBinding()] param() }
function Start-Sleep { param([int]$Seconds) }
function Resolve-DnsName {
    [CmdletBinding()] param([string]$Name, [string]$Type)
    if ($script:failLookup) { throw 'Simulated lookup failure' }
}

$testDir = Join-Path ([System.IO.Path]::GetTempPath()) ('ccguard-test-' + [guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $testDir | Out-Null
$StateFile = Join-Path $testDir 'guard-state.json'
try {
    $SelfhealScript = Join-Path $testDir 'missing-selfheal.ps1'
    $TaskName = 'mock task'
    $VirtualPattern = 'wintun|virtual'
    $InterfaceAlias = ''
    $script:tunAddress = '198.18.0.2'
    $script:failLookup = $false
    $script:failDnsAddress = $null
    $script:taskPresent = $false
    $ethernet = New-TestNic 'Ethernet' 9 '10.0.0.53,10.0.0.54' $true
    $script:nics = @($ethernet)

    Assert-Equal (Enable-Guard) 0 'First enable'
    $first = Read-GuardSnapshot
    Assert-Equal $first.Adapters[0].NameServer '10.0.0.53,10.0.0.54' 'First DNS backup'
    Assert-Equal $first.Adapters[0].IPv6Enabled $true 'First IPv6 backup'

    $ethernet.Name = 'Renamed Ethernet'
    $ethernet.ifIndex = 49
    $wifi = New-TestNic 'Wi-Fi' 10 '' $false
    $script:nics += $wifi
    Assert-Equal (Enable-Guard) 0 'Repeat enable'
    $combined = Read-GuardSnapshot
    Assert-Equal $combined.CreatedAt $first.CreatedAt 'First snapshot timestamp retained'
    Assert-Equal $combined.Adapters.Count 2 'New NIC appended without duplicating older GUID'
    Assert-Equal $combined.Adapters[0].NameServer $first.Adapters[0].NameServer 'First DNS backup retained'
    Assert-Equal $combined.Adapters[0].IPv6Enabled $true 'First IPv6 backup retained'
    Assert-Equal $combined.Adapters[1].NameServer '' 'New NIC automatic DNS backed up'

    $usb = New-TestNic 'USB' 11 '10.0.1.53' $true
    $script:nics += $usb
    $script:tunAddress = '198.18.1.2'
    $script:failLookup = $true
    $script:taskPresent = $true
    Assert-Equal (Enable-Guard) 5 'A failed repeat enable rolls back this run'
    Assert-Equal $ethernet.NameServer '198.18.0.2' 'Repeat failure leaves original guard DNS active'
    Assert-Equal $ethernet.IPv6Enabled $false 'Repeat failure leaves original guard IPv6 state'
    Assert-Equal $usb.NameServer '10.0.1.53' 'Repeat failure restores newly selected NIC DNS'
    Assert-Equal $usb.IPv6Enabled $true 'Repeat failure restores newly selected NIC IPv6'
    Assert-Equal $script:taskPresent $true 'Repeat failure leaves existing self-heal alone'
    Assert-Equal (Read-GuardSnapshot).Adapters.Count 2 'Successful rollback restores previous backup'
    $script:taskPresent = $false
    $script:failLookup = $false

    $script:failDnsAddress = '10.0.0.53,10.0.0.54'
    Assert-Equal (Disable-Guard) 6 'A restore failure returns nonzero'
    Assert-Equal (Test-Path -LiteralPath $StateFile) $true 'A restore failure retains the backup'
    $script:failDnsAddress = $null
    Assert-Equal (Disable-Guard) 0 'Disable can retry using the saved GUID after adapter rename'
    Assert-Equal $ethernet.NameServer '10.0.0.53,10.0.0.54' 'DHCP IP with manual DNS is restored'
    Assert-Equal $ethernet.IPv6Enabled $true 'Original IPv6 binding is restored'
    Assert-Equal $wifi.NameServer '' 'Automatic DNS is restored'
    Assert-Equal $wifi.IPv6Enabled $false 'Originally disabled IPv6 stays disabled'
    Assert-Equal (Test-Path -LiteralPath $StateFile) $false 'Successful disable removes the backup'

    $script:failLookup = $true
    $script:failDnsAddress = '10.0.0.53,10.0.0.54'
    Assert-Equal (Enable-Guard) 6 'A rollback failure returns nonzero'
    Assert-Equal (Read-GuardSnapshot).Adapters[0].NameServer '10.0.0.53,10.0.0.54' 'A rollback failure retains the original backup'
    $script:failLookup = $false
    $script:failDnsAddress = $null
    Assert-Equal (Disable-Guard) 0 'Disable can finish recovery after a rollback failure'

    $script:failDnsBackupFor = 'Renamed Ethernet'
    $rejected = $false
    try { $null = Enable-Guard } catch { $rejected = $true }
    Assert-Equal $rejected $true 'Unavailable DNS baseline prevents enable'
    Assert-Equal $ethernet.NameServer '10.0.0.53,10.0.0.54' 'Unavailable DNS baseline leaves settings in place'
    Assert-Equal (Test-Path -LiteralPath $StateFile) $false 'Unavailable DNS baseline does not create a backup'
    $script:failDnsBackupFor = $null

    $script:missingIpv6For = 'Renamed Ethernet'
    Assert-Equal (Enable-Guard) 0 'Enable can manage DNS with unknown IPv6 binding'
    Assert-Equal (Read-GuardSnapshot).Adapters[0].IPv6Enabled $null 'Unknown IPv6 binding is recorded'
    $script:missingIpv6For = $null
    Assert-Equal (Enable-Guard) 0 'Can repeat with newly readable IPv6 state'
    Assert-Equal $ethernet.IPv6Enabled $true 'Repeat leaves unbacked IPv6 setting unchanged'
    Assert-Equal (Disable-Guard) 0 'Disable after unknown IPv6 baseline'

    $invalid = '{"CreatedAt":"test","Adapters":[{"Name":"Ethernet"}]}'
    Set-Content -LiteralPath $StateFile -Value $invalid -Encoding UTF8
    foreach ($operation in @('Enable-Guard', 'Disable-Guard')) {
        $rejected = $false
        try { $null = & $operation } catch { $rejected = $true }
        Assert-Equal $rejected $true "$operation rejects an incomplete backup"
        Assert-Equal (Get-Content -LiteralPath $StateFile -Encoding UTF8) $invalid "$operation preserves the invalid backup"
        Assert-Equal $ethernet.NameServer '10.0.0.53,10.0.0.54' "$operation leaves DNS on invalid backup"
    }
}
finally {
    # 删除当前测试生成的快照和目录。
    [System.IO.File]::Delete($StateFile)
    [System.IO.Directory]::Delete($testDir)
}
Write-Host 'Windows guard offline checks passed.'
