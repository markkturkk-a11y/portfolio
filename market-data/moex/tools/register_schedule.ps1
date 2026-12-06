<#
.SYNOPSIS
    Registers the Windows Task Scheduler entries of the MOEX data collector (moexdata). Registers only: nothing is
    started unless -StartNow is given. Re-running the script updates the entries (-Force).

.DESCRIPTION
    Tasks (folder \moexdata\ of the Task Scheduler library), all times Moscow time converted to this machine's zone:
      lane-iss, lane-ticks, lane-apim  long-running collector lanes. Action: this script with -RunLane X, which
                                       starts tools\lane.ps1 -Forever (python -m moexdata run --lane X --forever in
                                       a loop: restart 2 s after a code reload (exit 3), back-off restart after a
                                       crash) unless the lane already runs (state\lane-X.lock holds a live python
                                       PID -- e.g. a lane started by hand). Triggers: at logon (at boot with
                                       -LogonType S4U) and every 10 minutes (restart if the loop ended); a second
                                       instance is never started (MultipleInstances IgnoreNew); no time limit.
      daily        02:30  python -m moexdata.daily                   (waits for the start condition up to 3 h;
                                                                      weekly on Sunday / monthly jobs run inside)
      post         04:30  python -m moexdata.daily --job post        (bars from ticks, verify, QA re-runs)
      forward-only snapshots (docs/datasets/forward.md §5), python -m moexdata.daily --job snapshots --slot HHMM:
      snap-2357    23:57  trades of the finished session (FORTS/options with aggressor + OI, shares/bonds), index values
      snap-0030    00:30  securities/marketdata of whole markets, CBR rates, calendars; fallback for 23:57
      snap-0630    06:30  FORTS/options specs and margins before the morning session
      snap-1030    10:30  catch-up of session trades via previous_session=1, failed tasks re-queued
      snap-1910    Sat, Sun 19:10  weekend-session trades and index values + checkpoint of the running FORTS session
      snap-1930    19:30  CBR rates after 19:00
      live         06:30 start, re-checked every 15 min until 23:45 (restart if it stopped):
                          python -m moexdata.live  (it polls only while a market is open)
      live-stop    23:57  creates <Root>\state\stop-live: the live collector flushes its buffers and exits
      qscalp       05:00  python -m moexdata.qscalp daily   (re-list 14 days of erinrv.qscalp.ru, mirror, decode;
                                                              only decodes while a backfill mirror holds the network)
      catalog      05:40  python -m moexdata.catalog build  (DuckDB views + snapshot tables: calendars, tiers, rolls)
    Every job logs into <Root>\logs (lane-*.log, console-*.log, lane-loop.log, daily.log + logs\daily\*.json,
    live.log, qscalp/catalog logs).

    Jobs use pythonw.exe of the project venv (no console window); the lanes use powershell.exe -WindowStyle Hidden
    (tools\lane.ps1 starts python.exe inside that hidden console). The MOEX token is read by moexdata from
    market-data\.env; this script never reads or passes it.

    Stopping a lane for good: Disable-ScheduledTask -TaskPath \moexdata\ -TaskName lane-iss, then create
    <Root>\state\stop-iss. The stop file alone only pauses it: the next 10-minute trigger starts the lane again, which
    deletes the file (that is how the apim lane comes back by itself after a token renewal -- on HTTP 401 it creates
    state\stop-apim itself).

.PARAMETER Root
    Data root (MOEX_DATA_ROOT). Default D:\moex_data.
.PARAMETER LogonType
    Interactive (default, no admin rights needed; tasks run while the user is logged on, lanes start at logon) or
    S4U (run whether logged on or not, lanes start at boot; needs an elevated PowerShell).
.PARAMETER WhatIf
    Print what would be registered and exit.
.PARAMETER Unregister
    Remove every task of the \moexdata\ folder and exit.
.PARAMETER StartNow
    After registering, start the lanes and (06:30-23:45 MSK) the live collector.
