#requires -Version 7.2
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$Node = 'node',
    [string]$Git = 'git',
    [string]$ScratchRoot,
    [switch]$KeepStage,
    [string]$Orca,
    [ValidatePattern('^[a-fA-F0-9]{64}$')]
    [string]$OrcaSha256,
    [ValidateRange(1,60)]
    [int]$OrcaTimeoutSeconds = 35,
    [ValidateRange(1,900)]
    [int]$NodeTimeoutSeconds = 180
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Get-Executable([string]$Name) {
    if ([IO.Path]::IsPathRooted($Name)) {
        $candidate = Get-Item -LiteralPath $Name -ErrorAction Stop
        $path = $candidate.FullName
    } else {
        if ($Name -notmatch '^[a-zA-Z0-9_-]+(\.exe)?$') { throw 'Invalid executable name.' }
        $path = (Get-Command -Name $Name -CommandType Application -ErrorAction Stop | Select-Object -First 1).Path
    }
    if (-not [IO.File]::Exists($path) -or [IO.Path]::GetExtension($path) -ine '.exe') {
        throw 'Use an installed Windows executable, not a shell script or command shim.'
    }
    if ($path -match '[\\/]WindowsApps[\\/]') {
        throw 'Use the full path to an installed executable, not a Microsoft Store alias.'
    }
    return $path
}

function Invoke-Tool([string]$Executable, [string[]]$Arguments) {
    $lines = @(& $Executable @Arguments 2>&1)
    $code = $LASTEXITCODE
    return @{
        Code = $code
        Text = (($lines | ForEach-Object { [string]$_ }) -join "`n")
    }
}

function Assert-PlainDirectory([string]$Path) {
    $directory = Get-Item -LiteralPath $Path -Force
    if (-not $directory.PSIsContainer -or
        $directory.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) {
        throw 'An existing plain directory without a reparse point is required.'
    }
}

function Get-PlainTree([string]$Root) {
    Assert-PlainDirectory $Root
    $pending = [Collections.Generic.Queue[string]]::new()
    $pending.Enqueue($Root)
    while ($pending.Count -gt 0) {
        foreach ($entry in (Get-ChildItem -LiteralPath ($pending.Dequeue()) -Force)) {
            if ($entry.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) {
                throw 'Reparse point found in candidate tree.'
            }
            if ($entry.PSIsContainer) {
                $pending.Enqueue($entry.FullName)
            } else {
                $entry
            }
        }
    }
}

function Assert-RelativeName([string]$Name) {
    if ($Name -cnotmatch '^[a-zA-Z0-9_][a-zA-Z0-9._-]*(/[a-zA-Z0-9_][a-zA-Z0-9._-]*)*$') {
        throw 'Invalid package path.'
    }
    foreach ($part in $Name.Split('/')) {
        if ($part.EndsWith('.') -or $part -match '^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\.|$)') {
            throw 'Package path is ambiguous on Windows.'
        }
    }
}

