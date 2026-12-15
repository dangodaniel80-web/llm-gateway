<#
.SYNOPSIS
  Installs, starts, stops and checks the gateway's monitoring: exporter, desktop notifier, Prometheus, Alertmanager and,
  when asked, Grafana. Every part listens on 127.0.0.1 only (docs/monitoring-spec.md section 12).
.DESCRIPTION
  install  Downloads the pinned archives of monitoring\versions.json into tools\ (git-ignored), checks each SHA-256 before
           unpacking, and refuses when less than 2 GB of disk would remain. Grafana only with -Grafana.
  start    Needs -RunId <id> (reads data\mock-<id>.db) or -Real (reads data\real.db), read-only either way.
           -Timescale real (default) or demo picks the rule windows. -DailyCap is the cap the gateway runs with: from the
           shell's UPSTREAM_DAILY_CAP, else (with -Real) .env, else .env.example. -GatewayPort 0 turns the liveness probe off.
           Telegram's token and chat id are copied from .env (never printed) into two files only this user can read;
           -NoTelegram sends pop-ups only. Start the monitoring before the gateway, and stop it before a planned gateway stop.
  stop     Stops only the processes start recorded, and deletes the Telegram files.
  status   Per part: running, ready, memory; the alerts firing now; the age of the newest log row.
.EXAMPLE
  .\scripts\run_monitoring.ps1 -Action install
  .\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-001 -Timescale demo -DailyCap 100000
  .\scripts\run_monitoring.ps1 -Action status
  .\scripts\run_monitoring.ps1 -Action stop
#>
param(
    [Parameter(Mandatory)][ValidateSet('install', 'start', 'stop', 'status')][string]$Action,
    [ValidatePattern('^[A-Za-z0-9_-]{1,40}$')][string]$RunId,
    [switch]$Real,
    [ValidateSet('real', 'demo')][string]$Timescale = 'real',
    [int]$DailyCap = 0,
    [int]$GatewayPort = 4000,
    [switch]$Grafana,
    [switch]$NoTelegram
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # the progress bar makes Invoke-WebRequest many times slower in PowerShell 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = Split-Path -Parent $PSScriptRoot
$mon = Join-Path $root 'monitoring'
$runtime = Join-Path $mon 'runtime'
$logs = Join-Path $runtime 'logs'
$tools = Join-Path $root 'tools'
$python = Join-Path $root '.venv\Scripts\python.exe'
$pidsFile = Join-Path $runtime 'pids.json'
$tgFiles = @((Join-Path $runtime 'telegram_bot_token'), (Join-Path $runtime 'telegram_chat_id'))
$ready = [ordered]@{
    exporter     = 'http://127.0.0.1:9108/metrics'
    notifier     = 'http://127.0.0.1:9109/health'
    alertmanager = 'http://127.0.0.1:9093/-/ready'
    prometheus   = 'http://127.0.0.1:9090/-/ready'
    grafana      = 'http://127.0.0.1:3000/api/health'
}

function Read-EnvFile([string]$Path) {
    $vars = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $vars }
    foreach ($line in Get-Content -LiteralPath $Path) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith('#') -or -not $t.Contains('=')) { continue }
        $k, $v = $t.Split('=', 2)
        $v = ($v -replace '\s+#.*$', '').Trim().Trim('"').Trim("'")
        if ($v.StartsWith('#')) { $v = '' }
        $vars[$k.Trim()] = $v
    }
    return $vars
}

function Q([string]$s) { return '"' + $s + '"' }  # Start-Process joins arguments with spaces: quote every path

function Test-Ready([string]$Url) {
    try { Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 | Out-Null; return $true } catch { return $false }
}

function Get-Recorded {
    if (-not (Test-Path -LiteralPath $pidsFile)) { return @() }
    $parsed = Get-Content -LiteralPath $pidsFile -Raw | ConvertFrom-Json
    return @($parsed | ForEach-Object { $_ })  # PowerShell 5.1 emits a whole JSON array as one object: unwrap it
}

function Get-Alive($Entry) {
    # The process only counts as ours if its id and its executable both match what start recorded (an id can be reused).
    $p = Get-Process -Id $Entry.pid -ErrorAction SilentlyContinue
    if ($p -and $p.Path -and ($p.Path -eq $Entry.exe)) { return $p }
    return $null
}

