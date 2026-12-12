param([long]$WindowHandle, [int]$OwnerId, [string]$Run, [string]$Neighbor, [string]$Status, [int]$Sequence, [string]$QuotaModel = '', [string]$QuotaHelper = '', [string]$QuotaHelperSha = '', [string]$CompileQuotaHelper = '')
$ErrorActionPreference = 'Stop'
function Register-QuotaInputHelper([string]$AssemblyPath = '') {
    $definition = @'
using System;
using System.Runtime.InteropServices;
public static class QuotaFixtureFocus {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] private static extern uint SendInput(uint count, [In] Input[] inputs, int size);
    [DllImport("user32.dll")] private static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] private static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr window, uint flags);
    [StructLayout(LayoutKind.Sequential)]
    private struct Point { public int X, Y; }

    [StructLayout(LayoutKind.Sequential)]
    private struct Input { public uint Kind; public Payload Data; }
    [StructLayout(LayoutKind.Explicit)]
    private struct Payload {
        [FieldOffset(0)] public Keyboard Key;
        [FieldOffset(0)] public Mouse Pointer;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct Keyboard { public ushort Key, Scan; public uint Flags, Time; public UIntPtr Extra; }
    [StructLayout(LayoutKind.Sequential)]
    private struct Mouse { public int X, Y; public uint Data, Flags, Time; public UIntPtr Extra; }

    private static Input Key(ushort key, ushort scan, uint flags) {
        return new Input { Kind = 1, Data = new Payload {
            Key = new Keyboard { Key = key, Scan = scan, Flags = flags }
        }};
    }
    public static bool ClickFixtureButton(IntPtr window, uint pid, int x, int y) {
        int size = Marshal.SizeOf(typeof(Input));
        if (size != (IntPtr.Size == 8 ? 40 : 28)) return false;
        foreach (int key in new[] {0x01, 0x02, 0x04, 0x10, 0x11, 0x12, 0x5b, 0x5c}) {
            if ((GetAsyncKeyState(key) & 0x8000) != 0) return false;
        }
        uint actualPid;
        if (GetWindowThreadProcessId(window, out actualPid) == 0 || actualPid != pid ||
            GetForegroundWindow() != window) return false;
        Point target = new Point { X = x, Y = y };
        if (GetAncestor(WindowFromPoint(target), 2) != window || !SetCursorPos(x, y)) return false;
        Point current;
        if (!GetCursorPos(out current) || current.X != x || current.Y != y ||
            GetAncestor(WindowFromPoint(current), 2) != window || GetForegroundWindow() != window) return false;
        return SendInput(2, new[] {
            new Input { Kind = 0, Data = new Payload { Pointer = new Mouse { Flags = 0x0002 } } },
            new Input { Kind = 0, Data = new Payload { Pointer = new Mouse { Flags = 0x0004 } } }
        }, size) == 2;
    }
    public static bool EnterFixtureModel(IntPtr window, uint pid, string model) {
        if (model != "supported-fixture-model" && model != "unsupported-fixture-model") return false;
        int size = Marshal.SizeOf(typeof(Input));
        if (size != (IntPtr.Size == 8 ? 40 : 28)) return false;
        Input[] events = new Input[4 + 2 * model.Length];
        events[0] = Key(0x11, 0, 0);
        events[1] = Key(0x41, 0, 0);
        events[2] = Key(0x41, 0, 2);
        events[3] = Key(0x11, 0, 2);
        for (int i = 0; i < model.Length; i++) {
            events[4 + 2*i] = Key(0, model[i], 4);
            events[5 + 2*i] = Key(0, model[i], 6);
        }
        foreach (int modifier in new[] {0x10, 0x11, 0x12, 0x5b, 0x5c}) {
            if ((GetAsyncKeyState(modifier) & 0x8000) != 0) return false;
        }
        uint actualPid;
        if (GetWindowThreadProcessId(window, out actualPid) == 0 || actualPid != pid ||
            GetForegroundWindow() != window) return false;
        uint count = (uint)events.Length;
        return SendInput(count, events, size) == count;
    }
}
'@
    if ($AssemblyPath -cne '') {
        Add-Type -TypeDefinition $definition -OutputAssembly $AssemblyPath
    } else {
        Add-Type -TypeDefinition $definition
    }
}
if ($CompileQuotaHelper -cne '') {
    if ($WindowHandle -ne 0 -or $OwnerId -ne 0 -or $QuotaModel -cne '' -or $QuotaHelper -cne '' -or
        ![IO.Path]::IsPathRooted($CompileQuotaHelper) -or
        [IO.Path]::GetFileName($CompileQuotaHelper) -cne 'quota-fixture.dll' -or
        (Test-Path -LiteralPath $CompileQuotaHelper)) { exit 39 }
    try { Register-QuotaInputHelper $CompileQuotaHelper } catch { exit 39 }
    [Console]::WriteLine('QUOTA_HELPER_PREPARED')
    exit 0
}
$uuid = '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
$quotaOnly = $Status -ceq 'QUOTA_MODEL_POLICY' -and $Run -ceq 'NO_RUN' -and $Neighbor -ceq 'NO_RUN' -and $Sequence -eq 0
$dependencyOnly = $Status -cin @('BROWSER_DEPENDENCY_BLOCKED','BROWSER_DEPENDENCY_READY')
if ($dependencyOnly -and ($Neighbor -cne 'NO_NEIGHBOR' -or $Run -cnotmatch $uuid -or $Sequence -ne 1)) { exit 3 }
if (($QuotaHelper -cne '' -and ($QuotaModel -ceq '' -or $QuotaHelperSha -cnotmatch '^[a-f0-9]{64}$')) -or
    ($QuotaHelper -ceq '' -and ($QuotaHelperSha -cne '' -or $QuotaModel -cne '')) -or
    ($QuotaModel -cne '' -and (!$quotaOnly -or $QuotaModel -cnotin @('SUPPORTED','UNSUPPORTED'))) -or
    $WindowHandle -le 0 -or $OwnerId -le 0 -or (!$quotaOnly -and !$dependencyOnly -and ($Run -cnotmatch $uuid -or
    $Neighbor -cnotmatch $uuid -or $Run -ceq $Neighbor -or $Sequence -lt 1 -or $Sequence -gt 100)) -or
    $Status -cnotin @('NEEDS_VERIFICATION','VERIFICATION_FAILED','READY_FOR_LEAD','WAITING_TOOL_WRITE','COMPLETED','LEAD_FOCUS_DEFAULT_DENIED','MOTION_TOGGLE','MOTION_REFRESH','QUOTA_CACHED_AGE','QUOTA_MODEL_POLICY','REVIEW_HISTORY','RUN_JOURNAL','PEER_BOARD','MCP_REVOKE_CANCEL','MCP_REVOKE_CONFIRM','BROWSER_DEPENDENCY_BLOCKED','BROWSER_DEPENDENCY_READY')) { exit 3 }
