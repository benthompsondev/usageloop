# Launch checks that explain themselves. Dot-source this file.
#
# A launch check that only says "it did not stay running" can't be investigated
# once the CI machine is gone. These functions start a process, check that it
# stays open, and on failure save launch-failure-<stage>.json before throwing.
#
# The file never holds environment variables, saved settings, history rows or
# memory dumps. State files are listed by name, size and age only.

function Hide-PersonalPath([string]$Text) {
    # TEMP can use the 8.3 form of the same folder, such as RUNNER~1.
    $user = [regex]::Escape([IO.Path]::GetFileName($env:USERPROFILE))
    $Text = $Text -replace [regex]::Escape($env:USERPROFILE), '%USERPROFILE%'
    return $Text -replace "(?i)(\\Users\\)($user|[^\\]{1,6}~\d)(?=\\|$)", '$1<user>'
}

function Format-ExitCode($Code) {
    if ($null -eq $Code) { return 'unknown' }
    return '{0} (0x{1})' -f $Code, ([int]$Code).ToString('X8')
}

function Get-AppProcesses([string]$ProcessName) {
    return @(Get-CimInstance Win32_Process -Filter "Name = '$ProcessName.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
        $parent = Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue
        [ordered]@{
            pid         = $_.ProcessId
            parent_pid  = $_.ParentProcessId
            parent_name = $parent.ProcessName
            session     = $_.SessionId
            started_utc = $_.CreationDate.ToUniversalTime().ToString('o')
            command     = Hide-PersonalPath "$($_.CommandLine)"
        }
    })
}

function Test-GuardHeld([string]$Name) {
    # True means a live process owns the single-instance guard right now.
    $guard = $null
    try {
        return [Threading.Mutex]::TryOpenExisting($Name, [ref]$guard)
    } finally {
        if ($null -ne $guard) { $guard.Dispose() }
    }
}

function Get-CrashEvents([string]$ProcessName, [datetime]$Since, [int]$Attempts) {
    # Windows writes these a moment after the process has gone.
    for ($attempt = 0; $attempt -lt $Attempts; $attempt++) {
        $events = @(Get-WinEvent -FilterHashtable @{
            LogName      = 'Application'
            ProviderName = 'Application Error', 'Windows Error Reporting', 'Application Hang'
            StartTime    = $Since
        } -ErrorAction SilentlyContinue | Where-Object { $_.Message -like "*$ProcessName*" })
        if ($events -or $attempt -eq $Attempts - 1) { break }
        Start-Sleep -Milliseconds 500
    }
    return @($events | ForEach-Object {
        [ordered]@{
            time_utc = $_.TimeCreated.ToUniversalTime().ToString('o')
            source   = $_.ProviderName
            id       = $_.Id
            message  = Hide-PersonalPath $_.Message
        }
    })
}

function Start-ObservedApp {
    param([string]$FilePath, [string[]]$ArgumentList = @())
    $name = [IO.Path]::GetFileNameWithoutExtension($FilePath)
    # Kept cheap on purpose: a slow query here could hide a launch race.
    $before = @(Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object Id)
    $since = Get-Date
    $options = @{ FilePath = $FilePath; PassThru = $true }
    if ($ArgumentList) { $options.ArgumentList = $ArgumentList }
    return [pscustomobject]@{
        Process = Start-Process @options
        Name    = $name
        Path    = $FilePath
        Since   = $since
        Before  = $before
    }
}