.PARAMETER RunLane
    Internal: the action of the lane-X tasks (see above). Not for registration.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File moex_data\tools\register_schedule.ps1 -WhatIf
    powershell -ExecutionPolicy Bypass -File moex_data\tools\register_schedule.ps1 -Root D:\moex_data
    powershell -ExecutionPolicy Bypass -File moex_data\tools\register_schedule.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [string]$Root = "D:\moex_data",
    [string]$Repo = "",
    [string]$Python = "",
    [ValidateSet("Interactive", "S4U")] [string]$LogonType = "Interactive",
    [double]$IssRate = 5, [int]$IssWorkers = 4,
    [double]$TicksRate = 5, [int]$TicksWorkers = 3,
    [double]$ApimRate = 5, [int]$ApimWorkers = 4,
    [double]$DailyRate = 2,
    [string]$TaskPath = "\moexdata\",
    [ValidateSet("", "iss", "ticks", "apim")] [string]$RunLane = "",
    [switch]$NoApim,
    [switch]$NoLanes,
    [switch]$NoLive,
    [switch]$NoSnapshots,
    [switch]$NoQscalp,
    [switch]$NoCatalog,
    [switch]$StartNow,
    [switch]$Unregister,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$inv = [Globalization.CultureInfo]::InvariantCulture

# -- lane action (what the lane-X tasks run) ----------------------------------------------------------------------------
function Test-LaneRunning([string]$lockFile) {
    # true when the lane lock (runner.LaneLock: the PID of the python process) names a live python process
    if (-not (Test-Path $lockFile)) { return $false }
    $lockPid = 0
    [void][int]::TryParse("$(Get-Content $lockFile -Raw -ErrorAction SilentlyContinue)".Trim(), [ref]$lockPid)
    if ($lockPid -le 0) { return $false }
    $proc = Get-Process -Id $lockPid -ErrorAction SilentlyContinue
    return [bool]($proc -and $proc.ProcessName -like "python*")
}