function Confirm-Manifest([string]$Root) {
    $actual = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($item in (Get-PlainTree $Root)) {
        $relative = [IO.Path]::GetRelativePath($Root, $item.FullName).Replace('\', '/')
        Assert-RelativeName $relative
        if (-not $actual.Add($relative)) { throw 'Duplicate Windows package file.' }
    }
    if (-not $actual.Remove('package-sha256.json')) { throw 'Missing package inventory.' }
    $inventoryPath = Join-Path $Root 'package-sha256.json'
    $entries = Get-Content -LiteralPath $inventoryPath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    if ($entries -isnot [Collections.IDictionary] -or $entries.Count -ne $actual.Count) {
        throw 'Unexpected number of package files.'
    }
    foreach ($key in $entries.Keys) {
        Assert-RelativeName $key
        if (-not $actual.Remove($key) -or $entries[$key] -cnotmatch '^[a-f0-9]{64}$') {
            throw 'Unexpected file or invalid hash in package inventory.'
        }
        $file = Join-Path $Root $key
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $entries[$key]) {
            throw 'Package file digest mismatch.'
        }
    }
    if ($actual.Count -ne 0 -or -not $entries.Contains('orca-plugin.json')) {
        throw 'Missing Orca manifest or unexpected package content.'
    }

    $manifestPath = Join-Path $Root 'orca-plugin.json'
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    if ($manifest.manifestVersion -ne 2 -or $manifest.id -cne 'slp-control' -or
        $manifest.execution -cne 'trusted-worker' -or $manifest.pluginApi -ne 1 -or
        $manifest.engines.orca -cnotmatch '^>=\d+\.\d+\.\d+$' -or
        $manifest.version -cnotmatch '^\d+\.\d+\.\d+$') {
        throw 'Invalid Orca plugin identity, API, or version.'
    }
    $panels = @($manifest.contributes.panels)
    if ($panels.Count -ne 1 -or $panels[0].id -cne 'slp-control' -or $panels[0].ui -cne 'components') {
        throw 'Unexpected Orca panel registration.'
    }
    foreach ($relative in @($manifest.main, $panels[0].entry, 'runtime/dreaming_slp/bridge.py')) {
        Assert-RelativeName $relative
        if (-not ($entries.Keys -ccontains $relative)) {
            throw 'Required Orca entry point not covered by package inventory.'
        }
    }
    $settings = @($manifest.contributes.settings)
    $expectedSettings = [ordered]@{
        runtimePython = @{title='Local Python executable'; maxLength=4096}
        runboxRepository = @{title='Local Runbox repository'; maxLength=4096}
        codexProbeExecutable = @{title='Codex executable for local diagnostics'; maxLength=4096}
        codexProbeVersion = @{title='Exact Codex version for local diagnostics'; maxLength=96}
        codexProbeSha256 = @{title='Required Codex executable SHA-256 for local diagnostics'; maxLength=64}
        botMemoryManage = @{title='Exact Bot ID allowed to manage memory (optional)'; maxLength=36}
        botMemoryCorrectionSource = @{title='Authorized source ID for memory corrections (optional)'; maxLength=80}
    }
    if ($settings.Count -ne $expectedSettings.Count) { throw 'Unexpected runtime setting count.' }
    for ($i = 0; $i -lt $settings.Count; $i++) {
        $expectedKey = @($expectedSettings.Keys)[$i]
        $setting = $settings[$i]
        if (@($setting.Keys).Count -ne 5 -or $setting.key -cne $expectedKey -or
            $setting.type -cne 'string' -or $setting.title -cne $expectedSettings[$expectedKey].title -or
            $setting.default -cne '' -or $setting.maxLength -ne $expectedSettings[$expectedKey].maxLength) {
            throw 'Unexpected runtime setting declaration.'
        }
    }
    $capabilities = @($manifest.capabilities | ForEach-Object { $_.kind } | Sort-Object)
    if (($capabilities -join ',') -cne 'settings:own,storage:own,workspace:read') {
        throw 'Orca manifest privileges changed; require independent review.'
    }
    return @{
        packageInventorySha256 = (Get-FileHash -LiteralPath $inventoryPath -Algorithm SHA256).Hash.ToLowerInvariant()
        orcaManifestSha256 = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
        orcaPluginVersion = $manifest.version
        verifiedFileCount = $entries.Count
    }
}

