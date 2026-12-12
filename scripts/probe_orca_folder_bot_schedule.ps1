param([long]$WindowHandle, [int]$OwnerId, [string]$Bot, [string]$Run, [string]$Stage,
      [string]$First, [string]$Second, [string]$Third)
$ErrorActionPreference = 'Stop'
$deleteStages = @('memory-delete-open','memory-delete-stale','memory-delete-fresh')
if ($WindowHandle -le 0 -or $OwnerId -le 0 -or $Bot -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or
    $Run -cnotmatch '^[A-Za-z0-9_-]{1,80}$' -or $Stage -cnotin (@('configure','scheduled','neighbor','pause','resume','resumed','memory-positive','memory-revoked') + $deleteStages)) { exit 3 }
if ($Stage -ceq 'configure') { [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE LOAD_UIA') }
if ($Stage -cin @('memory-positive','memory-revoked')) { [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE LOAD_UIA') }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($WindowHandle))
function Decode($encoded) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)) }
$fenceLine = $null
if ($Stage -cin @('pause','resume','resumed')) {
    if (!$First -or $Second -or $Third) { exit 16 }
    $fenceTime = Decode $First
    if ($fenceTime -cnotmatch '^\d{4}-\d{2}-\d{2}T09:00:00\.000Z$') { exit 16 }
    $fenceLine = $fenceTime + (Decode 'IMK3IMSQw6MgY2jhurduIHbDrCBs4buLY2ggxJHhu5VpIHRy4bqhbmcgdGjDoWk=')
}
$expectedProfile = $Bot + (Decode 'OiDEkMaw4bujYyBi4bqtdA==')
$expectedWake = $Run + (Decode 'IMK3IFRoZW8gbOG7i2NoIMK3IFJ1biDEkWFuZyBt4buf')
$expectedBudget = if ($Stage -ceq 'scheduled') {
    Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDEvMSDCtyBDw7JuIDA='
} elseif ($Stage -ceq 'resumed') { Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDIvMiDCtyBDw7JuIDA=' }
else { Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDAvMSDCtyBDw7JuIDE=' }
$expectedCount = if ($Stage -cin @('scheduled','resumed')) { 1 } else { 0 }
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
function Invoke-Button($node, $failure) {
    $invoke = $null
    if (!$node.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)) { exit $failure }
    $invoke.Invoke()
}
function Find-ReadyButton($name, $failure) {
    for ($attempt=0; $attempt -lt 20; $attempt++) {
        if ((Text-Count $expectedProfile) -ne 1) { exit 4 }
        $items = @(Find-Exact $name $button)
        if ($items.Count -gt 1) { exit $failure }
        if ($items.Count -eq 1 -and $items[0].Current.IsEnabled) { return $items[0] }
        Start-Sleep -Milliseconds 250
    }
    exit $failure
}
if ($Stage -cin $deleteStages) {
    if ($Run -cne 'none' -or $First -or $Second -or $Third) { exit 3 }
    $target = 'SLP CI delete fixture target'
    $neighbor = 'SLP CI delete fixture keep'
    $query = 'SLP CI delete fixture'
    $search = Decode 'VMOsbSB0cm9uZyBi4buZIG5o4bub'
    $open = Decode 'TeG7nyB2w6Aga2nhu4NtIGzhuqFpIHF1eeG7gW4='
    $keyword = Decode 'VOG7qyBraMOzYQ=='
    $edit = [Windows.Automation.ControlType]::Edit
    $draft = Decode 'WMOzYSBnaGkgY2jDuiBuw6B5IGto4buPaSBi4buZIG5o4bubIEJvdC4gU2F1IGtoaSB4w6FjIG5o4bqtbiwgdMOsbSBraeG6v20gc+G6vSBraMO0bmcgY8OybiB0cuG6oyBs4bqhaSBnaGkgY2jDuiBuw6B5Lg=='
    $delete = Decode 'WMOzYSBnaGkgY2jDuiBuw6B54oCm'
    $confirm = Decode 'WMOhYyBuaOG6rW4geMOzYQ=='
    $success = Decode 'xJDDoyB4w7NhIGdoaSBjaMO6IGto4buPaSBi4buZIG5o4bubIEJvdC4='
    $rejected = Decode 'WcOqdSBj4bqndSBjaMawYSB4w6FjIG5o4bqtbi4gVOG6o2kgbOG6oWkgdHLGsOG7m2Mga2hpIHRoYW8gdMOhYyBs4bqhaS4='
    $one = Decode 'S+G6v3QgcXXhuqM6IDE='
    function Wait-ExactText($text,$failure) {
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            if ($text -cne $expectedProfile -and (Text-Count $expectedProfile) -ne 1) { exit 22 }
            if ((Text-Count $text) -eq 1) { return }
            Start-Sleep -Milliseconds 200
        } while ($budget.Elapsed.TotalSeconds -lt 5)
        exit $failure
    }
    function Search-Memory($valueExpected,$resultFailure) {
        $fields = @(Find-Exact $keyword $edit)
        if ($fields.Count -ne 1 -or !$fields[0].Current.IsEnabled) { exit 21 }
        $pattern = $null
        if (!$fields[0].TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern) -or
            $pattern.Current.IsReadOnly) { exit 21 }
        if ($pattern.Current.Value -cne $valueExpected) { $pattern.SetValue($valueExpected) }
        $submit = Find-ReadyButton $search 23
        if ($pattern.Current.Value -cne $valueExpected) { exit 24 }
        Invoke-Button $submit 23
        Wait-ExactText $one $resultFailure
    }
    if ($Stage -ceq 'memory-delete-open') {
        $budget = [Diagnostics.Stopwatch]::StartNew()
        do {
            $selected = Text-Count $expectedProfile
            if ($selected -eq 1) { break }
            if ($selected -gt 1) { exit 22 }
            $botButtons = @(Find-Exact $Bot $button)
            if ($botButtons.Count -gt 1) { exit 26 }
            if ($botButtons.Count -eq 1 -and $botButtons[0].Current.IsEnabled) {
                Invoke-Button $botButtons[0] 27
                Wait-ExactText $expectedProfile 22
                break
            }
            Start-Sleep -Milliseconds 200
        } while ($budget.Elapsed.TotalSeconds -lt 5)
    }
    if ((Text-Count $expectedProfile) -ne 1) { exit 22 }
    if ($Stage -cne 'memory-delete-stale') {
        Search-Memory $target 30
        Wait-ExactText $target 31
        if ((Text-Count $neighbor) -ne 0) { exit 18 }
        Invoke-Button (Find-ReadyButton $open 19) 19
        Wait-ExactText $target 19
        Invoke-Button (Find-ReadyButton $delete 28) 28
    }
    Wait-ExactText $draft 28
    if ((Text-Count $target) -ne 1 -or (Text-Count $neighbor) -ne 0) { exit 18 }
    if ($Stage -cne 'memory-delete-open') {
        $done = if ($Stage -ceq 'memory-delete-stale') { $rejected } else { $success }
        if ((Text-Count $done) -ne 0) { exit 29 }
        Invoke-Button (Find-ReadyButton $confirm 28) 28
        Wait-ExactText $done 29
        if ((Text-Count $draft) -ne 0 -or (Text-Count $target) -ne 0) { exit 29 }
        if ($Stage -ceq 'memory-delete-fresh') {
            Search-Memory $query 32
            Wait-ExactText $neighbor 33
            if ((Text-Count $target) -ne 0) { exit 18 }
        }
    }
    [Console]::WriteLine('BOT_MEMORY_DELETE_UIA_MATCHED')
    exit 0
}
if ($Stage -cin @('memory-positive','memory-revoked')) {
    if ($Run -cne 'none' -or $First -or $Second -or $Third) { exit 3 }
    $visible = 'SLP CI chosen body'
    $count = Decode 'S+G6v3QgcXXhuqM6IDE='
    $open = Decode 'TeG7nyB2w6Aga2nhu4NtIGzhuqFpIHF1eeG7gW4='
    $search = Decode 'VMOsbSB0cm9uZyBi4buZIG5o4bub'
    $disabledSource = Decode 'Qm90IG7DoHkgY2jGsGEgxJHGsOG7o2MgY+G6pXAgbmd14buTbiBi4buZIG5o4bubIHRyw6puIG3DoXkgY2jhuqF5IE9yY2Eu'
    $forbidden = @('SLP CI excluded body','SLP CI neighbor body')
    function Assert-NoOtherMemory {
        foreach ($word in $forbidden) {
            if ((Text-Count $word) -ne 0) { exit 18 }
        }
        if (@(Find-Exact (Decode 'WMOzYSBnaGkgY2jDuiBuw6B54oCm') $button).Count -ne 0 -or
            @(Find-Exact (Decode 'xJDDrW5oIGNow61uaCBnaGkgY2jDuuKApg==') $button).Count -ne 0) { exit 18 }
    }
    $query='slp-ci-memory'
    $selectionBudget = 24
    if ($Stage -ceq 'memory-positive') {
        # The same bounded budget covers mounting and post-selection readback.
        # Poll only controls; never retry the invocation.
        [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE FIND_BOT')
        $botControlReady = $false
        while ($selectionBudget -gt 1) {
            $candidateButtons = @(Find-Exact $Bot $button)
            if ($candidateButtons.Count -gt 1) { exit 26 }
            if ($candidateButtons.Count -eq 1 -and $candidateButtons[0].Current.IsEnabled) {
                $botControlReady = $true
                break
            }
            $selectionBudget--
            Start-Sleep -Milliseconds 250
        }
        if (!$botControlReady) { exit 26 }
        $selected = Text-Count $expectedProfile
        if ($selected -gt 1) { exit 22 }
        if ($selected -eq 0) {
            try { Invoke-Button $candidateButtons[0] 27 } catch { exit 27 }
        }
    }
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE FIND_FIELD')
    $keyword = Decode 'VOG7qyBraMOzYQ=='
    $inputNode=$null
    $profileSeen=$false
    while ($selectionBudget -gt 0) {
        $selectionBudget--
        if ((Text-Count $expectedProfile) -eq 1) {
            $profileSeen=$true
            $fields=@(Find-Exact $keyword ([Windows.Automation.ControlType]::Edit))
            if ($fields.Count -gt 1) { exit 21 }
            if ($fields.Count -eq 1 -and $fields[0].Current.IsEnabled) { $inputNode=$fields[0]; break }
        }
        Start-Sleep -Milliseconds 250
    }
    if (!$profileSeen) { exit 22 }
    if ($null -eq $inputNode) { exit 21 }
    $value = $null
    if (!$inputNode.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$value) -or
        $value.Current.IsReadOnly) { exit 21 }
    if ($Stage -ceq 'memory-positive') {
        [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE SET_QUERY')
        $buttons=@(Find-Exact $search $button)
        if ($buttons.Count -ne 1 -or $buttons[0].Current.IsEnabled -or $value.Current.Value -cne '' -or
            (Text-Count $visible) -ne 0 -or (Text-Count $count) -ne 0) { exit 23 }
        # A scripted shot restores panel state. Keep this query in the native window.
        $value.SetValue($query)
    }
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE FIND_SEARCH')
    $submit=Find-ReadyButton $search 23
    if ($value.Current.Value -cne $query) { exit 24 }
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE INVOKE_SEARCH')
    Invoke-Button $submit 23
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE READ_SEARCH')
    $budget=[Diagnostics.Stopwatch]::StartNew()
    do {
        if ((Text-Count $expectedProfile) -ne 1) { exit 4 }
        Assert-NoOtherMemory
        if ($Stage -ceq 'memory-positive' -and (Text-Count $visible) -ge 1 -and (Text-Count $count) -ge 1) { break }
        if ($Stage -ceq 'memory-revoked' -and (Text-Count $disabledSource) -ge 1) {
            if ((Text-Count $visible) -ne 0 -or (Text-Count $count) -ne 0) { exit 18 }
            [Console]::WriteLine('BOT_MEMORY_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    } while ($budget.Elapsed.TotalSeconds -lt 10)
    if ($Stage -ceq 'memory-revoked') { exit 20 }
    if ((Text-Count $visible) -lt 1 -or (Text-Count $count) -lt 1) { exit 17 }
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE FIND_OPEN')
    $openNode = Find-ReadyButton $open 19
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE INVOKE_OPEN')
    Invoke-Button $openNode 19
    [Console]::Error.WriteLine('SLP_BOT_MEMORY_PHASE READ_OPEN')
    $closedLabel = Decode 'xJDDs25nIGdoaSBjaMO6'
    $budget.Restart()
    do {
        if ((Text-Count $expectedProfile) -ne 1) { exit 4 }
        Assert-NoOtherMemory
        if ((Text-Count $visible) -ge 1 -and @(Find-Exact $closedLabel $button).Count -eq 1) {
            [Console]::WriteLine('BOT_MEMORY_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    } while ($budget.Elapsed.TotalSeconds -lt 10)
    exit 19
}
if ($Stage -ceq 'pause') {
    $trigger = 'slp-ci-schedule-only'
    $pause = (Decode 'VOG6oW0gZOG7q25nIGzhu4tjaCA=') + $trigger
    $resume = (Decode 'QuG6rXQgbOG7i2NoIA==') + $trigger
    $pausedText = $trigger + (Decode 'IMK3IFVUQyDCtyBM4buLY2ggxJFhbmcgdOG6oW0gZOG7q25n')
    $summary = (Decode 'WGVtIHTDs20gdOG6r3QgUnVuIA==') + $Run + (Decode 'IMK3IFJ1biDEkWFuZyBt4buf')
    $summaryText = $Run + (Decode 'IMK3IFJ1biDEkWFuZyBt4bufIMK3IEzGsOG7o3QgxJHDoW5oIHRo4bupYyAx')
    if ((Text-Count $expectedProfile) -ne 1 -or (Text-Count $expectedWake) -ne 1 -or
        (Text-Count $pausedText) -ne 0 -or (Text-Count $summaryText) -ne 0) { exit 12 }
    if ((Text-Count $fenceLine) -ne 0) { exit 16 }
    Invoke-Button (Find-ReadyButton $pause 12) 12
    $null = Find-ReadyButton $resume 12
    if ((Text-Count $fenceLine) -lt 1) { exit 16 }
    if ((Text-Count $pausedText) -ne 1 -or (Text-Count $expectedWake) -ne 1) { exit 12 }
    Invoke-Button (Find-ReadyButton $summary 13) 13
    for ($attempt=0; $attempt -lt 20; $attempt++) {
        if ((Text-Count $expectedProfile) -ne 1) { exit 4 }
        if ((Text-Count $summaryText) -eq 1) {
            [Console]::WriteLine('BOT_UIA_MATCHED')
            exit 0
        }
        Start-Sleep -Milliseconds 250
    }
    exit 13
}
if ($Stage -ceq 'resume') {
    $trigger = 'slp-ci-schedule-only'
    $pause = (Decode 'VOG6oW0gZOG7q25nIGzhu4tjaCA=') + $trigger
    $resume = (Decode 'QuG6rXQgbOG7i2NoIA==') + $trigger
    $pausedText = $trigger + (Decode 'IMK3IFVUQyDCtyBM4buLY2ggxJFhbmcgdOG6oW0gZOG7q25n')
    $budgetField = Decode 'R2nhu5tpIGjhuqFuIFJ1biBt4bubaSAoMOKAkzEwMDAwKQ=='
    $saveBudget = Decode 'TMawdSBnaeG7m2kgaOG6oW4gUnVuOiAy'
    $budgetReady = Decode 'TmfDom4gc8OhY2ggUnVuOiDEkcOjIGTDuW5nIDEvMiDCtyBDw7JuIDE='
    $resumeState = Decode 'xJDDoyBi4bqtdCBs4buLY2guIEtow7RuZyBjaOG6oXkgYsO5IHRo4budaSBnaWFuIMSRw6MgdOG6oW0gZOG7q25nLg=='
    if ((Text-Count $expectedProfile) -ne 1 -or (Text-Count $expectedWake) -ne 1 -or
        (Text-Count $pausedText) -ne 1 -or @(Find-Exact $pause $button).Count -ne 0) { exit 15 }
    $fields = @(Find-Exact $budgetField ([Windows.Automation.ControlType]::Edit))
    if ($fields.Count -ne 1 -or !$fields[0].Current.IsEnabled) { exit 14 }
    $value = $null
    if (!$fields[0].TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$value) -or
        $value.Current.IsReadOnly -or $value.Current.Value -cne '1') { exit 14 }
    $value.SetValue('2')
    Invoke-Button (Find-ReadyButton $saveBudget 14) 14
    for ($attempt=0; $attempt -lt 20 -and (Text-Count $budgetReady) -eq 0; $attempt++) {
        if ((Text-Count $expectedProfile) -ne 1) { exit 4 }
        Start-Sleep -Milliseconds 250
    }
    $enable = Find-ReadyButton $resume 15
    if ((Text-Count $budgetReady) -ne 1 -or (Text-Count $pausedText) -ne 1 -or
        (Text-Count $expectedWake) -ne 1) { exit 14 }
    Invoke-Button $enable 15
    $null = Find-ReadyButton $pause 15
    if ((Text-Count $fenceLine) -lt 1) { exit 16 }
    if ((Text-Count $resumeState) -ne 1 -or (Text-Count $pausedText) -ne 0 -or
        (Text-Count $expectedWake) -ne 1) { exit 15 }
    [Console]::WriteLine('BOT_UIA_MATCHED')
    exit 0
}
if ($Stage -ceq 'configure') { [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE FIND_BOT') }
$node = $null
for ($attempt=0; $attempt -lt 24; $attempt++) {
    $items = @(Find-Exact $Bot $button)
    if ($items.Count -gt 1) { exit 4 }
    if ($items.Count -eq 1 -and $items[0].Current.IsEnabled) { $node=$items[0]; break }
    Start-Sleep -Milliseconds 250
}
if ($null -eq $node -or (Text-Count $expectedProfile) -ne 0) { exit 4 }
if ($Stage -ceq 'configure') { [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE INVOKE_BOT') }
Invoke-Button $node 4
if ($Stage -ceq 'configure') {
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE READ_TRIGGER')
    $trigger = 'slp-ci-schedule-only'
    $field = Decode 'TcOjIGzhu4tjaCBkdXkgbmjhuqV0'
    $previewAction = Decode 'WGVtIHRyxrDhu5tjIDMgbOG6p24gY2jhuqF5'
    $previewState = Decode 'xJDDoyB4ZW0gdHLGsOG7m2MgbOG7i2NoLCBjaMawYSBsxrB1Lg=='
    $saveAction = Decode 'TMawdSBs4buLY2ggxJHDoyB4ZW0gdHLGsOG7m2M='
    $saveState = Decode 'xJDDoyBsxrB1IGzhu4tjaCBjaG8gQm90Lg=='
    $pauseAction = (Decode 'VOG6oW0gZOG7q25nIGzhu4tjaCA=') + $trigger
    $editType = [Windows.Automation.ControlType]::Edit
    $edit = $null
    for ($attempt=0; $attempt -lt 20; $attempt++) {
        $fields = @(Find-Exact $field $editType)
        if ($fields.Count -gt 1) { exit 9 }
        if ((Text-Count $expectedProfile) -eq 1 -and $fields.Count -eq 1 -and $fields[0].Current.IsEnabled) {
            $edit = $fields[0]
            break
        }
        Start-Sleep -Milliseconds 250
    }
    if ($null -eq $edit -or @(Find-Exact $saveAction $button).Count -ne 0 -or
        @(Find-Exact $pauseAction $button).Count -ne 0) { exit 9 }
    $value = $null
    if (!$edit.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$value) -or
        $value.Current.IsReadOnly -or $value.Current.Value -cne '') { exit 9 }
    $value.SetValue($trigger)
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE FIND_PREVIEW')
    $preview = Find-ReadyButton $previewAction 10
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE INVOKE_PREVIEW')
    Invoke-Button $preview 10
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE READ_PREVIEW')
    $pairs = @((Decode $First), (Decode $Second), (Decode $Third))
    if (@($pairs | Select-Object -Unique).Count -ne 3 -or
        @($pairs | Where-Object { $_ -cnotmatch '^\d{4}-\d{2}-\d{2}T09:00:00\+00:00 \u00b7 UTC: \d{4}-\d{2}-\d{2}T09:00:00\+00:00$' }).Count -ne 0) { exit 10 }
    $save = Find-ReadyButton $saveAction 10
    if ((Text-Count $previewState) -ne 1 -or (Text-Count $pairs[0]) -ne 1 -or
        (Text-Count $pairs[1]) -ne 1 -or (Text-Count $pairs[2]) -ne 1 -or
        @(Find-Exact $pauseAction $button).Count -ne 0) { exit 10 }
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE INVOKE_SAVE')
    Invoke-Button $save 11
    [Console]::Error.WriteLine('SLP_BOT_CONFIGURE_PHASE READ_SAVE')
    $null = Find-ReadyButton $pauseAction 11
    if ((Text-Count $saveState) -ne 1 -or @(Find-Exact $saveAction $button).Count -ne 0) { exit 11 }
    $savedPolicy = Decode 'UXV5IHThuq9jIMSRw6MgbMawdSBraGkgbOG7oSBs4buLY2g6IENo4buJIGNo4bqheSBs4bqnbiBn4bqnbiBuaOG6pXQ='
    $firstUtc = $pairs[0].Substring($pairs[0].Length - 25, 19) + '.000Z'
    $savedUtc = (Decode 'TeG7kWMgdGnhur9wIHRoZW8gKFVUQyk6IA==') + $firstUtc
    if ((Text-Count $savedPolicy) -ne 1 -or (Text-Count $savedUtc) -ne 1) { exit 25 }
    [Console]::WriteLine('BOT_UIA_SAVED_POLICY_UTC_MATCHED')
    exit 0
}
for ($attempt=0; $attempt -lt 20; $attempt++) {
    if ((Text-Count $expectedProfile) -eq 1 -and (Text-Count $expectedBudget) -eq 1 -and
        (Text-Count $expectedWake) -eq $expectedCount) {
        if ($fenceLine -and (Text-Count $fenceLine) -lt 1) { exit 16 }
        [Console]::WriteLine('BOT_UIA_MATCHED')
        exit 0
    }
    Start-Sleep -Milliseconds 250
}
exit 6
