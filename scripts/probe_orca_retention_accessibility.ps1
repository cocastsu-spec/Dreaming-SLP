param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$Neighbor, [string]$Stage)
$ErrorActionPreference = 'Stop'
$uuid = '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Run -cnotmatch $uuid -or $Neighbor -cnotmatch $uuid -or
    $Run -ceq $Neighbor -or $Stage -cnotin @('select','dirty','clean','stop','released')) { exit 3 }
function Write-Phase($phase) {
    if ($Stage -ceq 'select') { [Console]::Error.WriteLine('RETENTION_SELECT_' + $phase) }
}
Write-Phase 'ASSEMBLY_LOADING'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Write-Phase 'ROOT_ATTACHING'
$root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($WindowHandle))
function Decode($b64) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64)) }
function Assert-Window {
    if ($null -eq $root -or $root.Current.ProcessId -ne $OwnerId -or
        $root.Current.NativeWindowHandle -ne $WindowHandle -or $root.Current.IsOffscreen) { exit 3 }
}
$button = [Windows.Automation.ControlType]::Button
$label = [Windows.Automation.ControlType]::Text
$selected = Decode 'ICjEkWFuZyB4ZW0p'
$dirty = Decode 'R2nhu68gd29ya3RyZWU6IGPDsm4gZmlsZSB0aGF5IMSR4buVaSwgZmlsZSBt4bubaSBob+G6t2MgZmlsZSBi4buLIEdpdCBpZ25vcmUu'
$clean = Decode 'Q2jGsGEgdGjhuqV5IHRoYXkgxJHhu5VpIHRyb25nIHdvcmt0cmVlLiDEkMOieSBraMO0bmcgcGjhuqNpIHF1eeG7gW4gZOG7jW4u'
$released = Decode 'V29ya3RyZWUgxJHDoyDEkcaw4bujYyB0aMOhbyB0aGVvIGJpw6puIG5o4bqtbjsgY2jDrW5oIHPDoWNoIGdp4buvIHRoxrAgbeG7pWMgZOG7ryBsaeG7h3Uu'
$disclaimer = Decode 'Q2jhu4kgxJHhu41jIGzhuqduIG7DoHkuIENoxrBhIHjDoWMgbmjhuq1uIHh14bqldCBhcnRpZmFjdCBob+G6t2MgZOG7q25nIHRp4bq/biB0csOsbmgu'
$read = Decode 'S2nhu4NtIHRyYSBsw70gZG8gZ2nhu68gd29ya3RyZWU='
$stop = Decode 'ROG7q25nIHRvw6BuIGLhu5kgUnVu'
$confirm = Decode 'WMOhYyBuaOG6rW4gZOG7q25nIHRvw6BuIGLhu5kgUnVu'
$stopped = Decode 'xJDDoyBjaOG6t24gUnVuOyBraMO0bmcgY8OzIGzhu4duaCBraOG7n2kgY2jhuqF5IGPhuqduIGjhu6d5Lg=='
$draftSuffix = Decode 'PyBSdW4gc+G6vSBraMO0bmcgbmjhuq1uIHRow6ptIMSRaeG7gXUgcGjhu5FpLiDEkMOieSBraMO0bmcgcGjhuqNpIFN0b3AgbeG7mXQgUGVlci4='
$reasons = @($dirty,$clean,$released,$disclaimer)