function Get-TreeMb([int]$RootId) {
    # A venv's python.exe is a launcher that starts the real interpreter as its child: count the whole process tree.
    $all = @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, WorkingSetSize)
    $ids = @($RootId)
    for ($i = 0; $i -lt $ids.Count; $i++) { $ids += @($all | Where-Object { $_.ParentProcessId -eq $ids[$i] } | ForEach-Object { [int]$_.ProcessId }) }
    return [int](($all | Where-Object { $ids -contains $_.ProcessId } | Measure-Object -Property WorkingSetSize -Sum).Sum / 1MB)
}

function Install-Tools {
    $versions = Get-Content -LiteralPath (Join-Path $mon 'versions.json') -Raw | ConvertFrom-Json
    $names = @('prometheus', 'alertmanager')
    if ($Grafana) { $names += 'grafana' }
    $staging = Join-Path $tools '.download'
    New-Item -ItemType Directory -Force -Path $staging | Out-Null
    foreach ($name in $names) {
        $v = $versions.$name
        $target = Join-Path $tools $name
        if (Test-Path -LiteralPath $target) { Write-Host "$name $($v.version): already in tools\$name"; continue }
        $drive = Get-PSDrive -Name (Split-Path -Qualifier $root).TrimEnd(':')
        $needMb = [double]$v.size_mb * 4 + 2048  # the archive, its unpacked content (a guess: about three times), 2 GB left over
        if ($drive.Free / 1MB -lt $needMb) { throw "Not enough disk for $name`: $([int]($drive.Free / 1MB)) MB free, $([int]$needMb) MB wanted." }
        $archive = Join-Path $staging $v.file
        Write-Host "$name $($v.version): downloading $($v.size_mb) MB from $($v.url)"
        Invoke-WebRequest -Uri $v.url -OutFile $archive -UseBasicParsing
        $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
        if ($hash -ne $v.sha256.ToUpper()) {
            Remove-Item -LiteralPath $archive -Force
            throw "$name`: SHA-256 mismatch (got $hash, pinned $($v.sha256)). The download was deleted; nothing was unpacked."
        }
        Write-Host "$name`: SHA-256 matches the pinned value"
        $unpack = Join-Path $staging $name
        if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
        New-Item -ItemType Directory -Force -Path $unpack | Out-Null
        if ($v.file.EndsWith('.zip')) { Expand-Archive -LiteralPath $archive -DestinationPath $unpack }
        else { & tar -xzf $archive -C $unpack; if ($LASTEXITCODE -ne 0) { throw "$name`: tar could not unpack $archive" } }
        $top = @(Get-ChildItem -LiteralPath $unpack -Directory)
        if ($top.Count -ne 1) { throw "$name`: expected one top folder in the archive, found $($top.Count)" }
        Move-Item -LiteralPath $top[0].FullName -Destination $target
        Remove-Item -LiteralPath $unpack -Recurse -Force
        Remove-Item -LiteralPath $archive -Force
        Write-Host "$name $($v.version): installed in tools\$name"
    }
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
}

function Start-Part([string]$Name, [string]$Exe, [string[]]$Arguments, [string]$WorkDir) {
    $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -WorkingDirectory $WorkDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logs "$Name.out.log") -RedirectStandardError (Join-Path $logs "$Name.err.log")
    Start-Sleep -Milliseconds 300
    $path = (Get-Process -Id $p.Id -ErrorAction SilentlyContinue).Path
    if (-not $path) { $path = (Resolve-Path -LiteralPath $Exe).Path }
    return [pscustomobject]@{ name = $Name; pid = $p.Id; exe = $path }
}

function Stop-Recorded {
    foreach ($e in Get-Recorded) {
        if (Get-Alive $e) {
            & taskkill /F /T /PID $e.pid | Out-Null
            Write-Host "$($e.name): stopped (process $($e.pid))"
        } else {
            Write-Host "$($e.name): already gone"
        }
    }
    foreach ($f in $tgFiles) { if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force } }
    $left = @(Get-Recorded | Where-Object { Get-Alive $_ })
    if ($left.Count -gt 0) { throw "Still running, process list kept in $pidsFile`: $(($left | ForEach-Object { $_.name }) -join ', ')" }
    if (Test-Path -LiteralPath $pidsFile) { Remove-Item -LiteralPath $pidsFile -Force }
}