if ($RunLane) {
    $logDir = Join-Path $Root "logs"
    New-Item -ItemType Directory -Force $logDir | Out-Null
    if (Test-LaneRunning (Join-Path $Root "state\lane-$RunLane.lock")) {
        # a lane started by hand (or by an earlier trigger) is running: nothing to do, no lock error in the logs
        exit 0
    }
    $rate = @{ iss = $IssRate; ticks = $TicksRate; apim = $ApimRate }[$RunLane]
    $workers = @{ iss = $IssWorkers; ticks = $TicksWorkers; apim = $ApimWorkers }[$RunLane]
    Add-Content (Join-Path $logDir "lane-loop.log") "$(Get-Date -Format s) scheduled start of lane $RunLane"
    & (Join-Path $PSScriptRoot "lane.ps1") -Lane $RunLane -Rate $rate -ApimRate $ApimRate -Workers $workers `
        -Root $Root -Forever
    exit 0
}

# -- registration -------------------------------------------------------------------------------------------------------
Import-Module ScheduledTasks

if (-not $Repo) { $Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }      # ...\market-data
if (-not $Python) { $Python = Join-Path $Repo ".venv\Scripts\pythonw.exe" }
$PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$Self = $PSCommandPath

if ($Unregister) {
    $tasks = @(Get-ScheduledTask -TaskPath $TaskPath -ErrorAction SilentlyContinue)
    foreach ($t in $tasks) {
        if ($WhatIf) { Write-Host "would unregister $($t.TaskPath)$($t.TaskName)"; continue }
        Unregister-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -Confirm:$false
        Write-Host "unregistered $($t.TaskPath)$($t.TaskName)"
    }
    if (-not $tasks) { Write-Host "no tasks in $TaskPath" }
    return
}

if (-not (Test-Path $Python)) { throw "python not found: $Python (pass -Python)" }
if (-not (Test-Path (Join-Path $PSScriptRoot "lane.ps1"))) { throw "tools\lane.ps1 not found next to this script" }
if (-not (Test-Path $Root)) { Write-Warning "data root $Root does not exist yet (moexdata creates it on first run)" }
if ($Root.TrimEnd("\") -match '\s') { throw "the data root must not contain spaces: $Root" }
if ($Self -match '\s' -or $Repo -match '\s') { throw "the repository path must not contain spaces: $Repo" }

# -- Moscow time -> local time of this machine ------------------------------------------------------------------------
$MskTz = [TimeZoneInfo]::FindSystemTimeZoneById("Russian Standard Time")
function MskToLocal([string]$hhmm) {
    $d = [DateTime]::ParseExact((Get-Date).ToString("yyyy-MM-dd") + " " + $hhmm, "yyyy-MM-dd HH:mm", $inv)
    return [TimeZoneInfo]::ConvertTime($d, $MskTz, [TimeZoneInfo]::Local)
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType $LogonType -RunLevel Limited

function Settings([TimeSpan]$limit, [int]$restarts = 0) {
    $args_ = @{
        AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; StartWhenAvailable = $true
        MultipleInstances = "IgnoreNew"; ExecutionTimeLimit = $limit
    }
    if ($restarts -gt 0) { $args_["RestartCount"] = $restarts; $args_["RestartInterval"] = New-TimeSpan -Minutes 1 }
    return New-ScheduledTaskSettingsSet @args_
}

function DailyAt([string]$hhmm) { return New-ScheduledTaskTrigger -Daily -At (MskToLocal $hhmm) }

function WeeklyAt([string]$hhmm, [DayOfWeek[]]$mskDays) {
    # the MSK -> local conversion may cross midnight (zones far from Moscow): shift the weekdays with it
    $loc = MskToLocal $hhmm
    $shift = ($loc.Date - (Get-Date).Date).Days
    $days = @($mskDays | ForEach-Object { [DayOfWeek]((([int]$_ + $shift) % 7 + 7) % 7) })
    return New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At $loc
}

function DailyRepeating([string]$hhmm, [TimeSpan]$every, [TimeSpan]$for) {
    $t = New-ScheduledTaskTrigger -Daily -At (MskToLocal $hhmm)
    $r = New-ScheduledTaskTrigger -Once -At (MskToLocal $hhmm) -RepetitionInterval $every -RepetitionDuration $for
    $t.Repetition = $r.Repetition
    $t.Repetition.StopAtDurationEnd = $false
    return $t
}

function StartupTrigger {
    if ($LogonType -eq "S4U") { return New-ScheduledTaskTrigger -AtStartup }
    return New-ScheduledTaskTrigger -AtLogOn -User $user
}

$planned = New-Object System.Collections.ArrayList

function Add-Job([string]$name, [string]$arguments, $triggers, $settings, [string]$description, [string]$exe = $Python) {
    $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $Repo
    [void]$planned.Add([pscustomobject]@{ Name = $name; Exe = $exe; Arguments = $arguments; Triggers = $triggers;
                                          Settings = $settings; Action = $action; Description = $description })
}

$r = "--root $Root"
$forever = New-TimeSpan -Hours 23 -Minutes 59
if (-not $NoLanes) {
    $laneSettings = Settings ([TimeSpan]::Zero) 3
    $laneTriggers = @((StartupTrigger), (DailyRepeating "00:00" (New-TimeSpan -Minutes 10) $forever))
    $laneArgs = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File $Self -Root $Root " +
                "-IssRate $($IssRate.ToString($inv)) -IssWorkers $IssWorkers " +
                "-TicksRate $($TicksRate.ToString($inv)) -TicksWorkers $TicksWorkers " +
                "-ApimRate $($ApimRate.ToString($inv)) -ApimWorkers $ApimWorkers -RunLane"
    $lanes = @(@("iss", "main ISS collection"), @("ticks", "tick history, verify, derived bars"))
    if (-not $NoApim) { $lanes += , @("apim", "AlgoPack / token endpoints") }
    foreach ($l in $lanes) {
        Add-Job "lane-$($l[0])" "$laneArgs $($l[0])" $laneTriggers $laneSettings `
            "moexdata lane $($l[0]) ($($l[1])): tools\lane.ps1 loop, restarted if it stops" $PowerShellExe
    }
}
$jobSettings = Settings (New-TimeSpan -Hours 6)
$d = "-m moexdata.daily $r --rate $($DailyRate.ToString($inv))"
Add-Job "daily" $d @(DailyAt "02:30") $jobSettings "moexdata daily increment (BACKFILL_PLAN 6.2; weekly/monthly inside)"
Add-Job "post" "$d --job post" @(DailyAt "04:30") $jobSettings "moexdata post job: bars from ticks, verify, QA re-runs"
if (-not $NoSnapshots) {
    $snapSettings = Settings (New-TimeSpan -Hours 1)
    foreach ($s in @(@("2357", "23:57", "trades of the finished session, index values"),
                     @("0030", "00:30", "securities/marketdata snapshots, CBR rates, calendars; fallback for 23:57"),
                     @("0630", "06:30", "FORTS/options specs and margins before the morning session"),
                     @("1030", "10:30", "catch-up of session trades (previous_session=1)"),
                     @("1930", "19:30", "CBR rates after 19:00"))) {
        Add-Job "snap-$($s[0])" "$d --job snapshots --slot $($s[0])" @(DailyAt $s[1]) $snapSettings "moexdata forward-only snapshots: $($s[2])"
    }
    Add-Job "snap-1910" "$d --job snapshots --slot 1910" @(WeeklyAt "19:10" @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday)) `
        $snapSettings "moexdata forward-only snapshots: weekend-session trades and index values, FORTS/options checkpoint"
}
if (-not $NoQscalp) {
    Add-Job "qscalp" "-m moexdata.qscalp --root $Root daily" @(DailyAt "05:00") (Settings (New-TimeSpan -Hours 8)) `
        "moexdata QScalp increment: re-list 14 days, mirror (<= 2 req/s), decode"
}
if (-not $NoCatalog) {
    # catalog.py logs to the console only (lost under pythonw): send its stdout/stderr + log lines to logs\catalog.log
    $logDir = Join-Path $Root "logs"
    $cat = "import sys; from pathlib import Path; L = Path(r'$logDir'); L.mkdir(parents=True, exist_ok=True); " +
           "sys.stdout = sys.stderr = open(L / 'catalog.log', 'a', encoding='utf-8'); " +
           "from moexdata.runner import setup_logging; setup_logging(); from moexdata.catalog import main; " +
           "sys.exit(main(['--root', r'$Root', 'build']))"
    Add-Job "catalog" "-c `"$cat`"" @(DailyAt "05:40") (Settings (New-TimeSpan -Hours 2)) `
        "moexdata DuckDB catalog rebuild (views over new datasets, calendars, tiers, futures rolls) -> logs\catalog.log"
}
if (-not $NoLive) {
    Add-Job "live" "-m moexdata.live $r" @(DailyRepeating "06:30" (New-TimeSpan -Minutes 15) (New-TimeSpan -Hours 17 -Minutes 50)) `
        (Settings (New-TimeSpan -Hours 18) 3) "moexdata live L1/L2 snapshots during trading hours (06:30-23:57 MSK)"
    $stopFile = Join-Path $Root "state\stop-live"
    Add-Job "live-stop" "-c `"open(r'$stopFile', 'w').close()`"" @(DailyAt "23:57") (Settings (New-TimeSpan -Minutes 5)) `
        "moexdata: graceful stop of the live collector (stop file)"
}