$receipt = [ordered]@{
    schemaVersion = 2
    platform = $(if ([OperatingSystem]::IsWindows()) { 'Windows' } else { 'UnsupportedHost' })
    classification = 'STAGING_ONLY'
    candidate = $null
    evidence = [ordered]@{
        cleanSource = 'NOT_RUN'
        sourceArchive = 'NOT_RUN'
        extractedSource = 'NOT_RUN'
        packageStage = 'NOT_RUN'
        previewExport = 'NOT_RUN'
        manifestAndFiles = 'NOT_RUN'
        orcaOfflineValidate = 'NOT_RUN'
        packagedBridge = 'NOT_RUN'
        pythonSuite = 'NOT_RUN'
        nodeSuite = 'NOT_RUN'
    }
    nativeGui = 'NOT_RUN'
    provider = 'NOT_RUN'
    cleanOrcaInstall = 'NOT_RUN'
    scratchRootMode = 'NOT_RUN'
    scratchRootLeafHasSpace = $null
    scratchRootLeafHasNonAscii = $null
    stageCleanup = 'NOT_APPLICABLE'
    outcome = 'FAIL'
}
$temporary = $null
$originalEnv = @{}
$failed = $false
$phase = 'preflight'
try {
    if (-not [OperatingSystem]::IsWindows()) { throw 'The Windows validator requires a real Windows host.' }
    $repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $pythonExe = Get-Executable $Python
    $nodeExe = Get-Executable $Node
    $gitExe = Get-Executable $Git
    if ($OrcaSha256 -and -not $Orca) { throw 'OrcaSha256 requires an explicit Orca executable.' }
    $orcaExe = $null
    if ($PSBoundParameters.ContainsKey('Orca')) {
        $phase = 'orcaOfflineValidate'
        if ([string]::IsNullOrWhiteSpace($Orca) -or
            -not [IO.Path]::IsPathFullyQualified($Orca) -or $Orca -notmatch '^[a-zA-Z]:[\\/]') {
            throw 'Orca must be an explicit absolute path to a trusted local CLI executable.'
        }
        if (-not $OrcaSha256) {
            $receipt.orcaOfflineReason = 'ORCA_CLI_SHA256_REQUIRED'
            throw 'Orca requires an independently verified executable digest.'
        }
        $orcaExe = Get-Executable $Orca
        $phase = 'preflight'
    }
    $pyVersion = Invoke-Tool $pythonExe @('-I', '-B', '-c', 'import sys; print(".".join(map(str, sys.version_info[:3])))')
    $nodeVersion = Invoke-Tool $nodeExe @('--version')
    if ($pyVersion.Code -ne 0 -or $pyVersion.Text -notmatch '^\d+\.\d+\.\d+$' -or
        [version]$pyVersion.Text -lt [version]'3.12' -or $nodeVersion.Code -ne 0 -or
        $nodeVersion.Text -notmatch '^v(?<major>\d+)\.\d+\.\d+$' -or [int]$Matches.major -lt 22) {
        throw 'Python 3.12 or newer and Node 22 or newer are required.'
    }

    $phase = 'cleanSource'
    $commit = Invoke-Tool $gitExe @('--no-replace-objects', '-C', $repo, 'rev-parse', '--verify', 'HEAD^{commit}')
    $dirty = Invoke-Tool $gitExe @('--no-replace-objects', '-c', 'core.fsmonitor=false', '-C', $repo, 'status',
                                      '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none')
    if ($commit.Code -ne 0 -or $commit.Text -cnotmatch '^[a-f0-9]{40}([a-f0-9]{24})?$' -or
        $dirty.Code -ne 0 -or $dirty.Text) {
        throw 'Use a clean Git checkout; do not attribute tests on dirty code to HEAD.'
    }
    $receipt.candidate = $commit.Text
    $receipt.evidence.cleanSource = 'PASS'

    $phase = 'scratchRoot'
    if ($PSBoundParameters.ContainsKey('ScratchRoot')) {
        if ([string]::IsNullOrWhiteSpace($ScratchRoot) -or
            -not [IO.Path]::IsPathFullyQualified($ScratchRoot) -or
            $ScratchRoot -notmatch '^[a-zA-Z]:[\\/]') {
            throw 'ScratchRoot must be an existing absolute local directory.'
        }
        $tempRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($ScratchRoot))
    } else {
        $tempRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath([IO.Path]::GetTempPath()))
    }
    $comparison = [StringComparison]::OrdinalIgnoreCase
    $repoRoot = [IO.Path]::TrimEndingDirectorySeparator($repo)
    $repoPrefix = $repoRoot.TrimEnd([char]92, [char]47) + [IO.Path]::DirectorySeparatorChar
    if ($tempRoot.Equals($repoRoot, $comparison) -or $tempRoot.StartsWith($repoPrefix, $comparison)) {
        throw 'The scratch root must be outside the candidate checkout.'
    }
    for ($ancestor = [IO.DirectoryInfo]::new($tempRoot); $null -ne $ancestor; $ancestor = $ancestor.Parent) {
        Assert-PlainDirectory $ancestor.FullName
    }
    $receipt.scratchRootMode = $(if ($PSBoundParameters.ContainsKey('ScratchRoot')) { 'EXPLICIT' } else { 'DEFAULT' })
    # Only coarse characteristics of the normalized final component are reported.
    $scratchRootLeaf = [IO.DirectoryInfo]::new($tempRoot).Name
    $receipt.scratchRootLeafHasSpace = $scratchRootLeaf.Contains(' ')
    $receipt.scratchRootLeafHasNonAscii = $scratchRootLeaf -cmatch '[^\x00-\x7F]'
    $leaf = Join-Path $tempRoot ('dslp-' + [Guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $leaf) { throw 'Scratch location already exists.' }
    New-Item -ItemType Directory -Path $leaf | Out-Null
    $temporary = $leaf
    $plugin = Join-Path $temporary 'plugin'
    $fixtureData = Join-Path $temporary 'fixture-data'
    $scratchTemp = Join-Path $temporary 'temp'
    foreach ($part in @($fixtureData, $scratchTemp, (Join-Path $temporary 'provider-home'))) {
        New-Item -ItemType Directory -Path $part | Out-Null
    }
    $environment = @{
        TMP = $scratchTemp
        TEMP = $scratchTemp
        CODEX_HOME = (Join-Path $temporary 'provider-home')
        TEST_PYTHON = $pythonExe
        PYTHONUTF8 = '1'
        PYTHONDONTWRITEBYTECODE = '1'
        PYTHONPATH = $null
        PYTHONHOME = $null
        NODE_OPTIONS = $null
    }
    foreach ($key in $environment.Keys) {
        $originalEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $environment[$key], 'Process')
    }
    # Materialize exact tracked HEAD bytes, not potentially changing worktree
    # files. A private checkout may change after preflight without affecting
    # the staged candidate; no Git metadata, user profile, or ignored files
    # are passed to the fixture suites.
    $phase = 'sourceArchive'
    $archive = Join-Path $temporary 'candidate-source.zip'
    $candidateSource = Join-Path $temporary 'source'
    # git archive can otherwise rewrite text with the host's core.autocrlf/core.eol.
    # These are command-local overrides; Git attributes still face blob verification.
    $archiveResult = Invoke-Tool $gitExe @('-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
                                         '--no-replace-objects', '-C', $repo, 'archive',
                                         '--format=zip', '--output', $archive, $receipt.candidate)
    if ($archiveResult.Code -ne 0) { throw 'Could not export the pinned commit.' }
    $archiveCheck = Invoke-Tool $pythonExe @('-I', '-B', (Join-Path $PSScriptRoot 'check_source_archive.py'),
                                          '--source', $archive, '--candidate', $receipt.candidate,
                                          '--git', $gitExe, '--checkout', $repo)
    if ($archiveCheck.Code -ne 0) { throw 'Candidate archive rejected before extraction.' }
    $archiveReceipt = $archiveCheck.Text | ConvertFrom-Json
    if ($archiveReceipt.status -cne 'PASS' -or $archiveReceipt.candidate -cne $receipt.candidate -or
        $archiveReceipt.gitBlobs -cne 'MATCHED' -or $archiveReceipt.files -lt 2) {
        throw 'Candidate archive validator did not confirm the selected commit.'
    }
    Expand-Archive -LiteralPath $archive -DestinationPath $candidateSource
    $receipt.sourceArchiveFiles = $archiveReceipt.files
    $receipt.sourceArchiveGitBlobs = $archiveReceipt.gitBlobs
    $receipt.evidence.sourceArchive = 'PASS'

    $phase = 'extractedSource'
    $extractedCheck = Invoke-Tool $pythonExe @('-I', '-B', (Join-Path $PSScriptRoot 'check_source_archive.py'),
                                            '--extracted', $candidateSource, '--candidate', $receipt.candidate,
                                            '--git', $gitExe, '--checkout', $repo)
    if ($extractedCheck.Code -ne 0) { throw 'Extracted source rejected before execution.' }
    $extractedReceipt = $extractedCheck.Text | ConvertFrom-Json
    if ($extractedReceipt.status -cne 'PASS' -or $extractedReceipt.candidate -cne $receipt.candidate -or
        $extractedReceipt.extractedGitBlobs -cne 'MATCHED' -or $extractedReceipt.files -ne $archiveReceipt.files) {
        throw 'Extracted source does not match the checked archive and commit.'
    }
    $receipt.extractedGitBlobs = $extractedReceipt.extractedGitBlobs
    $receipt.evidence.extractedSource = 'PASS'

    $phase = 'packageStage'
    $stage = Invoke-Tool $pythonExe @('-I', '-X', 'utf8', '-B', (Join-Path $candidateSource 'scripts/stage_orca.py'),
                                     '--dest', $plugin, '--data', $fixtureData, '--python', $pythonExe)
    if ($stage.Code -ne 0 -or ($stage.Text | ConvertFrom-Json).mode -cne 'staged_not_installed') {
        throw 'Python staging did not produce a valid staging receipt.'
    }
    $receipt.evidence.packageStage = 'PASS'

    $phase = 'manifestAndFiles'
    $receipt.package = Confirm-Manifest $plugin
    $receipt.evidence.manifestAndFiles = 'PASS'

    $phase = 'previewExport'
    Push-Location -LiteralPath $candidateSource
    try {
        $previewZip = Join-Path $temporary 'verified-preview.zip'
        $preview = Invoke-Tool $pythonExe @('-B','-E','-s','-X','utf8','-m','scripts.export_orca_preview',
                                          '--stage',$plugin,'--output',$previewZip)
        $bundle = $preview.Text | ConvertFrom-Json
        if ($preview.Code -ne 0 -or $bundle.classification -cne 'STAGED_PREVIEW_ONLY' -or
            $bundle.installedAcceptance -cne 'NOT_RUN' -or
            $bundle.files -ne ($receipt.package.verifiedFileCount + 1) -or
            $bundle.zipSha256 -cnotmatch '^[a-f0-9]{64}$' -or
            (Get-FileHash -LiteralPath $previewZip -Algorithm SHA256).Hash.ToLowerInvariant() -cne $bundle.zipSha256) {
            throw 'The staged preview archive was not verified.'
        }
        $receipt.package.previewZipSha256 = $bundle.zipSha256
        $receipt.evidence.previewExport = 'PASS'
    } finally { Pop-Location }

    if ($null -ne $orcaExe) {
        $phase = 'orcaOfflineValidate'
        Push-Location -LiteralPath $candidateSource
        try {
            $verifyArgs = @('-B', '-E', '-s', '-X', 'utf8', '-m', 'scripts.verify_worker_install',
                            '--stage', $plugin, '--orca', $orcaExe, '--expected-orca-sha', $OrcaSha256,
                            '--timeout', $OrcaTimeoutSeconds.ToString())
            $offline = Invoke-Tool $pythonExe $verifyArgs
            $validation = $offline.Text | ConvertFrom-Json
            if ($offline.Code -ne 0) {
                $r = $validation.reason
                if (($offline.Code -eq 2 -and $r -ceq 'ORCA_CLI_SHA256_MISMATCH' -and
                     $validation.orca_validate.status -ceq 'NOT_RUN') -or
                    ($offline.Code -eq 2 -and $r -ceq 'ORCA_VALIDATE_REJECTED' -and
                     $validation.orca_validate.status -ceq 'REJECTED') -or
                    ($offline.Code -eq 3 -and $r -cin @('ORCA_TIMEOUT','ORCA_OR_TEMP_UNAVAILABLE') -and
                     $validation.orca_validate.status -ceq 'NOT_RUN')) {
                    $receipt.orcaOfflineReason = $r
                }
                throw 'Orca offline validation did not pass.'
            }
            if ($validation.status -cne 'PASSED' -or $validation.host -cne 'windows' -or
                $validation.mode -cne 'STAGING_ONLY' -or $validation.hashes -cne 'SELF_CONSISTENT_UNPINNED' -or
                $validation.orca_validate.status -cne 'PASSED' -or
                $validation.orca_validate.evidence -cne 'OFFLINE_CLI' -or
                $validation.orca_check.status -cne 'NOT_RUN' -or $validation.native_gui -cne 'NOT_RUN' -or
                $validation.native_provider -cne 'NOT_RUN' -or $validation.stage_sha256 -cnotmatch '^[a-f0-9]{64}$') {
                throw 'Orca offline validation emitted an unexpected receipt.'
            }
            if ($validation.orca_cli_identity -cne 'MATCHED_EXPECTED_SHA256' -or
                $validation.orca_cli_sha256 -cne $OrcaSha256.ToLowerInvariant()) {
                throw 'Orca offline validation did not verify the requested executable digest.'
            }
            $receipt.package.orcaCliSha256 = $validation.orca_cli_sha256
            $receipt.package.canonicalStageSha256 = $validation.stage_sha256
            $receipt.evidence.orcaOfflineValidate = 'PASS'
        } finally { Pop-Location }
    }

    $phase = 'packagedBridge'
    Push-Location -LiteralPath (Join-Path $plugin 'runtime')
    try {
        $snapshot = '{"schemaVersion":1,"stream":"run/probe","operation":"Snapshot","body":{}}'
        $probe = @($snapshot | & $pythonExe -B -E -s -X utf8 -m dreaming_slp.bridge --data $fixtureData --subject host --grant read@run/probe 2>&1)
        $probeExit = $LASTEXITCODE
        $result = ($probe -join "`n") | ConvertFrom-Json
        if ($probeExit -ne 0 -or $result.ok -ne $false -or $result.error -cne 'NOT_FOUND' -or
            -not (Test-Path -LiteralPath (Join-Path $fixtureData 'dreaming-slp.sqlite') -PathType Leaf)) {
            throw 'The packaged bridge did not report the expected clean fixture result.'
        }
    } finally { Pop-Location }
    $receipt.evidence.packagedBridge = 'PASS'

    Push-Location -LiteralPath $candidateSource
    try {
        $phase = 'pythonSuite'
        $suiteReceipt = Join-Path $temporary 'python-suite.json'
        $unit = Invoke-Tool $pythonExe @('-B', '-E', '-s', '-X', 'utf8', '-m', 'scripts.run_python_suite',
                                        '--output', $suiteReceipt)
        $receipt.pythonExitCode = $unit.Code
        $receipt.pythonSuiteResult = 'NO_RECEIPT'
        if (-not (Test-Path -LiteralPath $suiteReceipt -PathType Leaf)) { throw 'No Python suite receipt.' }
        $entry = Get-Item -LiteralPath $suiteReceipt
        if ($entry.Length -gt 4096 -or $entry.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) {
            throw 'Invalid Python suite receipt.'
        }
        $receipt.pythonSuiteResult = 'INVALID_RECEIPT'
        $pythonResult = Get-Content -LiteralPath $suiteReceipt -Raw | ConvertFrom-Json
        if ($pythonResult.status -cnotin @('PASS','FAIL','RUNNING','ABORTED')) {
            throw 'Unrecognized Python suite result.'
        }
        $receipt.pythonSuiteResult = $pythonResult.status
        if ($pythonResult.status -cin @('RUNNING','ABORTED')) {
            if ($pythonResult.lastStarted -cmatch '^test_[a-zA-Z0-9_]+\.[a-zA-Z0-9_]+\.test_[a-zA-Z0-9_]+$' -and
                $pythonResult.lastStarted.Length -le 160) {
                $receipt.pythonLastStarted = $pythonResult.lastStarted
            }
            if ($pythonResult.status -ceq 'ABORTED' -and
                $pythonResult.reason -cin @('OS_ERROR','VALUE_ERROR','TYPE_ERROR','RUNTIME_ERROR','IMPORT_ERROR',
                                            'SYSTEM_ERROR','INTERRUPTED','OTHER')) {
                $receipt.pythonAbortReason = $pythonResult.reason
            }
            throw 'Python suite aborted before a final receipt.'
        }
        $receipt.pythonTests = $pythonResult.tests
        $receipt.pythonTestsSkipped = $pythonResult.skipped
        if ($unit.Code -ne 0 -or $pythonResult.status -cne 'PASS' -or
            $receipt.pythonTests -le $receipt.pythonTestsSkipped) {
            $receipt.pythonFailureCount = $pythonResult.failureCount
            $receipt.pythonErrorCount = $pythonResult.errorCount
            $receipt.pythonFailedTests = @($pythonResult.failedTests)
            throw 'Python suite failed or did not run any unskipped tests.'
        }
        # This is failure-only metadata; successful parity receipts have a fixed schema.
        $receipt.Remove('pythonSuiteResult')
        $receipt.evidence.pythonSuite = 'PASS'

        $phase = 'nodeSuite'
        $nodeSuite = Invoke-Tool $pythonExe @('-B', '-E', '-s', '-X', 'utf8', '-m', 'scripts.run_node_suite',
                                            '--node', $nodeExe, '--timeout', $NodeTimeoutSeconds.ToString())
        $nodeResult = $nodeSuite.Text | ConvertFrom-Json
        $receipt.nodeExitCode = $nodeResult.exitCode
        $receipt.nodeTestFiles = $nodeResult.testFiles
        $receipt.nodeTests = $nodeResult.passedTests
        if ($nodeSuite.Code -eq 1 -and $nodeResult.status -ceq 'BLOCKED' -and
            $null -eq $nodeResult.exitCode -and $nodeResult.reason -cin @('NODE_TIMEOUT','NODE_UNAVAILABLE')) {
            $receipt.nodeFailureReason = $nodeResult.reason
        }
        if ($nodeSuite.Code -ne 0 -or $nodeResult.status -cne 'PASS' -or
            $nodeResult.exitCode -ne 0 -or $nodeResult.testFiles -lt 1 -or $nodeResult.passedTests -lt 1) {
            throw 'Node worker suite failed or did not run all discovered tests.'
        }
        $receipt.evidence.nodeSuite = 'PASS'
    } finally { Pop-Location }
    $receipt.outcome = 'STAGING_TESTS_PASS'
} catch {
    if ($receipt.evidence.Contains($phase)) { $receipt.evidence[$phase] = 'FAIL' }
    $failed = $true
    $receipt.failurePhase = $phase
    # Do not serialize exception details or local paths into the shareable receipt.
    [Console]::Error.WriteLine("Dreaming-SLP Windows validator failed at: $phase.")
} finally {
    foreach ($key in $originalEnv.Keys) {
        [Environment]::SetEnvironmentVariable($key, $originalEnv[$key], 'Process')
    }
    if ($null -ne $temporary) {
        if ($KeepStage) {
            $receipt.stageCleanup = 'RETAINED'
            [Console]::Error.WriteLine("Local-only scratch path: $temporary")
        } else {
            try {
                # Refuse recursive removal if any child has become a reparse point.
                Get-PlainTree $temporary | Out-Null
                Remove-Item -LiteralPath $temporary -Recurse -Force
                $receipt.stageCleanup = 'REMOVED'
            } catch {
                $receipt.stageCleanup = 'RETAINED_UNSAFE_TO_REMOVE'
                $receipt.outcome = 'FAIL'
                $failed = $true
                [Console]::Error.WriteLine("Could not safely remove local-only scratch: $temporary")
            }
        }
    }
}
$receipt | ConvertTo-Json -Depth 8
if ($failed) { exit 1 }
exit 0
