# Keep one collector lane running: restart it when it exits for a code reload (exit code 3) or crashes.
# A normal exit (0: queue empty / stop file) ends the loop.
#   powershell -NoProfile -ExecutionPolicy Bypass -File moex_data\tools\lane.ps1 -Lane iss -Rate 5 -Workers 4
param(
    [Parameter(Mandatory = $true)][ValidateSet("iss", "ticks", "apim", "local")][string]$Lane,
    [double]$Rate = 5,
    [double]$ApimRate = 5,
    [int]$Workers = 4,
    [string]$Root = "",
    [switch]$Forever
)
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$py = Join-Path $repo ".venv\Scripts\python.exe"
# Smart App Control / WDAC can block the venv launcher python.exe (unsigned trampoline). Then run the base interpreter
# named in pyvenv.cfg with the venv site-packages on PYTHONPATH (moexdata needs only pyarrow/duckdb/numpy/requests).
$venvOk = $false
try { $t = Start-Process -FilePath $py -ArgumentList @("-c", "pass") -NoNewWindow -PassThru -Wait; $venvOk = ($t.ExitCode -eq 0) } catch { }
if (-not $venvOk) {
    $home_ = (Get-Content (Join-Path $repo ".venv\pyvenv.cfg") | Where-Object { $_ -match '^home\s*=' }) -replace '^home\s*=\s*', ''
    $py = Join-Path $home_.Trim() "python.exe"
    $env:PYTHONPATH = "$(Join-Path $repo 'moex_data');$(Join-Path $repo '.venv\Lib\site-packages')"
}
$logDir = if ($Root) { Join-Path $Root "logs" } else { "D:\moex_data\logs" }
$argsList = @("-u", "-m", "moexdata")
if ($Root) { $argsList += @("--root", $Root) }
$argsList += @("run", "--lane", $Lane, "--rate", "$Rate", "--apim-rate", "$ApimRate", "--workers", "$Workers")
if ($Forever) { $argsList += "--forever" }
$crashes = 0
while ($true) {
    try {
        $p = Start-Process -FilePath $py -ArgumentList $argsList -WorkingDirectory $repo -NoNewWindow -PassThru -Wait `
            -RedirectStandardOutput (Join-Path $logDir "console-$Lane.log") -RedirectStandardError (Join-Path $logDir "console-$Lane.err.log")
        $code = $p.ExitCode
    } catch {
        Add-Content (Join-Path $logDir "lane-loop.log") "$(Get-Date -Format s) lane $Lane failed to start: $($_.Exception.Message)"
        $code = 1
    }
    Add-Content (Join-Path $logDir "lane-loop.log") "$(Get-Date -Format s) lane $Lane exited with code $code"
    if ($code -ne 0 -and $code -ne 3) {                                        # keep the crash output (the next start overwrites it)
        $errFile = Join-Path $logDir "console-$Lane.err.log"
        if (Test-Path $errFile) { Add-Content (Join-Path $logDir "lane-crashes.log") ("--- $(Get-Date -Format s) $Lane exit $code`n" + ((Get-Content $errFile -Tail 60) -join "`n")) }
    }
    if ($code -eq 3) { $crashes = 0; Start-Sleep -Seconds 2; continue }       # code reload
    if ($code -eq 0) { break }                                                 # done or stopped on purpose
    $crashes += 1
    if ($crashes -gt 20) { break }
    Start-Sleep -Seconds ([Math]::Min(300, 15 * $crashes))                     # crash: back off and restart
}