function Find-Exact($name, $kind) {
    Assert-Window
    $condition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$name),
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,$kind))
    $root.FindAll([Windows.Automation.TreeScope]::Descendants,$condition)
}
# Electron can expose the interpolated confirmation as adjacent text leaves.
function Draft-Count($expected) {
    $count = @(Find-Exact $expected $label).Count
    if ($count -ne 0) { return $count }
    Assert-Window
    $query = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,$label)
    $nodes = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$query)
    if ($nodes.Count -gt 512) { exit 6 }
    $wanted = [regex]::Replace($expected,'\s+','')
    $prefix = ''
    foreach ($node in $nodes) {
        $leaf = [regex]::Replace($node.Current.Name,'\s+','')
        if (!$leaf) { continue }
        $next = $prefix + $leaf
        if (!$wanted.StartsWith($next,[StringComparison]::Ordinal)) { $next = $leaf }
        if ($next -ceq $wanted) { $count++; $prefix = ''; continue }
        $prefix = if ($wanted.StartsWith($next,[StringComparison]::Ordinal)) { $next } else { '' }
    }
    return $count
}
function Names-OfType($names,$kind) {
    $conditions = foreach ($name in $names) {
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$name)
    }
    return [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,$kind),
        [Windows.Automation.OrCondition]::new([Windows.Automation.Condition[]]$conditions))
}
$selectionQuery = Names-OfType @(($Run+$selected),($Neighbor+$selected),$Run) $button
$reasonQuery = Names-OfType $reasons $label
$selectionCache = [Windows.Automation.CacheRequest]::new()
$selectionCache.Add([Windows.Automation.AutomationElement]::NameProperty)
$selectionCache.Add([Windows.Automation.AutomationElement]::IsEnabledProperty)
function Read-Selection {
    Assert-Window
    $active = $selectionCache.Activate()
    try { $rows = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$selectionQuery) }
    finally { $active.Dispose() }
    return @{
        Selected = @($rows | Where-Object { $_.Cached.Name -ceq ($Run+$selected) })
        Neighbor = @($rows | Where-Object { $_.Cached.Name -ceq ($Neighbor+$selected) })
        Target = @($rows | Where-Object { $_.Cached.Name -ceq $Run })
    }
}
function Is-Selected($snapshot) {
    if ($null -eq $snapshot) { $snapshot = Read-Selection }
    return ($snapshot.Selected.Count -eq 1 -and $snapshot.Neighbor.Count -eq 0)
}
function No-Retention {
    Assert-Window
    return ($root.FindAll([Windows.Automation.TreeScope]::Descendants,$reasonQuery).Count -eq 0)
}
function Press-Exact($text, $selectionRequired) {
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ($selectionRequired -and !(Is-Selected)) { exit 4 }
        $nodes = @(Find-Exact $text $button)
        if ($nodes.Count -gt 1) { exit 5 }
        if ($nodes.Count -eq 1 -and $nodes[0].Current.IsEnabled) {
            $invoke = $null
            if (!$nodes[0].TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit 5 }
            Assert-Window
            if ($selectionRequired -and !(Is-Selected)) { exit 4 }
            $invoke.Invoke()
            return
        }
        Start-Sleep -Milliseconds 200
    } while ($deadline.Elapsed.TotalSeconds -lt 6)
    exit 5
}
function Wait-For($condition, $failure) {
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    do {
        Assert-Window
        if (& $condition) { return }
        Start-Sleep -Milliseconds 250
    } while ($deadline.Elapsed.TotalSeconds -lt 8)
    exit $failure
}

if ($Stage -ceq 'select') {
    # A reopened panel can select the persisted Run while its controls mount.
    # Wait for one exact selected Run before deciding whether to switch.
    Write-Phase 'SELECTION_READING'
    Wait-For {
        $state = Read-Selection
        (Is-Selected $state) -or ($state.Neighbor.Count -eq 1 -and $state.Selected.Count -eq 0)
    } 9
    if (!(Is-Selected)) {
        # Fetch an exact current target from one same-window snapshot.
        # No repeat Invoke if its effect has not been observed.
        Write-Phase 'TARGET_READING'
        Wait-For {
            $state = Read-Selection
            $state.Neighbor.Count -eq 1 -and $state.Selected.Count -eq 0 -and
                $state.Target.Count -eq 1 -and $state.Target[0].Cached.IsEnabled
        } 10
        $state = Read-Selection
        if ($state.Neighbor.Count -ne 1 -or $state.Selected.Count -ne 0 -or
            $state.Target.Count -ne 1 -or !$state.Target[0].Cached.IsEnabled) { exit 10 }
        $target = $state.Target[0]
        $invoke = $null
        if (!$target.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit 10 }
        Assert-Window
        if ($target.Current.Name -cne $Run -or !$target.Current.IsEnabled -or
            $state.Neighbor[0].Current.Name -cne ($Neighbor+$selected)) { exit 10 }
        Write-Phase 'SWITCH_ATTEMPTED'
        $invoke.Invoke()
        Write-Phase 'SWITCH_VERIFYING'
    } else {
        Write-Phase 'RESTORED_VERIFYING'
    }
    Wait-For { (Is-Selected) -and (No-Retention) } 4
} elseif ($Stage -ceq 'stop') {
    if (!(Is-Selected) -or @(Find-Exact $stopped $label).Count -ne 0) { exit 4 }
    Press-Exact $stop $true
    $draft = $stop + ' ' + $Run + $draftSuffix
    Wait-For { (Is-Selected) -and (Draft-Count $draft) -eq 1 } 6
    Press-Exact $confirm $true
    Wait-For { (Is-Selected) -and (No-Retention) -and @(Find-Exact $stopped $label).Count -eq 1 } 7
} else {
    if (!(Is-Selected)) { exit 4 }
    $reason = if ($Stage -ceq 'dirty') { $dirty } elseif ($Stage -ceq 'clean') { $clean } else { $released }
    # A previous label may not prove a newly observed read.
    if (@(Find-Exact $reason $label).Count -ne 0) { exit 8 }
    Press-Exact $read $true
    Wait-For {
        if (!(Is-Selected) -or @(Find-Exact $reason $label).Count -ne 1 -or
            @(Find-Exact $disclaimer $label).Count -ne 1) { return $false }
        foreach ($other in @($dirty,$clean,$released)) {
            if ($other -cne $reason -and @(Find-Exact $other $label).Count -ne 0) { return $false }
        }
        return $true
    } 8
}
[Console]::WriteLine('WORKTREE_RETENTION_UIA_MATCHED')
exit 0