function Start-Monitoring {
    if ($Real -and $RunId) { throw 'Give -RunId <id> or -Real, not both.' }
    if ($Real) { $db = Join-Path $root 'data\real.db'; $mode = 'real'; $run = '' }
    elseif ($RunId) { $db = Join-Path $root "data\mock-$RunId.db"; $mode = 'mock'; $run = $RunId }
    else { throw 'Start needs -RunId <id> (mock run) or -Real.' }
    foreach ($exe in (Join-Path $tools 'prometheus\prometheus.exe'), (Join-Path $tools 'alertmanager\alertmanager.exe'), $python) {
        if (-not (Test-Path -LiteralPath $exe)) { throw "Missing $exe. Run: .\scripts\run_monitoring.ps1 -Action install" }
    }
    if ($Grafana -and -not (Test-Path -LiteralPath (Join-Path $tools 'grafana\bin\grafana.exe'))) {
        throw 'Grafana is not installed. Run: .\scripts\run_monitoring.ps1 -Action install -Grafana'
    }
    if (@(Get-Recorded | Where-Object { Get-Alive $_ }).Count -gt 0) { throw 'The monitoring already runs. Stop it first: -Action stop' }
    $names = @('exporter', 'notifier', 'alertmanager', 'prometheus')
    if ($Grafana) { $names += 'grafana' }
    foreach ($n in $names) {
        $port = ([uri]$ready[$n]).Port
        if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) { throw "Port $port ($n) is already in use." }
    }
    if ($DailyCap -le 0) {
        $DailyCap = [int](Read-EnvFile (Join-Path $root '.env.example'))['UPSTREAM_DAILY_CAP']
        if ($Real) { $own = (Read-EnvFile (Join-Path $root '.env'))['UPSTREAM_DAILY_CAP']; if ($own) { $DailyCap = [int]$own } }
        if ($env:UPSTREAM_DAILY_CAP) { $DailyCap = [int]$env:UPSTREAM_DAILY_CAP }
    }
    New-Item -ItemType Directory -Force -Path $logs | Out-Null
    $amConfig = 'alertmanager-desktop.yml'
    if (-not $NoTelegram) {
        $secrets = Read-EnvFile (Join-Path $root '.env')
        $values = @($secrets['TELEGRAM_BOT_TOKEN'], $secrets['TELEGRAM_CHAT_ID'])
        if (-not $values[0] -or -not $values[1]) {
            throw 'TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing in .env. Run scripts\telegram_setup.bat once, or start with -NoTelegram.'
        }
        for ($i = 0; $i -lt 2; $i++) {
            [IO.File]::WriteAllText($tgFiles[$i], $values[$i])
            & icacls $tgFiles[$i] /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "icacls could not limit $($tgFiles[$i]) to $($env:USERNAME)" }
        }
        $secrets = $null; $values = $null
        $amConfig = 'alertmanager.yml'
    }

    $env:PYTHONUTF8 = '1'
    $parts = @()
    $exporterArgs = @('-u', (Q (Join-Path $mon 'exporter.py')), '--db', (Q $db), '--daily-cap', "$DailyCap", '--mode', $mode, '--port', '9108')
    if ($run) { $exporterArgs += @('--run-id', $run) }
    if ($GatewayPort -gt 0) { $exporterArgs += @('--gateway-url', "http://127.0.0.1:$GatewayPort") }
    try {
        $parts += Start-Part 'exporter' $python $exporterArgs $root
        $parts += Start-Part 'notifier' $python @('-u', (Q (Join-Path $mon 'desktop_notifier.py')), '--port', '9109', '--log', (Q (Join-Path $runtime 'notifier.log'))) $root
        $parts += Start-Part 'alertmanager' (Join-Path $tools 'alertmanager\alertmanager.exe') @(
            ('--config.file=' + (Q (Join-Path $mon "alertmanager\$amConfig"))), ('--storage.path=' + (Q (Join-Path $runtime 'alertmanager'))),
            '--web.listen-address=127.0.0.1:9093', '--cluster.listen-address=') (Join-Path $mon 'alertmanager')
        $parts += Start-Part 'prometheus' (Join-Path $tools 'prometheus\prometheus.exe') @(
            ('--config.file=' + (Q (Join-Path $mon "prometheus\prometheus-$Timescale.yml"))),
            ('--storage.tsdb.path=' + (Q (Join-Path $runtime ('prometheus\' + [IO.Path]::GetFileName($db))))),
            '--storage.tsdb.retention.time=31d', '--web.listen-address=127.0.0.1:9090') (Join-Path $mon 'prometheus')
        if ($Grafana) {
            $env:GF_PATHS_DATA = Join-Path $runtime 'grafana\data'
            $env:GF_PATHS_LOGS = Join-Path $runtime 'grafana\logs'
            $env:GF_PATHS_PLUGINS = Join-Path $runtime 'grafana\plugins'
            foreach ($d in @($env:GF_PATHS_DATA, $env:GF_PATHS_LOGS, $env:GF_PATHS_PLUGINS)) {
                New-Item -ItemType Directory -Path $d -Force | Out-Null
            }
            $env:GF_PATHS_PROVISIONING = Join-Path $mon 'grafana\provisioning'
            $env:GF_DASHBOARDS_JSON = Join-Path $mon 'grafana\dashboards'
            $parts += Start-Part 'grafana' (Join-Path $tools 'grafana\bin\grafana.exe') @(
                'server', '--homepath', (Q (Join-Path $tools 'grafana')), '--config', (Q (Join-Path $mon 'grafana\grafana.ini'))) (Join-Path $tools 'grafana')
        }
    } finally {
        ConvertTo-Json -InputObject @($parts) | Set-Content -LiteralPath $pidsFile -Encoding UTF8
    }
    $deadline = (Get-Date).AddSeconds(90)
    foreach ($part in $parts) {
        while (-not (Test-Ready $ready[$part.name])) {
            if (-not (Get-Alive $part) -or (Get-Date) -gt $deadline) {
                $errTail = Get-Content -LiteralPath (Join-Path $logs "$($part.name).err.log") -Tail 15 -ErrorAction SilentlyContinue
                $outTail = Get-Content -LiteralPath (Join-Path $logs "$($part.name).out.log") -Tail 15 -ErrorAction SilentlyContinue
                $tail = if ($errTail) { $errTail } else { $outTail }
                Stop-Recorded
                throw "$($part.name) did not become ready. Last lines of its error log:`n$($tail -join "`n")"
            }
            Start-Sleep -Milliseconds 500
        }
        Write-Host ("{0,-13} ready  {1}" -f $part.name, $ready[$part.name])
    }
    $tg = if ($NoTelegram) { 'off (pop-ups only)' } else { 'on' }
    $probe = if ($GatewayPort -gt 0) { "http://127.0.0.1:$GatewayPort" } else { 'off' }
    Write-Host "monitoring: mode=$mode run=$run db=$([IO.Path]::GetFileName($db)) timescale=$Timescale daily_cap=$DailyCap telegram=$tg gateway_probe=$probe"
}

function Show-Status {
    $recorded = Get-Recorded
    if (-not $recorded) { Write-Host 'monitoring: not running (no pids.json)'; return }
    foreach ($e in $recorded) {
        $p = Get-Alive $e
        $mb = if ($p) { Get-TreeMb $e.pid } else { 0 }
        $state = if (-not $p) { 'NOT RUNNING' } elseif (Test-Ready $ready[$e.name]) { 'ready' } else { 'running, not ready' }
        Write-Host ("{0,-13} {1,-19} {2,5} MB  process {3}" -f $e.name, $state, $mb, $e.pid)
    }
    try {
        $alerts = @(Invoke-RestMethod -Uri 'http://127.0.0.1:9093/api/v2/alerts?active=true&silenced=false&inhibited=false' -TimeoutSec 3 |
            ForEach-Object { $_ } | Where-Object { $_.labels })  # PowerShell 5.1 turns an empty JSON array into one empty item
        if ($alerts.Count -eq 0) { Write-Host 'alerts: none firing' }
        foreach ($a in $alerts) { Write-Host ("alert: {0} ({1}, {2}) since {3}" -f $a.labels.alertname, $a.labels.severity, $a.labels.timescale, $a.startsAt) }
    } catch { Write-Host 'alerts: Alertmanager did not answer' }
    try {
        $metrics = (Invoke-WebRequest -Uri $ready['exporter'] -UseBasicParsing -TimeoutSec 3).Content
        $m = [regex]::Match($metrics, '(?m)^gateway_last_row_timestamp_seconds (\S+)')
        if ($m.Success -and [double]$m.Groups[1].Value -gt 0) {
            $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [double]$m.Groups[1].Value
            Write-Host ("newest log row: {0:N0} s ago" -f $age)
        } else { Write-Host 'newest log row: none yet' }
    } catch { Write-Host 'newest log row: the exporter did not answer' }
}

switch ($Action) {
    'install' { Install-Tools }
    'start' { Start-Monitoring }
    'stop' { Stop-Recorded }
    'status' { Show-Status }
}
