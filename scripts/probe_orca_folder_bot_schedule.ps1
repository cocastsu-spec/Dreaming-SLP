param([long]$WindowHandle, [int]$OwnerId, [string]$Bot, [string]$Run, [string]$Stage)
$ErrorActionPreference = 'Stop'
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Bot -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or
    $Run -cnotmatch '^[A-Za-z0-9_-]{1,80}$' -or $Stage -cnotin @('scheduled','neighbor')) { exit 3 }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($WindowHandle))
function Decode($encoded) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)) }
$expectedProfile = $Bot + (Decode 'OiDEkMaw4bujYyBi4bqtdA==')
$expectedWake = $Run + (Decode 'IMK3IFRoZW8gbOG7i2NoIMK3IFJ1biDEkWFuZyBt4buf')
$expectedBudget = if ($Stage -ceq 'scheduled') {
    Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDEvMiDCtyBDw7JuIDE='
} else { Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDAvMiDCtyBDw7JuIDI=' }
$expectedCount = if ($Stage -ceq 'scheduled') { 1 } else { 0 }
$button = [Windows.Automation.ControlType]::Button
$label = [Windows.Automation.ControlType]::Text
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
    if ($nodes.Count -gt 512) { exit 8 }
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
$node = $null
for ($attempt=0; $attempt -lt 24; $attempt++) {
    $items = @(Find-Exact $Bot $button)
    if ($items.Count -gt 1) { exit 4 }
    if ($items.Count -eq 1 -and $items[0].Current.IsEnabled) { $node=$items[0]; break }
    Start-Sleep -Milliseconds 250
}
if ($null -eq $node -or (Text-Count $expectedProfile) -ne 0) { exit 4 }
$invoke = $null
if (!$node.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit 4 }
$invoke.Invoke()
for ($attempt=0; $attempt -lt 20; $attempt++) {
    if ((Text-Count $expectedProfile) -eq 1 -and (Text-Count $expectedBudget) -eq 1 -and
        (Text-Count $expectedWake) -eq $expectedCount) {
        [Console]::WriteLine('BOT_UIA_MATCHED')
        exit 0
    }
    Start-Sleep -Milliseconds 250
}
exit 6
