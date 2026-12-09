param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$Neighbor, [string]$Status, [int]$Sequence)
$ErrorActionPreference = 'Stop'
$uuid = '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Run -cnotmatch $uuid -or $Neighbor -cnotmatch $uuid -or
    $Run -ceq $Neighbor -or $Sequence -lt 1 -or $Sequence -gt 100 -or
    $Status -cnotin @('NEEDS_VERIFICATION','VERIFICATION_FAILED','READY_FOR_LEAD','COMPLETED')) { exit 3 }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$handle = [IntPtr]::new($WindowHandle)
$root = [Windows.Automation.AutomationElement]::FromHandle($handle)
function Decode($encoded) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)) }
$selectedSuffix = Decode 'ICjEkWFuZyB4ZW0p'
$goalButton = Decode 'xJDhu41jIHRy4bqhbmcgdGjDoWkgbmdoaeG7h20gdGh1'
$knownGate = @{
    NEEDS_VERIFICATION = 'aW50ZWdyYXRpb246IENoxrBhIHjDoWMgbWluaA=='
    VERIFICATION_FAILED = 'aW50ZWdyYXRpb246IENoxrBhIMSR4bqhdA=='
    READY_FOR_LEAD = 'aW50ZWdyYXRpb246IMSQ4bqhdA=='
    COMPLETED = 'aW50ZWdyYXRpb246IMSQ4bqhdA=='
}
$knownLabel = @{
    NEEDS_VERIFICATION = 'Q2jhu50ga2nhu4NtIHRo4butIHTDrWNoIGjhu6NwIMSR4buZYyBs4bqtcA=='
    VERIFICATION_FAILED = 'S2nhu4NtIHRo4butIHTDrWNoIGjhu6NwIGNoxrBhIMSR4bqhdA=='
    READY_FOR_LEAD = 'xJDDoyDEkeG6oXQga2nhu4NtIHRo4butLCBjaOG7nSBMZWFkIGvhur90IHRow7pjIFJ1bg=='
    COMPLETED = 'UnVuIMSRw6MgaG/DoG4gdGjDoG5o'
}
$expected = (Decode $knownLabel[$Status]) + (Decode 'IMK3IFPhu7Ega2nhu4duICM=') + $Sequence
$gate = Decode $knownGate[$Status]
$counter = Decode 'VGFzayDEkcOjIG5naGnhu4dtIHRodTogMS8xIMK3IFnDqnUgY+G6p3UgY2jhu50gTGVhZDogMA=='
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
function Assert-Selection {
    if (@(Find-Exact ($Run + $selectedSuffix) $button).Count -ne 1 -or
        @(Find-Exact ($Neighbor + $selectedSuffix) $button).Count -ne 0) { exit 4 }
}
function Press-Exact($name) {
    for ($attempt=0; $attempt -lt 16; $attempt++) {
        Assert-Selection
        $items = @(Find-Exact $name $button)
        if ($items.Count -gt 1) { exit 5 }
        if ($items.Count -eq 1 -and $items[0].Current.IsEnabled) {
            $invoke = $null
            if (!$items[0].TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit 5 }
            $invoke.Invoke()
            return
        }
        Start-Sleep -Milliseconds 250
    }
    exit 5
}
for ($attempt=0; $attempt -lt 24 -and @(Find-Exact ($Run + $selectedSuffix) $button).Count -eq 0; $attempt++) {
    Start-Sleep -Milliseconds 250
}
Assert-Selection
if ((Text-Count $expected) -ne 0) { exit 7 }
Press-Exact ($Run + $selectedSuffix)
Press-Exact $goalButton
for ($attempt=0; $attempt -lt 20; $attempt++) {
    Assert-Selection
    if ((Text-Count $expected) -eq 1 -and (Text-Count $gate) -eq 1 -and (Text-Count $counter) -eq 1) {
        [Console]::WriteLine('GOAL_UIA_MATCHED')
        exit 0
    }
    Start-Sleep -Milliseconds 250
}
exit 6