# -- register -----------------------------------------------------------------------------------------------------------
Write-Host "python : $Python"
Write-Host "repo   : $Repo"
Write-Host "root   : $Root"
Write-Host "user   : $user ($LogonType)"
foreach ($j in $planned) {
    $when = ($j.Triggers | ForEach-Object {
        if ($_.CimClass.CimClassName -eq "MSFT_TaskLogonTrigger") { "at logon" }
        elseif ($_.CimClass.CimClassName -eq "MSFT_TaskBootTrigger") { "at boot" }
        elseif ($_.CimClass.CimClassName -eq "MSFT_TaskWeeklyTrigger") {
            $mask = [int]$_.DaysOfWeek
            $names = @(0..6 | Where-Object { $mask -band (1 -shl $_) } | ForEach-Object { ([DayOfWeek]$_).ToString().Substring(0, 3) })
            "weekly $($names -join ',') $(([DateTime]$_.StartBoundary).ToString('HH:mm'))"
        }
        else {
            $s = ([DateTime]$_.StartBoundary).ToString("HH:mm")
            if ($_.Repetition.Interval) { "daily $s every $($_.Repetition.Interval) for $($_.Repetition.Duration)" }
            else { "daily $s" }
        }
    }) -join "; "
    $line = "{0}{1,-11} [{2}]  {3} {4}" -f $TaskPath, $j.Name, $when, (Split-Path -Leaf $j.Exe), $j.Arguments
    if ($WhatIf) { Write-Host "would register $line"; continue }
    Register-ScheduledTask -TaskName $j.Name -TaskPath $TaskPath -Action $j.Action -Trigger $j.Triggers `
        -Settings $j.Settings -Principal $principal -Description $j.Description -Force | Out-Null
    Write-Host "registered $line"
}
if ($WhatIf) { return }

if ($StartNow) {
    foreach ($n in @("lane-iss", "lane-ticks", "lane-apim")) {
        if ($planned | Where-Object Name -eq $n) { Start-ScheduledTask -TaskPath $TaskPath -TaskName $n; Write-Host "started $n" }
    }
    $nowMsk = [TimeZoneInfo]::ConvertTime([DateTime]::Now, [TimeZoneInfo]::Local, $MskTz)
    if (($planned | Where-Object Name -eq "live") -and $nowMsk.TimeOfDay -ge (New-TimeSpan -Hours 6 -Minutes 30) -and
        $nowMsk.TimeOfDay -lt (New-TimeSpan -Hours 23 -Minutes 45)) {
        Start-ScheduledTask -TaskPath $TaskPath -TaskName "live"; Write-Host "started live"
    }
}
Write-Host "done. Check: Get-ScheduledTask -TaskPath '$TaskPath' | Get-ScheduledTaskInfo"
