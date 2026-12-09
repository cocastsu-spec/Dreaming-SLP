param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$NeighborRun, [string]$Own,
      [string]$Neighbor, [int]$Committed, [string]$Button)
$ErrorActionPreference = 'Stop'
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Committed -notin (0, 2) -or
    $Run -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or
    $NeighborRun -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or $Run -ceq $NeighborRun -or
    $Own -cnotmatch '^(ALPHAFILE|BRAVOFILE)$' -or $Neighbor -cnotmatch '^(ALPHAFILE|BRAVOFILE)$' -or
    $Own -ceq $Neighbor -or $Button -cne ('Xem file thay ' + [char]0x0111 + [char]0x1ED5 + 'i')) { exit 3 }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$handle = [IntPtr]::new($WindowHandle)
$root = [Windows.Automation.AutomationElement]::FromHandle($handle)
function Assert-FixtureWindow {
    if ($null -eq $root -or $root.Current.ProcessId -ne $OwnerId -or $root.Current.NativeWindowHandle -ne $WindowHandle -or
        $root.Current.IsOffscreen) { exit 3 }
}
function Find-Exact($name, $type) {
    $condition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $name),
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty, $type))
    $root.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
}
function Scroll-ResultToView($heading, $buttonNode) {
    Assert-FixtureWindow
    if ($null -ne $heading) {
        $item = $null
        if ($heading.TryGetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern, [ref]$item)) {
            Assert-FixtureWindow
            $item.ScrollIntoView()
            return
        }
    }
    # Only the opened File Changes button's nearest scrollable ancestor, never
    # global focus, keyboard input, another app, or the desktop root.
    $walker = [Windows.Automation.TreeWalker]::ControlViewWalker
    $rootId = $root.GetRuntimeId() -join ','
    $node = $buttonNode
    for ($depth = 0; $depth -lt 12; $depth++) {
        $node = $walker.GetParent($node)
        if ($null -eq $node -or ($node.GetRuntimeId() -join ',') -eq $rootId) { return }
        $scroll = $null
        if ($node.TryGetCurrentPattern([Windows.Automation.ScrollPattern]::Pattern, [ref]$scroll) -and
            $scroll.Current.VerticallyScrollable) {
            Assert-FixtureWindow
            $scroll.SetScrollPercent([Windows.Automation.ScrollPattern]::NoScroll, 0)
            return
        }
    }
}
$buttonType = [Windows.Automation.ControlType]::Button
$labels = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Text)
$buttonNode = $null
for ($attempt = 0; $attempt -lt 12; $attempt++) {
    Assert-FixtureWindow
    $buttons = @(Find-Exact $Button $buttonType)
    if ($buttons.Count -gt 1) { exit 4 }
    if ($buttons.Count -eq 1 -and $buttons[0].Current.IsEnabled) {
        $buttonNode = $buttons[0]
        break
    }
    Start-Sleep -Milliseconds 350
}
if ($null -eq $buttonNode) { exit 4 }
Assert-FixtureWindow
# The exact isolated window and run fixture are already checked by the Python harness.
# This uses the OS accessibility action, not fake input or a worker request.
$invoke = $null
if (!$buttonNode.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$invoke)) { exit 5 }
Assert-FixtureWindow
$invoke.Invoke()
$status = 7
$scopeText = '^Run ' + $Run + '\s+.\s+Task same-task\s+.\s+L.n giao 1$'
$neighborScope = '^Run ' + $NeighborRun + '\s+.\s+Task same-task\b'
$headingCondition = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::NameProperty, 'File Changes')
$Pending = 2 - $Committed
function Test-ResultLabels([string[]]$names) {
    if (@($names -cmatch $scopeText).Count -ne 1) { return 6 }
    if (@($names -match ("\bcommit: $Committed\b.*\bcommit: $Pending\b")).Count -ne 1) { return 8 }
    if (@($names -match ('\b' + $Own + '\.md$')).Count -ne 1 -or
        @($names -match '\bSHAREDFILE\.md$').Count -ne 1) { return 9 }
    return 0
}
for ($attempt = 0; $attempt -lt 12; $attempt++) {
    Assert-FixtureWindow
    $nodes = $root.FindAll([Windows.Automation.TreeScope]::Descendants, $labels)
    if ($nodes.Count -gt 3000) { exit 9 }
    $names = [System.Collections.Generic.List[string]]::new()
    $visible = [System.Collections.Generic.List[string]]::new()
    foreach ($node in $nodes) {
        $row = $node.Current
        $label = $row.Name
        $names.Add($label)
        if (!$row.IsOffscreen) { $visible.Add($label) }
    }
    # Even offscreen neighbor names invalidate either proof.
    if (@($names.ToArray() -match ('\b' + $Neighbor + '\.md$')).Count -or
        @($names.ToArray() -match $neighborScope).Count) { exit 10 }
    if (@($names.ToArray() -match '^Ch.*worktree c.a Task\.').Count) { exit 11 }
    $headings = $root.FindAll([Windows.Automation.TreeScope]::Descendants, $headingCondition)
    $shownHeading = $false
    foreach ($heading in $headings) { if (!$heading.Current.IsOffscreen) { $shownHeading = $true; break } }
    $status = if ($headings.Count -eq 0) { 7 } elseif (!$shownHeading) { 12 } else { Test-ResultLabels ($visible.ToArray()) }
    if ($status -eq 0) {
        Assert-FixtureWindow
        [Console]::WriteLine('FILE_VIEW_UIA_MATCHED')
        exit 0
    }
    if ($attempt -eq 2 -and $headings.Count -le 1) {
        $offscreen = if ($headings.Count -eq 1) { $headings[0] } else { $null }
        try { Scroll-ResultToView $offscreen $buttonNode }
        catch [Windows.Automation.ElementNotAvailableException] { exit 13 }
        catch [System.InvalidOperationException] { exit 13 }
    }
    # Record a separate, weaker proof only on an exact scoped accessibility
    # result. It does not claim its rows were in the viewport or painted.
    if ($attempt -eq 11 -and $headings.Count -gt 0) {
        $treeStatus = Test-ResultLabels ($names.ToArray())
        if ($treeStatus -ne 0) { exit $treeStatus }
        Assert-FixtureWindow
        [Console]::WriteLine('FILE_VIEW_UIA_TREE_ONLY')
        exit 0
    }
    Start-Sleep -Milliseconds 350
}
exit $status