if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_PROCESS_STARTED") }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$handle = [IntPtr]::new($WindowHandle)
if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_ROOT_REQUESTED") }
$root = [Windows.Automation.AutomationElement]::FromHandle($handle)
if ($QuotaModel -cne '' -and $null -ne $root) { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_ROOT_OBTAINED") }
function Decode($encoded) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)) }
$selectedSuffix = Decode 'ICjEkWFuZyB4ZW0p'
$goalButton = Decode 'xJDhu41jIHRy4bqhbmcgdGjDoWkgbmdoaeG7h20gdGh1'
$knownGate = @{
    NEEDS_VERIFICATION = 'aW50ZWdyYXRpb246IENoxrBhIHjDoWMgbWluaA=='
    VERIFICATION_FAILED = 'aW50ZWdyYXRpb246IENoxrBhIMSR4bqhdA=='
    READY_FOR_LEAD = 'aW50ZWdyYXRpb246IMSQ4bqhdA=='
    WAITING_TOOL_WRITE = 'aW50ZWdyYXRpb246IMSQ4bqhdA=='
    COMPLETED = 'aW50ZWdyYXRpb246IMSQ4bqhdA=='
}
$knownLabel = @{
    NEEDS_VERIFICATION = 'Q2jhu50ga2nhu4NtIHRo4butIHTDrWNoIGjhu6NwIMSR4buZYyBs4bqtcA=='
    VERIFICATION_FAILED = 'S2nhu4NtIHRo4butIHTDrWNoIGjhu6NwIGNoxrBhIMSR4bqhdA=='
    READY_FOR_LEAD = 'xJDDoyDEkeG6oXQga2nhu4NtIHRo4butLCBjaOG7nSBMZWFkIGvhur90IHRow7pjIFJ1bg=='
    COMPLETED = 'UnVuIMSRw6MgaG/DoG4gdGjDoG5o'
    WAITING_TOOL_WRITE = 'Q2jhu50gbMaw4bujdCBnaGkgY+G7p2EgY8O0bmcgY+G7pQ=='
}
if ($Status -cin @('NEEDS_VERIFICATION','VERIFICATION_FAILED','READY_FOR_LEAD','WAITING_TOOL_WRITE','COMPLETED')) {
    $expected = (Decode $knownLabel[$Status]) + (Decode 'IMK3IFPhu7Ega2nhu4duICM=') + $Sequence
    $gate = Decode $knownGate[$Status]
}
$pendingForm = Decode 'Rm9ybSB0csOsbmggZHV54buHdCDEkWFuZyBjaOG7nSBwaOG6o24gaOG7k2k6IDEu'
$counter = Decode 'VGFzayDEkcOjIG5naGnhu4dtIHRodTogMS8xIMK3IFnDqnUgY+G6p3UgY2jhu50gTGVhZDogMA=='
$button = [Windows.Automation.ControlType]::Button
$labels = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Text)
$textCache = [Windows.Automation.CacheRequest]::new()
$textCache.TreeScope = [Windows.Automation.TreeScope]::Element
$textCache.TreeFilter = [Windows.Automation.Automation]::RawViewCondition
$textCache.Add([Windows.Automation.AutomationElement]::NameProperty)
function Assert-Window {
    if ($null -eq $root -or $root.Current.ProcessId -ne $OwnerId -or
        $root.Current.NativeWindowHandle -ne $WindowHandle -or $root.Current.IsOffscreen) { exit 3 }
}
function Find-Exact($name, $type) {
    Assert-Window
    $condition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $name),
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty, $type))
    $root.FindAll([Windows.Automation.TreeScope]::Descendants,$condition)
}
function Read-GoalText {
    Assert-Window
    # One fresh UIA snapshot per poll, no cross-process read per label.
    $active = $textCache.Activate()
    try { $nodes = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$labels) }
    finally { $active.Dispose() }
    if ($nodes.Count -gt 512) { exit 8 }
    foreach ($node in $nodes) { $node.Cached.Name }
}
function Text-Count($expected, $texts) {
    $exact = @($texts | Where-Object { $_ -ceq $expected }).Count
    if ($exact -ne 0) { return $exact }
    # Electron can expose interpolated text as consecutive text leaves.
    # Require the complete expected text, never a partial match or status alone.
    $wanted = [regex]::Replace($expected,'\s+','')
    $pending = ''
    $matched = 0
    foreach ($labelText in $texts) {
        $name = [regex]::Replace($labelText,'\s+','')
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
    if ($quotaOnly) { Assert-Window; return }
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
function Switch-ObservedRun($target, $previous) {
    Press-Exact $target
    $script:Run = $target
    $script:Neighbor = $previous
    for ($wait=0; $wait -lt 24 -and @(Find-Exact ($target + $selectedSuffix) $button).Count -eq 0; $wait++) {
        Start-Sleep -Milliseconds 250
    }
    Assert-Selection
}
if ($dependencyOnly) {
    $blocked = Decode 'QuG6o24gY2jhu50gYuG6rXQ6IFRow6BuaCBwaOG6p24gY2jGsGEgc+G6tW4gc8Ogbmc6IHNscC1ydW5ib3gu'
    $ready = Decode 'QuG6o24gxJFhbmcgYuG6rXQ6IMSQ4bunIHRow6BuaCBwaOG6p24gcGjhu6UgdGh14buZYyB0cm9uZyBz4buVIMSRxINuZyBrw70u'
    $backendUnverified = Decode 'Q2jGsGEgeMOhYyBtaW5oIHRyw6xuaCBkdXnhu4d0IMSRYW5nIGNo4bqheS4='
    $expectedLabel = if ($Status -ceq 'BROWSER_DEPENDENCY_BLOCKED') { $blocked } else { $ready }
    $staleLabel = if ($Status -ceq 'BROWSER_DEPENDENCY_BLOCKED') { $ready } else { $blocked }
    Press-Exact (Decode 'xJDhu41jIHRy4bqhbmcgdGjDoWkgdHLDrG5oIGR1eeG7h3QgY+G7p2EgUnVu')
    for ($i=0; $i -lt 24; $i++) {
        Assert-Selection
        $texts = @(Read-GoalText)
        if (@($texts | Where-Object { $_ -ceq $expectedLabel }).Count -eq 1 -and
            @($texts | Where-Object { $_ -ceq $staleLabel }).Count -eq 0 -and
            @($texts | Where-Object { $_ -ceq $backendUnverified }).Count -eq 1) {
            Assert-Selection
            [Console]::WriteLine("${Status}_UIA_MATCHED")
            exit 0
        }
        Start-Sleep -Milliseconds 250
    }
    exit 43
}
if ($Status -cin @('MCP_REVOKE_CANCEL','MCP_REVOKE_CONFIRM')) {
    if ($Sequence -ne 3) { exit 55 }
    $readMcp = Decode 'WGVtIHF1eeG7gW4gTUNQIMSRw6MgbMawdQ=='
    $allowTarget = Decode 'Zml4dHVyZS1wcmltYXJ5L3JlYWQ6IMSQw6MgY+G6pXAgcXV54buBbiBn4buNaSDCtyBwaGnDqm4gYuG6o24gcXV54buBbiAx'
    $allowNeighbor = Decode 'Zml4dHVyZS1uZWlnaGJvci9yZWFkOiDEkMOjIGPhuqVwIHF1eeG7gW4gZ+G7jWkgwrcgcGhpw6puIGLhuqNuIHF1eeG7gW4gMQ=='
    $revokedTarget = Decode 'Zml4dHVyZS1wcmltYXJ5L3JlYWQ6IMSQw6MgdGh1IGjhu5NpIMK3IHBoacOqbiBi4bqjbiBxdXnhu4FuIDI='
    $draft = Decode 'VGh1IGjhu5NpIGZpeHR1cmUtcHJpbWFyeS9yZWFkIGNobyBmaXh0dXJlLW1jcC1wZWVyIHRyb25nIGPhuqMgUnVuIG7DoHksIGtow7RuZyBjaOG7iSBUYXNrIMSRYW5nIHhlbS4='
    $done = Decode 'xJDDoyB0aHUgaOG7k2kgcXV54buBbiBNQ1AgdsOgIGNo4bq3biAxIHnDqnUgY+G6p3UgY8OybiB0cm9uZyBow6BuZyDEkeG7o2kuIEtow7RuZyB4w6FjIG5o4bqtbiBk4burbmcgecOqdSBj4bqndSDEkcOjIGfhu61pLg=='
    $revokeButton = Decode 'VGh1IGjhu5NpIHF1eeG7gW4gZml4dHVyZS1wcmltYXJ5L3JlYWQ='
    $confirmButton = Decode 'WMOhYyBuaOG6rW4gdGh1IGjhu5Np'
    $cancelButton = Decode 'SOG7p3k='

    function Wait-McpLabel([string]$expected, [bool]$present, [int]$failure) {
        for ($i=0; $i -lt 16; $i++) {
            Assert-Selection
            $count = Text-Count $expected @(Read-GoalText)
            if (($present -and $count -eq 1) -or (!$present -and $count -eq 0)) { return }
            Start-Sleep -Milliseconds 250
        }
        exit $failure
    }

    [Console]::Error.WriteLine('MCP_UIA_PHASE REFRESH')
    Press-Exact (Decode 'VOG6o2kgbOG6oWk=')
    [Console]::Error.WriteLine('MCP_UIA_PHASE OPEN_GRANTS')
    Press-Exact $readMcp
    Wait-McpLabel $allowTarget $true 56
    Wait-McpLabel $allowNeighbor $true 56
    [Console]::Error.WriteLine('MCP_UIA_PHASE OPEN_DRAFT')
    Press-Exact $revokeButton
    Wait-McpLabel $draft $true 57
    if ($Status -ceq 'MCP_REVOKE_CANCEL') {
        [Console]::Error.WriteLine('MCP_UIA_PHASE CANCEL')
        Press-Exact $cancelButton
        Wait-McpLabel $draft $false 58
        Wait-McpLabel $allowTarget $true 56
        Wait-McpLabel $allowNeighbor $true 56
    } else {
        Assert-Selection
        if ((Text-Count $draft @(Read-GoalText)) -ne 1) { exit 55 }
        [Console]::Error.WriteLine('MCP_UIA_PHASE CONFIRM')
        Press-Exact $confirmButton
        Wait-McpLabel $done $true 59
        [Console]::Error.WriteLine('MCP_UIA_PHASE POST_CONFIRM_READ')
        Press-Exact $readMcp
        Wait-McpLabel $revokedTarget $true 59
        Wait-McpLabel $allowNeighbor $true 56
        Wait-McpLabel $allowTarget $false 59
    }
    [Console]::WriteLine("${Status}_UIA_MATCHED")
    exit 0
}
if ($Status -ceq 'PEER_BOARD') {
    if ($Sequence -ne 41) { exit 54 }
    $firstRun = $Run
    $otherRun = $Neighbor
    $rowMarker = Decode 'QVNTSUdORUQgwrcgVU5WRVJJRklFRA=='
    $empty = Decode 'S2jDtG5nIGPDsyBQZWVyIHRyb25nIGLhu5kgbOG7jWMgbsOgeS4='
    $known = @(0..19 | ForEach-Object {
        $index = $_.ToString('00')
        "m14-peer-${index}:m14-task-${index}: $rowMarker"
    })

    function Read-ExactPeerRows([bool]$expectRows) {
        for ($attempt=0; $attempt -lt 20; $attempt++) {
            Assert-Selection
            $texts = @(Read-GoalText)
            $matches = @($known | Where-Object { (Text-Count $_ $texts) -eq 1 }).Count
            if ($expectRows -and $matches -eq 20 -and (Text-Count $empty $texts) -eq 0) { return }
            if (!$expectRows -and (Text-Count $empty $texts) -eq 1 -and
                @($known | Where-Object { (Text-Count $_ $texts) -gt 0 }).Count -eq 0) { return }
            Start-Sleep -Milliseconds 250
        }
        exit 54
    }

    Press-Exact (Decode 'VOG6o2kgbOG6oWk=')
    Read-ExactPeerRows $true
    Switch-ObservedRun $otherRun $firstRun
    Read-ExactPeerRows $false
    Switch-ObservedRun $firstRun $otherRun
    Read-ExactPeerRows $true
    [Console]::WriteLine('PEER_BOARD_UIA_MATCHED')
    exit 0
}
if ($Status -ceq 'RUN_JOURNAL') {
    if ($Sequence -ne 51) { exit 35 }
    $firstRun = $Run
    $otherRun = $Neighbor
    $journalButton = Decode 'xJDhu41jIGhv4bqhdCDEkeG7mW5nIG3hu5tp'
    $created = Decode 'IzEgwrcgQ3JlYXRlUnVuIMK3IHRo4bq/IGjhu4cgMQ=='
    $second = Decode 'IzIgwrcgUmVwbGFjZVN1cGVydmlzb3IgwrcgdGjhur8gaOG7hyAx'
    $boundary = Decode 'IzUwIMK3IFJlcGxhY2VTdXBlcnZpc29yIMK3IHRo4bq/IGjhu4cgMQ=='
    $added = Decode 'IzUxIMK3IEFkZFRhc2sgwrcgdGjhur8gaOG7hyAx'
    $gap = Decode 'VGltZWxpbmUgdGhp4bq/dSBz4buxIGtp4buHbi4gQ8OhYyBkw7JuZyBjxakgY2jhu4kgxJHhu4MgdGhhbSBraOG6o28u'
    $overviewPrefix = Decode 'VHLhuqFuZyB0aMOhaSBSdW46IE9QRU4gwrcgU+G7sSBraeG7h24gIw=='
    function Read-Journal([int]$head) {
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            Assert-Selection
            $texts = @(Read-GoalText)
            if ((Text-Count ($overviewPrefix + $head) $texts) -ge 1) { break }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 8)
        if ((Text-Count ($overviewPrefix + $head) $texts) -lt 1) { exit 35 }
        if ((Text-Count $created $texts) -ne 0 -or (Text-Count $second $texts) -ne 0 -or
            (Text-Count $boundary $texts) -ne 0 -or (Text-Count $added $texts) -ne 0) { exit 7 }
        Press-Exact $journalButton
        $budget.Restart()
        do {
            Assert-Selection
            $texts = @(Read-GoalText)
            if ((Text-Count $gap $texts) -ne 0 -or (Text-Count $added $texts) -ne 0) { exit 7 }
            $secondCount = Text-Count $second $texts
            $boundaryCount = Text-Count $boundary $texts
            if ($head -eq 1 -and ($secondCount -ne 0 -or $boundaryCount -ne 0)) { exit 7 }
            $firstComplete = (Text-Count $created $texts) -ge 1 -and
                ($head -eq 1 -or ($secondCount -ge 1 -and $boundaryCount -ge 1))
            if ($firstComplete) { break }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 8)
        if (!$firstComplete) { exit 6 }
        if ($head -eq 1) { return }
        # Read the next page once. The bounded list keeps rows 2–51.
        Press-Exact $journalButton
        $budget.Restart()
        do {
            Assert-Selection
            $texts = @(Read-GoalText)
            if ((Text-Count $gap $texts) -ne 0) { exit 7 }
            if ((Text-Count $added $texts) -ge 1) {
                if ((Text-Count $created $texts) -ne 0 -or (Text-Count $second $texts) -lt 1 -or
                    (Text-Count $boundary $texts) -lt 1) { exit 7 }
                return
            }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 8)
        exit 6
    }
    [Console]::Error.WriteLine('JOURNAL_UIA_INITIAL_SELECTED')
    Press-Exact ($firstRun + $selectedSuffix)
    [Console]::Error.WriteLine('JOURNAL_UIA_INITIAL_READ')
    Read-Journal $Sequence
    [Console]::Error.WriteLine('JOURNAL_UIA_NEIGHBOR_SWITCH')
    Switch-ObservedRun $otherRun $firstRun
    [Console]::Error.WriteLine('JOURNAL_UIA_NEIGHBOR_READ')
    Read-Journal 1
    [Console]::Error.WriteLine('JOURNAL_UIA_RETURN_SWITCH')
    Switch-ObservedRun $firstRun $otherRun
    [Console]::Error.WriteLine('JOURNAL_UIA_RETURN_READ')
    Read-Journal $Sequence
    [Console]::WriteLine('RUN_JOURNAL_UIA_MATCHED')
    exit 0
}
if ($Status -ceq 'REVIEW_HISTORY') {
    $firstRun = $Run
    $otherRun = $Neighbor
    $historyButton = Decode 'WGVtIGzhu4tjaCBz4butIGzhuqduIGzDoG0gMQ=='
    $commitPrefix = Decode 'Q29tbWl0IEdpdCDEkcOjIMSR4buRaSBjaGnhur91OiA='
    $overview = (Decode 'VHLhuqFuZyB0aMOhaSBSdW46IE9QRU4gwrcgU+G7sSBraeG7h24gIw==') + $Sequence
    function Read-History($expected, $forbidden) {
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            Assert-Selection
            if ((Text-Count $overview @(Read-GoalText)) -ge 1) { break }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 8)
        if ((Text-Count $overview @(Read-GoalText)) -lt 1) { exit 35 }
        Press-Exact $historyButton
        $budget.Restart()
        do {
            Assert-Selection
            $texts = @(Read-GoalText)
            if ((Text-Count ($commitPrefix + $forbidden) $texts) -ne 0) { exit 7 }
            if ((Text-Count ($commitPrefix + $expected) $texts) -ge 1) { return }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 8)
        exit 6
    }
    Press-Exact ($firstRun + $selectedSuffix)
    Read-History ('c' * 40) ('d' * 40)
    Switch-ObservedRun $otherRun $firstRun
    Read-History ('d' * 40) ('c' * 40)
    Switch-ObservedRun $firstRun $otherRun
    Read-History ('c' * 40) ('d' * 40)
    [Console]::WriteLine('REVIEW_HISTORY_UIA_MATCHED')
    exit 0
}
if ($Status -cin @('MOTION_TOGGLE','MOTION_REFRESH')) {
    $motionLabel = Decode 'R2nhuqNtIGNodXnhu4NuIMSR4buZbmc='
    function Read-Motion {
        Assert-Selection
        $condition = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::NameProperty,$motionLabel)
        $items = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$condition)
        if ($items.Count -gt 8) { exit 13 }
        $toggles = @()
        foreach ($item in $items) {
            $toggle = $null
            if ($item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$toggle)) {
                $toggles += @{node=$item; pattern=$toggle; state=$toggle.Current.ToggleState}
            }
        }
        if ($toggles.Count -gt 1) { exit 13 }
        if ($toggles.Count -eq 1) { return $toggles[0] }
        return $null
    }
    if ($Status -ceq 'MOTION_TOGGLE') {
        $before = Read-Motion
        if ($null -eq $before -or !$before.node.Current.IsEnabled -or
            $before.state -ne [Windows.Automation.ToggleState]::On) { exit 13 }
        $before.pattern.Toggle()
    } else {
        Press-Exact (Decode 'VOG6o2kgbOG6oWk=')
    }
    $budget = [Diagnostics.Stopwatch]::StartNew()
    do {
        $result = Read-Motion
        if ($null -ne $result -and $result.node.Current.IsEnabled -and
            $result.state -eq [Windows.Automation.ToggleState]::Off) {
            [Console]::WriteLine('MOTION_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    } while ($budget.Elapsed.TotalSeconds -lt 10)
    exit 13
}
if ($Status -ceq 'QUOTA_CACHED_AGE') {
    $quotaButton = Decode 'xJDhu41jIGzhuqFpIHF1b3RhIMSRw6MgbMawdQ=='
    $quotaAlias = Decode 'Zml4dHVyZS1zdGFsZS1xdW90YSDCtyBDb2NrcGl0IMK3IEThu68gbGnhu4d1IMSRw6MgY8Wp'
    $ageStart = Decode 'UXVhbnPDoXRsw7pjMjAyMy0xMS0xNFQyMjoxMzoyMC4wMDBawrc='
    $ageEnd = Decode 'Z2nDonl0csaw4bubY2toacSR4buNYw=='
    $pattern = '^' + [regex]::Escape($ageStart) + '([0-9]{1,12})' + [regex]::Escape($ageEnd) + '$'
    function Read-QuotaAge {
        Assert-Selection
        $texts = @(Read-GoalText)
        if ((Text-Count $quotaAlias $texts) -ne 1) { return -1 }
        $ages = @()
        foreach ($i in 0..($texts.Count-1)) {
            $joined = ''
            for ($j=$i; $j -lt $texts.Count -and $j -lt $i+8; $j++) {
                $joined += [regex]::Replace($texts[$j],'\s+','')
                if ($joined.Length -gt 120) { break }
                if ($joined -cmatch $pattern) { $ages += [long]$Matches[1]; break }
            }
        }
        $distinct = @($ages | Select-Object -Unique)
        if ($distinct.Count -ne 1) { return -1 }
        $nowAge = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - 1700000000
        if ($distinct[0] -lt $nowAge-45 -or $distinct[0] -gt $nowAge) { return -1 }
        return $distinct[0]
    }
    for ($read=0; $read -lt 2; $read++) {
        Press-Exact $quotaButton
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            $age = Read-QuotaAge
            if ($age -ge 0 -and ($read -eq 0 -or $age -gt $first)) { break }
            Start-Sleep -Milliseconds 250
        } while ($budget.Elapsed.TotalSeconds -lt 10)
        if ($age -lt 0 -or ($read -eq 1 -and $age -le $first)) { exit 14 }
        if ($read -eq 0) {
            $first = $age
            Start-Sleep -Milliseconds 1300
        }
    }
    [Console]::WriteLine('QUOTA_UIA_MATCHED')
    exit 0
}
if ($Status -ceq 'QUOTA_MODEL_POLICY') {
    $modelLabel = Decode 'TW9kZWwgY+G6p24ga2nhu4NtIHRyYQ=='
    $preview = Decode 'WGVtIHTDoGkga2hv4bqjbiDEkeG7pyDEkWnhu4F1IGtp4buHbg=='
    $stale = Decode 'Zml4dHVyZS1zdGFsZS1xdW90YTogUXVhbiBzw6F0IGPFqSBob+G6t2MgY2jGsGEgeMOhYyBtaW5oIHTDoGkga2hv4bqjbg=='
    $unsupported = Decode 'Zml4dHVyZS1zdGFsZS1xdW90YTogS2jDtG5nIGPDsyBtb2RlbCBuw6B5'
    $none = Decode 'S2jDtG5nIGPDsyB0w6BpIGtob+G6o24gxJHhu6cgxJFp4buBdSBraeG7h24gdOG6oWkgdGjhu51pIMSRaeG7g20ga2nhu4NtIHRyYS4='
    $knownPolicyBlocks = @{
        19=(Decode 'SG9zdCBjaMawYSBj4bqldSBow6xuaCBjaMOtbmggc8OhY2ggdMOgaSBraG/huqNuLg==')
        20=(Decode 'S2jDtG5nIMSR4buNYyDEkcaw4bujYyBjaMOtbmggc8OhY2ggcmnDqm5nIGPhu6dhIGhvc3Qu')
        21=(Decode 'S2jDtG5nIMSR4buNYyDEkcaw4bujYyBxdW90YSDEkcOjIGzGsHUu')
        22=(Decode 'Q2jDrW5oIHPDoWNoIMSRw6MgbMawdSBraMO0bmcgaOG7o3AgbOG7hy4=')
        23=(Decode 'Q2jGsGEgxJHhu41jIMSRxrDhu6NjIGNow61uaCBzw6FjaC4=')
        24=(Decode 'WcOqdSBj4bqndSBjaMawYSB4w6FjIG5o4bqtbi4gVOG6o2kgbOG6oWkgdHLGsOG7m2Mga2hpIHRoYW8gdMOhYyBs4bqhaS4=')
        47=(Decode 'Q2jGsGEgbmjhuq1uIMSRxrDhu6NjIGvhur90IHF14bqjIGtp4buDbSB0cmEgbW9kZWwuIEjDo3kgdGjhu60gxJHhu41jIGzhuqFpLg==')
    }
    $resultMarker = Decode 'Q2jGsGEgeMOhYyBtaW5oIMSRxINuZyBuaOG6rXAgaG/hurdjIGNodXnhu4NuIHBoacOqbiB24bubaSBwcm92aWRlci4='
    $selectedPrefix = Decode 'xq91IHRpw6puIHThuqFpIHRo4budaSDEkWnhu4NtIGtp4buDbSB0cmE6'
    # Chromium's UIA ValuePattern is useful for readback, but setting it
    # need not dispatch keyboard input to a controlled React field.
    if ($QuotaModel -cne '' -and $QuotaHelper -ceq '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_HELPER_COMPILE_STARTED") }
    try {
        if ($QuotaHelper -cne '') {
            [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_HELPER_LOAD_STARTED")
            if (![IO.Path]::IsPathRooted($QuotaHelper) -or
                [IO.Path]::GetFileName($QuotaHelper) -cne 'quota-fixture.dll' -or
                (Get-FileHash -Algorithm SHA256 -LiteralPath $QuotaHelper).Hash.ToLowerInvariant() -cne $QuotaHelperSha) { exit 39 }
            Add-Type -Path $QuotaHelper
        } else {
            Register-QuotaInputHelper
        }
    } catch { exit 39 }
    if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_HELPER_READY") }
    function Assert-QuotaFocus($inputNode) {
        Assert-Selection
        if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle -or
            !$inputNode.Current.IsEnabled -or !$inputNode.Current.HasKeyboardFocus -or
            $inputNode.Current.IsOffscreen) { exit 16 }
    }
    $previewCondition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$preview),
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,$button))
    $previewQuery = [Windows.Automation.OrCondition]::new([Windows.Automation.Condition[]]@($labels,$previewCondition))
    $previewCache = [Windows.Automation.CacheRequest]::new()
    $previewCache.TreeScope = [Windows.Automation.TreeScope]::Element
    $previewCache.TreeFilter = [Windows.Automation.Automation]::RawViewCondition
    $previewCache.Add([Windows.Automation.AutomationElement]::NameProperty)
    $previewCache.Add([Windows.Automation.AutomationElement]::ControlTypeProperty)
    $previewCache.Add([Windows.Automation.AutomationElement]::IsEnabledProperty)
    function Read-QuotaPreview {
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_RESULT_WINDOW_CHECK_STARTED") }
        Assert-Selection
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_RESULT_TREE_REQUESTED") }
        # Chromium may replace the button after Invoke. Read new labels and
        # button state in one cached request instead of querying a stale handle.
        $active = $previewCache.Activate()
        try { $nodes = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$previewQuery) }
        finally { $active.Dispose() }
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_RESULT_TREE_RETURNED") }
        if ($nodes.Count -gt 513) { exit 8 }
        $text = @()
        $enabled = @()
        foreach ($node in $nodes) {
            if ($node.Cached.ControlType -eq [Windows.Automation.ControlType]::Text) { $text += $node.Cached.Name }
            else { $enabled += $node.Cached.IsEnabled }
        }
        if ($text.Count -gt 512) { exit 8 }
        return @{Text=$text; Enabled=$(if ($enabled.Count -eq 1) { $enabled[0] })}
    }
    function Press-QuotaPreview($phase, $oldReason, $edit, $expectedModel) {
        # On the second valid model, the old model's button is already
        # enabled. Wait for the panel to clear the prior result, not just
        # the host edit control to optimistically echo the typed model.
        $target = $null
        $waitingForClear = $false
        for ($readyWait=0; $readyWait -lt 16; $readyWait++) {
            Assert-Selection
            $buttons = @(Find-Exact $preview $button)
            if ($buttons.Count -gt 1) { exit 32 }
            if ($buttons.Count -eq 1 -and $buttons[0].Current.IsEnabled) {
                if ($phase -ceq 'UNSUPPORTED') {
                    $labelsBeforePress = @(Read-GoalText)
                    $waitingForClear = (Text-Count $oldReason $labelsBeforePress) -ge 1 -or
                        (Text-Count $none $labelsBeforePress) -ge 1
                }
                if (!$waitingForClear) {
                    $target = $buttons[0]
                    break
                }
            }
            Start-Sleep -Milliseconds 250
        }
        if ($null -eq $target) {
            if ($waitingForClear) { exit 36 }
            if ($buttons.Count -eq 0) { exit 32 }
            exit 33
        }
        if ($edit.Current.Value -cne $expectedModel) { exit 42 }
        if ($target.Current.IsOffscreen) {
            $scroll = $null
            if ($target.TryGetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern,[ref]$scroll)) {
                Assert-Selection
                if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle) { exit 29 }
                $scroll.ScrollIntoView()
            }
        }
        # Use a single hit-tested click. Do not replay a key or guess a point.
        Assert-Selection
        if ($target.Current.IsOffscreen) { exit 34 }
        if (!$target.Current.IsEnabled) { exit 33 }
        if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle -or $target.Current.Name -cne $preview) { exit 29 }
        if ($edit.Current.Value -cne $expectedModel) { exit 42 }
        $point = [Windows.Point]::new(0,0)
        if (!$target.TryGetClickablePoint([ref]$point)) {
            # UIA can report a clipped control as not offscreen. Bring the
            # exact active control into the viewport by its focus action,
            # not a guessed click, global Tab, or a repeated model edit.
            Assert-Selection
            if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle -or
                $target.Current.Name -cne $preview -or !$target.Current.IsEnabled -or
                !$target.Current.IsKeyboardFocusable -or $edit.Current.Value -cne $expectedModel) { exit 62 }
            try { $target.SetFocus() } catch { exit 62 }
            for ($wait=0; $wait -lt 8 -and !$target.Current.HasKeyboardFocus; $wait++) {
                Assert-Selection
                if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle) { exit 62 }
                Start-Sleep -Milliseconds 125
            }
            Assert-Selection
            if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle -or
                !$target.Current.HasKeyboardFocus -or $target.Current.IsOffscreen -or
                !$target.Current.IsEnabled -or $target.Current.Name -cne $preview -or
                $edit.Current.Value -cne $expectedModel) { exit 62 }
            $focused = [Windows.Automation.AutomationElement]::FocusedElement
            if ($null -eq $focused -or ![Windows.Automation.Automation]::Compare($focused,$target)) { exit 62 }
            if (!$target.TryGetClickablePoint([ref]$point)) { exit 60 }
        }
        $x = [int]$point.X; $y = [int]$point.Y
        $hit = [Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($x,$y))
        $matched = $false
        for ($depth=0; $null -ne $hit -and $depth -lt 8; $depth++) {
            if ([Windows.Automation.Automation]::Compare($hit,$target)) { $matched = $true; break }
            $hit = [Windows.Automation.TreeWalker]::RawViewWalker.GetParent($hit)
        }
        if (!$matched) { exit 61 }
        Assert-Selection
        if (!$target.Current.IsEnabled -or $target.Current.IsOffscreen -or $target.Current.Name -cne $preview) { exit 29 }
        if ($edit.Current.Value -cne $expectedModel) { exit 42 }
        if (![QuotaFixtureFocus]::ClickFixtureButton($handle,[uint32]$OwnerId,$x,$y)) { exit 52 }
    }
    foreach ($check in @(@{Value='supported-fixture-model'; Expected=$stale; Other=$unsupported; Missing=30; EditMissing=40; Phase='SUPPORTED'; OtherModel='unsupported-fixture-model'},
                         @{Value='unsupported-fixture-model'; Expected=$unsupported; Other=$stale; Missing=31; EditMissing=41; Phase='UNSUPPORTED'; OtherModel='supported-fixture-model'})) {
        if ($QuotaModel -cne '' -and $QuotaModel -cne $check.Phase) { continue }
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_WINDOW_CHECK_STARTED") }
        Assert-Selection
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_WINDOW_VERIFIED") }
        $inputs = @(Find-Exact $modelLabel ([Windows.Automation.ControlType]::Edit))
        if ($inputs.Count -ne 1 -or !$inputs[0].Current.IsEnabled) { exit 15 }
        $node = $inputs[0]
        $value = $null
        if (!$node.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$value) -or
            $value.Current.IsReadOnly -or $check.Value -cnotin @('supported-fixture-model','unsupported-fixture-model')) { exit 15 }
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_INPUT_VERIFIED") }
        if ($QuotaModel -ceq 'UNSUPPORTED') {
            $prior = @(Read-GoalText)
            if ($value.Current.Value -cne 'supported-fixture-model' -or
                (Text-Count $stale $prior) -lt 1 -or (Text-Count $none $prior) -lt 1 -or
                (Text-Count $unsupported $prior) -ne 0 -or
                (Text-Count 'Model: supported-fixture-model' $prior) -lt 1) { exit 48 }
        }
        if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle) {
            Assert-Selection
            if (![QuotaFixtureFocus]::SetForegroundWindow($handle)) { exit 16 }
        }
        if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle) { exit 16 }
        $node.SetFocus()
        for ($focusWait=0; $focusWait -lt 10 -and !$node.Current.HasKeyboardFocus; $focusWait++) {
            if ([QuotaFixtureFocus]::GetForegroundWindow() -ne $handle) { exit 16 }
            Start-Sleep -Milliseconds 100
        }
        Assert-QuotaFocus $node
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_FOCUSED") }
        # Queue one exact edit, without waiting on the target's message pump.
        if (![QuotaFixtureFocus]::EnterFixtureModel($handle,[uint32]$OwnerId,$check.Value)) { exit 49 }
        [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_INPUT_QUEUED")
        # Enqueue is not readback and partial insertion is never replayed.
        $editMatches = $false
        for ($editWait=0; $editWait -lt 12; $editWait++) {
            Assert-QuotaFocus $node
            if ($value.Current.Value -ceq $check.Value) { $editMatches = $true; break }
            if ($editWait -lt 11) { Start-Sleep -Milliseconds 125 }
        }
        if (!$editMatches) { exit $check.EditMissing }
        [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_EDITED")
        Press-QuotaPreview $check.Phase $check.Other $value $check.Value
        [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_SENT")
        # Wait on one of the exact result markers before reading the owned
        # window's full text tree. The full read still verifies all labels.
        $pendingName = Decode 'xJBhbmcgxJHhu41jIHF1b3RhIMSRw6MgbMawdeKApg=='
        $pendingObserved = $false
        $readyFound = $false
        $readyNames = @('Model: ' + $check.Value) + @($knownPolicyBlocks.Values) + @($pendingName)
        $readyLabels = @($readyNames | ForEach-Object {
            [Windows.Automation.PropertyCondition]::new(
                [Windows.Automation.AutomationElement]::NameProperty, $_)
        })
        $readyQuery = [Windows.Automation.AndCondition]::new($labels,
            [Windows.Automation.OrCondition]::new([Windows.Automation.Condition[]]$readyLabels))
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_READY_WINDOW_CHECK_STARTED") }
            Assert-Selection
            if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_READY_PROBE_REQUESTED") }
            $active = $textCache.Activate()
            try { $readyNode = $root.FindFirst([Windows.Automation.TreeScope]::Descendants,$readyQuery) }
            finally { $active.Dispose() }
            if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_READY_PROBE_RETURNED") }
            if ($null -ne $readyNode) {
                if ($readyNode.Cached.Name -cne $pendingName) {
                    $readyFound = $true
                    break
                }
                $pendingObserved = $true
            }
            Start-Sleep -Milliseconds 250
        # Match the worker's 15s request bound plus panel delivery.
        } while ($budget.Elapsed.TotalSeconds -lt 16)
        if (!$readyFound -and $QuotaModel -cne '') {
            $evidence = if ($pendingObserved) { 'PENDING_SEEN' } else { 'PENDING_NOT_SEEN' }
            [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_READY_BUDGET_EXHAUSTED_$evidence")
        }

        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_FIRST_READ_STARTED") }
        $snapshot = Read-QuotaPreview
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_FIRST_READ_RETURNED") }
        if ($snapshot.Enabled -eq $false) {
            [Console]::Error.WriteLine("QUOTA_POLICY_$($check.Phase)_BUSY")
        }
        $texts = $snapshot.Text
        if ($QuotaModel -cne '') {
            $ack = (Decode 'R2lhbyBkaeG7h24gxJHDoyBuaOG6rW4gecOqdSBj4bqndSB4ZW0gdHLGsOG7m2MgY2hvIG1vZGVsOiA=') + $check.Value
            $dispatchEvidence = if ((Text-Count $ack $texts) -ge 1) { 'PANEL_ACK_SEEN' } else { 'PANEL_ACK_NOT_SEEN' }
            [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_$dispatchEvidence")
        }
        if (@($texts | Where-Object { $_.StartsWith($selectedPrefix,[StringComparison]::Ordinal) }).Count) { exit 25 }
        $reason = Text-Count $check.Expected $texts
        $wrong = Text-Count $check.Other $texts
        $noAccount = Text-Count $none $texts
        $matchingModel = Text-Count ('Model: ' + $check.Value) $texts
        $otherModel = Text-Count ('Model: ' + $check.OtherModel) $texts
        # Accept duplicate copies of the same exact text, not another reason.
        $matchesExpected = ($reason -ge 1 -and $wrong -eq 0 -and $noAccount -ge 1 -and
            $matchingModel -ge 1 -and $otherModel -eq 0)
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_FINAL_EDIT_CHECK_STARTED") }
        if ($value.Current.Value -cne $check.Value) { exit 43 }
        if ($QuotaModel -cne '') { [Console]::Error.WriteLine("QUOTA_POLICY_${QuotaModel}_FINAL_EDIT_VERIFIED") }
        if (!$matchesExpected) {
            foreach ($code in $knownPolicyBlocks.Keys) {
                if ((Text-Count $knownPolicyBlocks[$code] $texts) -ge 1) { exit $code }
            }
            if ($wrong -ge 1) { exit 26 }
            if ($noAccount -ge 1 -and $reason -eq 0) { exit 27 }
            if ($reason -ge 1 -and $noAccount -eq 0) { exit 28 }
            if ($reason -ge 1 -and $noAccount -ge 1 -and ($matchingModel -lt 1 -or $otherModel -ne 0)) { exit 50 }
            if ((Text-Count $resultMarker $texts) -ge 1) { exit 44 }
            if ($snapshot.Enabled -eq $false) { exit 45 }
            exit $check.Missing
        }
    }
    if ($QuotaModel -ceq '') { [Console]::WriteLine('QUOTA_POLICY_UIA_MATCHED') }
    else { [Console]::WriteLine("QUOTA_POLICY_${QuotaModel}_UIA_MATCHED") }
    exit 0
}
if ($Status -ceq 'LEAD_FOCUS_DEFAULT_DENIED') {
    $jump = Decode 'TeG7nyBj4butYSBz4buVIExlYWQ='
    $old = Decode 'S2nhu4NtIHRyYSBj4butYSBz4buVIExlYWQ='
    $blocked = Decode 'Q2jGsGEgY+G6pXUgaMOsbmggbmd14buTbiB4w6FjIG1pbmggY+G7rWEgc+G7lSBMZWFkIGPhu6dhIGhvc3Qu'
    if (@(Find-Exact $old $button).Count -ne 0 -or (Text-Count $blocked @(Read-GoalText)) -ne 0) { exit 12 }
    # An accessibility Invoke on the exact one-click control, in the stock
    # plugin. This is an unavailable-surface check, not native pane focus.
    Press-Exact $jump
    $readBudget = [Diagnostics.Stopwatch]::StartNew()
    do {
        Assert-Selection
        if ((Text-Count $blocked @(Read-GoalText)) -eq 1) {
            [Console]::WriteLine('LEAD_DEFAULT_DENIAL_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    } while ($readBudget.Elapsed.TotalSeconds -lt 10)
    exit 12
}
if ((Text-Count $expected @(Read-GoalText)) -ne 0) { exit 7 }
Press-Exact ($Run + $selectedSuffix)
# The new Goal read uses the currently rendered Run snapshot. A still-enabled
# button on the old render is not evidence that the selection has refreshed.
$overviewState = if ($Status -ceq 'COMPLETED') { 'COMPLETED' } else { 'OPEN' }
$expectedOverview = (Decode 'VHLhuqFuZyB0aMOhaSBSdW46IA==') + $overviewState + (Decode 'IMK3IFPhu7Ega2nhu4duICM=') + $Sequence
$overviewBudget = [Diagnostics.Stopwatch]::StartNew()
do {
    Assert-Selection
    $observedOverview = (Text-Count $expectedOverview @(Read-GoalText)) -ge 1
    if ($observedOverview) { break }
    Start-Sleep -Milliseconds 250
} while ($overviewBudget.Elapsed.TotalSeconds -lt 10)
if (!$observedOverview) { exit 35 }
Press-Exact $goalButton
$readBudget = [Diagnostics.Stopwatch]::StartNew()
$goalCount = $gateCount = $counterCount = 0
do {
    Assert-Selection
    $texts = @(Read-GoalText)
    $goalCount = Text-Count $expected $texts
    $gateCount = Text-Count $gate $texts
    $counterCount = Text-Count $counter $texts
    $formCount = Text-Count $pendingForm $texts
    $formMatches = if ($Status -ceq 'WAITING_TOOL_WRITE') { $formCount -ge 1 } else { $formCount -eq 0 }
    if ($goalCount -eq 1 -and $gateCount -eq 1 -and $counterCount -eq 1 -and $formMatches) {
        Assert-Selection
        [Console]::WriteLine('GOAL_UIA_MATCHED')
        exit 0
    }
    Start-Sleep -Milliseconds 250
} while ($readBudget.Elapsed.TotalSeconds -lt 10)
if ($goalCount -ne 1) { exit 9 }
if ($gateCount -ne 1) { exit 10 }
if ($counterCount -ne 1) { exit 11 }
if (!$formMatches) { exit 51 }
exit 6
