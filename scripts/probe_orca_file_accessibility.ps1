param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$NeighborRun, [string]$Own,
      [string]$Neighbor, [int]$Committed, [string]$Button, [string]$Mode = "Files")
$ErrorActionPreference = 'Stop'
function Phase($name) {
    [Console]::WriteLine('FILE_STAGE_' + $name)
    [Console]::Out.Flush()
}
$peerButton = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('S2nhu4NtIHRyYSBQZWVyIMSRYW5nIGNo4bqheQ=='))
$peerTimePrefix = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('S2nhu4NtIHRyYSBsw7pjIA=='))
$peerUnknownSuffix = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('IChnaeG7nSBtw6F5KTogQ2jGsGEgeMOhYyBtaW5oIMSRxrDhu6NjIHRy4bqhbmcgdGjDoWkgcnVudGltZQ=='))
$peerRuntimeSuffix = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('IChnaeG7nSBtw6F5KTogUnVudGltZSBiw6FvIA=='))
$peerUnavailablePattern = '^' + [regex]::Escape($peerTimePrefix) + '[0-9][0-9/:,. -]{9,47}' + [regex]::Escape($peerUnknownSuffix) + '$'
$expectedButton = if ($Mode -ceq 'PeerFallback') { $peerButton } else { 'Xem file thay ' + [char]0x0111 + [char]0x1ED5 + 'i' }
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Committed -notin (0, 2) -or
    $Run -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or
    $NeighborRun -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or $Run -ceq $NeighborRun -or
    $Own -cnotmatch '^(ALPHAFILE|BRAVOFILE)$' -or $Neighbor -cnotmatch '^(ALPHAFILE|BRAVOFILE)$' -or
    $Own -ceq $Neighbor -or $Mode -cnotin @('Files','PeerFallback') -or $Button -cne $expectedButton) { exit 3 }
Phase 'LOAD_ASSEMBLIES'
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
$textCache = [Windows.Automation.CacheRequest]::new()
$textCache.TreeScope = [Windows.Automation.TreeScope]::Element
$textCache.TreeFilter = [Windows.Automation.Automation]::RawViewCondition
$textCache.Add([Windows.Automation.AutomationElement]::NameProperty)
$textCache.Add([Windows.Automation.AutomationElement]::IsOffscreenProperty)
function Get-TextSnapshot {
    Assert-FixtureWindow
    # Fetch name and visibility together instead of one cross-process query
    # per row. The active cache is scoped to this fresh Read, not Invoke.
    $active = $textCache.Activate()
    try { $root.FindAll([Windows.Automation.TreeScope]::Descendants, $labels) }
    finally { $active.Dispose() }
}
function Test-PeerFallback([bool]$before) {
    Assert-FixtureWindow
    $rows = @(Get-TextSnapshot)
    if ($rows.Count -gt 3000) { return 14 }
    $seen = $false
    foreach ($node in $rows) {
        $name = $node.Cached.Name
        if (($name.StartsWith($peerTimePrefix,[StringComparison]::Ordinal) -and
             $name.Contains($peerRuntimeSuffix)) -or
            $name.StartsWith(('peer-' + $NeighborRun + ':'),[StringComparison]::Ordinal)) { return 10 }
        if ($name -cmatch $peerUnavailablePattern) { $seen = $true }
    }
    if ($before -and $seen) { return 15 }
    if ($before -or $seen) { return 0 }
    return 14
}
Phase 'FIND_CONTROL'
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
if ($Mode -ceq 'PeerFallback') {
    Phase 'PEER_BASELINE'
    $baseline = Test-PeerFallback $true
    if ($baseline -ne 0) { exit $baseline }
}
Phase 'INVOKE_CONTROL'
$invoke.Invoke()
if ($Mode -ceq 'PeerFallback') {
    Phase 'PEER_READBACK'
    for ($attempt = 0; $attempt -lt 18; $attempt++) {
        $status = Test-PeerFallback $false
        if ($status -eq 0) {
            Assert-FixtureWindow
            [Console]::WriteLine('PEER_FALLBACK_UIA_MATCHED')
            exit 0
        }
        if ($status -ne 14) { exit $status }
        Start-Sleep -Milliseconds 350
    }
    exit 14
}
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
Phase 'FILE_READBACK'
for ($attempt = 0; $attempt -lt 12; $attempt++) {
    Assert-FixtureWindow
    $nodes = @(Get-TextSnapshot)
    if ($nodes.Count -gt 3000) { exit 9 }
    $names = [System.Collections.Generic.List[string]]::new()
    $visible = [System.Collections.Generic.List[string]]::new()
    foreach ($node in $nodes) {
        $row = $node.Cached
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
        Phase 'SCROLL_RESULT'
        try { Scroll-ResultToView $offscreen $buttonNode; Phase 'FILE_READBACK' }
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
