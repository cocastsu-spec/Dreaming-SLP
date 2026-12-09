param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$Neighbor, [string]$Mode)
$ErrorActionPreference = 'Stop'
$uuid = '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Run -cnotmatch $uuid -or
    $Neighbor -cnotmatch $uuid -or $Run -ceq $Neighbor -or $Mode -cnotin @('cancel','confirm','after')) { exit 3 }
function Phase($name) {
    [Console]::WriteLine('STOP_STAGE_' + $name)
    [Console]::Out.Flush()
}
Phase 'LOAD_ASSEMBLIES'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$handle = [IntPtr]::new($WindowHandle)
function Decode($encoded) {
    [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
}
$selectedSuffix = Decode 'ICjEkWFuZyB4ZW0p'
$question = (Decode 'ROG7q25nIHJpw6puZyBQZWVyIGZpeHR1cmUtcGVlciBj4bunYSBUYXNrIGZpeHR1cmUtdGFzayB0cm9uZyBSdW4g') +
    $Run + (Decode 'LCBs4bqnbiBnaWFvIDE/')
$confirm = Decode 'WMOhYyBuaOG6rW4gZOG7q25nIFBlZXI='
$cancel = Decode 'SOG7p3k='
$stopped = Decode 'Zml4dHVyZS1wZWVyOmZpeHR1cmUtdGFzazogU1RPUFBFRCDCtyBVTlZFUklGSUVE'
$button = [Windows.Automation.ControlType]::Button
$label = [Windows.Automation.ControlType]::Text
Phase 'OWNED_ROOT'
$root = [Windows.Automation.AutomationElement]::FromHandle($handle)
function Find-Exact($name, $type) {
    if ($null -eq $root -or $root.Current.ProcessId -ne $OwnerId -or
        $root.Current.NativeWindowHandle -ne $WindowHandle -or $root.Current.IsOffscreen) { exit 3 }
    $condition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $name),
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty, $type))
    $root.FindAll([Windows.Automation.TreeScope]::Descendants,$condition)
}
function Text-Count($expected) {
    $exact = @(Find-Exact $expected $label).Count
    if ($exact -ne 0) { return $exact }
    # Electron can expose interpolated text as consecutive text leaves.
    # Require the complete expected text, never a partial match or status alone.
    if ($root.Current.ProcessId -ne $OwnerId -or $root.Current.NativeWindowHandle -ne $WindowHandle -or
        $root.Current.IsOffscreen) { exit 3 }
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty, $label)
    $nodes = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$condition)
    if ($nodes.Count -gt 512) { exit 10 }
    $wanted = [regex]::Replace($expected,'\s+','')
    $pending = ''
    $matched = 0
    foreach ($node in $nodes) {
        $name = [regex]::Replace($node.Current.Name,'\s+','')
        if ($name.Length -eq 0) { continue }
        if ($name.Length -gt $wanted.Length) { $pending = ''; continue }
        $next = $pending + $name
        if (!$wanted.StartsWith($next,[StringComparison]::Ordinal)) { $next = $name }
        if ($next -ceq $wanted) { $matched++; $pending = ''; continue }
        $pending = if ($wanted.StartsWith($next,[StringComparison]::Ordinal)) { $next } else { '' }
    }
    return $matched
}
function Assert-Selection {
    if (@(Find-Exact ($Run + $selectedSuffix) $button).Count -ne 1 -or
        @(Find-Exact ($Neighbor + $selectedSuffix) $button).Count -ne 0) { exit 4 }
}
function Invoke-Unique($name, $failure, [bool]$requiresQuestion, $phase) {
    for ($i = 0; $i -lt 16; $i++) {
        Assert-Selection
        $items = @(Find-Exact $name $button)
        if ($items.Count -gt 1) { exit $failure }
        if ($items.Count -eq 1 -and $items[0].Current.IsEnabled) {
            $invoke = $null
            if ($requiresQuestion -and (Text-Count $question) -ne 1) { exit 6 }
            if (!$items[0].TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit $failure }
            Phase $phase
            $invoke.Invoke()
            return
        }
        Start-Sleep -Milliseconds 250
    }
    exit $failure
}
Phase 'SELECTED_RUN'
for ($i = 0; $i -lt 24 -and @(Find-Exact ($Run + $selectedSuffix) $button).Count -eq 0; $i++) {
    Start-Sleep -Milliseconds 250
}
Assert-Selection
# Reopen the existing exact selection once, forcing a fresh bridge snapshot.
Invoke-Unique ($Run + $selectedSuffix) 4 $false "INVOKE_RUN"
if ($Mode -ceq 'after') {
    Phase 'STOPPED_ROW'
    for ($i = 0; $i -lt 24; $i++) {
        Assert-Selection
        if ((Text-Count $stopped) -eq 1 -and
            @(Find-Exact 'Stop Peer' $button).Count -eq 0 -and
            @(Find-Exact $confirm $button).Count -eq 0 -and (Text-Count $question) -eq 0) {
            [Console]::WriteLine('STOP_AFTER_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    }
    if ((Text-Count $stopped) -eq 1) { exit 13 }
    exit 8
}
if ((Text-Count $question) -ne 0 -or @(Find-Exact $confirm $button).Count -ne 0) { exit 11 }
Phase 'STOP_CONTROL'
Invoke-Unique 'Stop Peer' 5 $false 'INVOKE_STOP'
# Invoke is asynchronous. The confirmation is found in a fresh owned tree.
Phase 'CONFIRMATION_QUESTION'
for ($i = 0; $i -lt 20 -and (Text-Count $question) -eq 0; $i++) {
    Assert-Selection
    Start-Sleep -Milliseconds 250
}
if ((Text-Count $question) -ne 1) {
    if (@(Find-Exact $confirm $button).Count -eq 1) { exit 12 }
    exit 6
}
if ($Mode -ceq 'cancel') { Invoke-Unique $cancel 7 $true 'INVOKE_DIALOG' } else { Invoke-Unique $confirm 7 $true 'INVOKE_DIALOG' }
Phase 'DIALOG_CLOSED'
for ($i = 0; $i -lt 20; $i++) {
    Assert-Selection
    if (@(Find-Exact $confirm $button).Count -eq 0 -and (Text-Count $question) -eq 0) {
        [Console]::WriteLine('STOP_DIALOG_UIA_MATCHED')
        exit 0
    }
    Start-Sleep -Milliseconds 250
}
exit 9
