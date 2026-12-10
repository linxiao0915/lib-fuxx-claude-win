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
function Test-IsAdmin { $script:isAdmin }
function Show-Status { $script:statusCalls++ }
function Start-Process {
    [CmdletBinding()]
    param([string]$FilePath, [string]$Verb, [switch]$Wait, [switch]$PassThru, [string[]]$ArgumentList)
    Assert-Equal $Verb 'RunAs' 'Elevated action uses UAC'
    Assert-Equal $Wait.IsPresent $true 'Wait for the elevated window to return'
    Assert-Equal $PassThru.IsPresent $true 'Capture the elevated exit code'
    Assert-Equal $ArgumentList[-2] '-EncodedCommand' 'Elevation avoids shell argument quoting'
    $script:elevatedCommands.Add([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($ArgumentList[-1])))
    if ($script:elevationError) { throw $script:elevationError }
    [pscustomobject]@{ ExitCode = $script:elevatedExitCode }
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

    [System.IO.File]::Delete($StateFile)
    $script:isAdmin = $false
    $script:statusCalls = 0
    $script:menuChoices = [System.Collections.Queue]::new()
    $script:elevatedCommands = [System.Collections.Generic.List[string]]::new()
    $script:elevatedExitCode = 0
    $script:elevationError = $null
    $GuardScriptPath = Join-Path $testDir "guard % ! O'Brien $([char]0x2019)$([char]0x7F51).ps1"
    $InterfaceAlias = "Office % Wi-Fi! O'Brien $([char]0x2019)$([char]0x7F51)"
    Assert-Equal (Invoke-GuardChange -Action On) 4 'Direct non-admin action retains its existing exit status'

    # Exercise the actual console reader with redirected stdin, with a backup present so
    # that both mutating choices would reach the Start-Process mock if misconfirmed.
    Write-GuardSnapshot -Snapshot $first
    Assert-Equal ([Console]::IsInputRedirected) $true 'This test requires redirected stdin'
    Assert-Equal (Read-GuardMenuInput) 'ccguard-offline-paste' 'Actual console input reaches the test'
    Assert-Equal (Read-GuardMenuInput) '' 'An empty line is distinct from EOF'
    Assert-Equal (Confirm-GuardMenuChange -Action On) $false 'Redirected input cannot confirm enable'
    Assert-Equal (Confirm-GuardMenuChange -Action Off) $false 'Redirected input cannot confirm disable'
    $pasteOutput = @(Show-GuardMenu 6>&1)
    Assert-Equal $pasteOutput[-1] 0 'Long pasted input exits at EOF'
    Assert-Equal ($null -eq (Read-GuardMenuInput)) $true 'The menu consumed the complete paste before exiting'
    Assert-Equal $script:elevatedCommands.Count 0 'Standalone 1 and 2 in a paste do not elevate'
    Assert-Equal $script:statusCalls 0 'Invalid lines do not dispatch status'
    $eofOutput = @(Show-GuardMenu 6>&1)
    Assert-Equal $eofOutput[-1] 0 'The menu also exits when stdin is already closed'
    Assert-Equal $pasteOutput.Count $eofOutput.Count 'Pasted lines do not produce extra output'
    Assert-Equal @($pasteOutput | Where-Object { $_ -like '=== CCGuard Windows*' }).Count 1 'Menu is drawn once'
    [System.IO.File]::Delete($StateFile)

    # Replace the confirmation outcome for interactive dispatch tests. No real key input
    # or elevation is needed to verify the different handling of cancellation and approval.
    $script:menuApprovals = [System.Collections.Queue]::new()
    $script:askedActions = [System.Collections.Generic.List[string]]::new()
    function Read-GuardMenuInput { $script:menuChoices.Dequeue() }
    function Confirm-GuardMenuChange {
        param([string]$Action)
        $script:askedActions.Add($Action)
        $script:menuApprovals.Dequeue()
    }
    foreach ($choice in 'invalid', '', ' ', '03', ' 3 ', '2', '0') { $script:menuChoices.Enqueue($choice) }
    $script:menuApprovals.Enqueue($true)
    Assert-Equal (Show-GuardMenu) 0 'Menu survives invalid input and exits on zero'
    Assert-Equal $script:statusCalls 1 'Show status uses the existing read-only function'
    Assert-Equal ($script:askedActions -join ',') 'Off' 'Only the valid network change requires confirmation'
    Assert-Equal $script:elevatedCommands.Count 0 'Invalid choice, status, and shutdown without a backup require no elevation'

    $script:isAdmin = $true
    Assert-Equal (Invoke-GuardChange -Action Off -RequireSnapshot) 0 'Elevated menu action checks for backup inside the lock'
    Assert-Equal $ethernet.NameServer '10.0.0.53,10.0.0.54' 'Closing without a backup leaves DNS unchanged'
    $script:isAdmin = $false
    Write-GuardSnapshot -Snapshot $first
    $script:askedActions.Clear()
    foreach ($choice in '1', '2', '0') { $script:menuChoices.Enqueue($choice) }
    $script:menuApprovals.Enqueue($false)
    $script:menuApprovals.Enqueue($false)
    Assert-Equal (Show-GuardMenu) 0 'Cancelled changes return to the menu'
    Assert-Equal ($script:askedActions -join ',') 'On,Off' 'Both changes asked for approval'
    Assert-Equal $script:elevatedCommands.Count 0 'Cancellation prevents both changes'

    $script:askedActions.Clear()
    foreach ($choice in '1', '2', '0') { $script:menuChoices.Enqueue($choice) }
    $script:menuApprovals.Enqueue($true)
    $script:menuApprovals.Enqueue($true)
    Assert-Equal (Show-GuardMenu) 0 'Confirmed changes return to the menu'
    Assert-Equal ($script:askedActions -join ',') 'On,Off' 'Approved changes confirm their corresponding action'
    Assert-Equal $script:elevatedCommands.Count 2 'Both confirmed choices elevate once'

    for ($i = 0; $i -lt 2; $i++) {
        $child = [System.Management.Automation.Language.Parser]::ParseInput(
            $script:elevatedCommands[$i], [ref]$tokens, [ref]$parseErrors)
        Assert-Equal $parseErrors.Count 0 'Elevated script parses after encoding'
        $call = $child.Find({
            param($node)
            $node -is [System.Management.Automation.Language.CommandAst] -and
                $node.InvocationOperator -eq [System.Management.Automation.Language.TokenKind]::Ampersand
        }, $true)
        Assert-Equal $call.CommandElements[0].Value $GuardScriptPath 'Script path is forwarded intact'
        Assert-Equal $call.CommandElements[-1].Value $InterfaceAlias 'Adapter alias is forwarded intact'
        $expectedAction = if ($i -eq 0) { 'On' } else { 'Off' }
        Assert-Equal $call.CommandElements[1].ParameterName $expectedAction 'Requested action is forwarded'
        if ($i -eq 1) {
            Assert-Equal $call.CommandElements[2].ParameterName 'RequireSnapshot' 'Elevated menu off retains no-backup guard'
        }
    }

    $script:elevationError = [System.ComponentModel.Win32Exception]::new(1223)
    Assert-Equal (Invoke-GuardChange -Action On -RequestElevation) 1223 'UAC cancel is distinct from failure'
    $script:elevationError = [System.InvalidOperationException]::new('Simulated UAC failure')
    Assert-Equal (Invoke-GuardChange -Action On -RequestElevation) 1 'Other elevation errors are reported'
    $script:elevationError = $null
    $script:elevatedExitCode = 6
    Assert-Equal (Invoke-GuardChange -Action On -RequestElevation) 6 'Failure in the elevated operation reaches the menu'
}
finally {
    # 删除当前测试生成的快照和目录。
    [System.IO.File]::Delete($StateFile)
    [System.IO.Directory]::Delete($testDir)
}
Write-Host 'Windows guard offline checks passed.'