# Runs inside Assert-AppStaysOpen and reads its variables. Returns one sentence
# saying which kind of failure the evidence points to.
function Save-LaunchEvidence {
    # Read these first: they can change while the slower evidence is collected.
    $after = Get-AppProcesses $App.Name
    $guardHeld = if ($GuardName) { Test-GuardHeld $GuardName }
    $hex = if ($exited) { ([int]$code).ToString('X8') }
    $others = @($after | Where-Object { $_.pid -ne $process.Id })
    # Windows ends a crashed process with a code that starts with 8 or C.
    $crashed = $hex -match '^[8C]'
    $crashes = Get-CrashEvents $App.Name $App.Since.AddSeconds(-1) $(if ($crashed) { 20 } else { 1 })

    $reading = if (-not $exited) {
        'An error window is open, so the app failed while starting.'
    } elseif ($crashes -or $crashed) {
        'Crash. The exit code and Windows events name the fault.'
    } elseif ($others -or $guardHeld) {
        'Another copy was running, so this one handed over to it and closed.'
    } elseif ($code -eq 0) {
        'Clean exit with no other copy running. The app closed itself.'
    } else {
        'The app reported a failure through its exit code.'
    }

    $system = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
    $state = if ($StateDir -and (Test-Path -LiteralPath $StateDir)) {
        @(Get-ChildItem -LiteralPath $StateDir -File | ForEach-Object {
            [ordered]@{
                name = $_.Name
                bytes = $_.Length
                written_seconds_after_launch = [Math]::Round(($_.LastWriteTime - $App.Since).TotalSeconds, 2)
            }
        })
    }
    $evidence = [ordered]@{
        scenario      = $Scenario
        stage         = $Stage
        reading       = $reading
        exit_code     = $code
        exit_code_hex = $hex
        ran_ms        = if ($exited) { [Math]::Round(($process.ExitTime - $process.StartTime).TotalMilliseconds) }
        error_window  = $errorWindow
        pid           = $process.Id
        launched_utc  = $App.Since.ToUniversalTime().ToString('o')
        launched_as   = Hide-PersonalPath $App.Path
        guard_held_after_exit = $guardHeld
        already_running = @($App.Before)
        running_after  = @($after)
        crash_events   = @($crashes)
        state_files    = @($state)
        machine        = [ordered]@{
            windows        = "$($system.Version)"
            image          = "$env:ImageOS $env:ImageVersion"
            processors     = [Environment]::ProcessorCount
            free_memory_mb = [Math]::Round($system.FreePhysicalMemory / 1KB)
            up_seconds     = [Math]::Round([Environment]::TickCount64 / 1000)
            session        = (Get-Process -Id $PID).SessionId
        }
    }
    New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
    $file = Join-Path $EvidenceDir "launch-failure-$Stage.json"
    $json = $evidence | ConvertTo-Json -Depth 6
    Set-Content -LiteralPath $file -Value $json -Encoding utf8
    Write-Host "Launch evidence for '$Stage':`n$json"
    return $reading
}

function Assert-AppStaysOpen {
    param(
        [Parameter(Mandatory)]$App,
        [Parameter(Mandatory)][string]$Stage,
        [Parameter(Mandatory)][string]$Message,
        [Parameter(Mandatory)][string]$EvidenceDir,
        [int]$Seconds = 3,
        [string]$Scenario = '',
        [string]$GuardName = '',
        [string]$StateDir = ''
    )
    $process = $App.Process
    Start-Sleep -Seconds $Seconds
    $process.Refresh()
    $exited = $process.HasExited
    # An app that fails while starting shows an error box, which keeps the
    # process alive. Offscreen, UsageLoop itself never has a window title.
    $errorWindow = if (-not $exited) { $process.MainWindowTitle }
    if (-not $exited -and ($env:QT_QPA_PLATFORM -ne 'offscreen' -or -not $errorWindow)) { return }

    # What went wrong must reach the log even if collecting evidence fails.
    $code = if ($exited) { $process.ExitCode }
    $reading = 'The evidence could not be collected.'
    try {
        $reading = Save-LaunchEvidence
    } catch {
        Write-Warning "Launch evidence is incomplete: $_"
    }
    if (-not $exited) { Stop-Process -Id $process.Id -Force; $process.WaitForExit() }
    throw "$Message Exit code: $(Format-ExitCode $code). $reading"
}
