<#
.SYNOPSIS
  Starts the gateway (LiteLLM proxy plus the policy plugin) in the foreground, on 127.0.0.1 only.
.DESCRIPTION
  -Mode and -RunId are the only way mode and database are chosen: this script derives GATEWAY_MODE, GATEWAY_DB,
  T1_API_BASE, T2_API_BASE and the proxy's keys, and overwrites any value found elsewhere.
  mock: needs -RunId, uses a fresh data\mock-<RunId>.db, throwaway keys (master key sk-mock-<RunId>), and takes the
        model names and other defaults from .env.example. It never reads .env.
  real: reads .env (never printed) over the defaults of .env.example, uses data\real.db (the daily quota counter;
        never delete it).
  -InvalidProviderKey (real mode only, scenario X1): the OpenRouter key sent upstream is replaced by a made-up value in this
        process only; .env is not edited. The gateway's own master key is unchanged.
  Everything else (the six plugin parameters CLIENT_RPM, UPSTREAM_RPM_CAP, UPSTREAM_DAILY_CAP, BUDGET_USD_DAILY,
  MAX_TOKENS_CEILING and BREAKER_S; the three timeouts; T1_MODEL, T2_MODEL, T3_MODEL, T3_API_BASE) may be set in the
  calling shell first; a value set there wins over the file. Tests use this to point T3 at a mock.
.EXAMPLE
  .\scripts\run_gateway.ps1 -Mode mock -RunId x7-001
  $env:UPSTREAM_DAILY_CAP = '3'; .\scripts\run_gateway.ps1 -Mode mock -RunId x7-002
#>
param(
    [Parameter(Mandatory)][ValidateSet('real', 'mock')][string]$Mode,
    [ValidatePattern('^[A-Za-z0-9_-]{1,40}$')][string]$RunId,
    [string]$T1Base,
    [string]$T2Base,
    [int]$Port = 4000,
    [switch]$InvalidProviderKey
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$litellm = Join-Path $root '.venv\Scripts\litellm.exe'
if (-not (Test-Path $litellm)) { throw "Missing $litellm. Set up the venv first (README)." }

function Read-EnvFile([string]$Path) {
    $vars = @{}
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

$vars = Read-EnvFile (Join-Path $root '.env.example')  # the non-secret defaults; real mode overlays .env on top
if ($Mode -eq 'mock') {
    if (-not $RunId) { throw 'Mock mode needs -RunId.' }
    $db = Join-Path $root "data\mock-$RunId.db"
    if (Test-Path $db) { throw "$db already exists. A mock run starts from a fresh database: use a new -RunId." }
    $vars['LITELLM_MASTER_KEY'] = "sk-mock-$RunId"
    $vars['OPENROUTER_API_KEY'] = 'sk-or-mock'
    $vars['CF_AIG_TOKEN'] = 'mock-cf-token'
    $vars['T1_API_BASE'] = if ($T1Base) { $T1Base } else { 'http://127.0.0.1:9100/t1/v1' }
    $vars['T2_API_BASE'] = if ($T2Base) { $T2Base } else { 'http://127.0.0.1:9100/t2/v1' }
    if ($InvalidProviderKey) { throw '-InvalidProviderKey is for real mode; in mock mode the mock upstream answers 401 on request.' }
} else {
    $envFile = Join-Path $root '.env'
    if (-not (Test-Path $envFile)) { throw 'Missing .env (copy .env.example and fill it in yourself).' }
    $own = Read-EnvFile $envFile
    foreach ($k in $own.Keys) { if ($own[$k]) { $vars[$k] = $own[$k] } }
    foreach ($k in 'LITELLM_MASTER_KEY', 'OPENROUTER_API_KEY', 'CF_AIG_TOKEN', 'CF_ACCOUNT_ID', 'CF_GATEWAY_ID') {
        if (-not $vars[$k]) { throw "$k is empty in .env." }
    }
    if ($T1Base -or $T2Base) { throw 'Real mode does not take -T1Base or -T2Base.' }
    if ($InvalidProviderKey) { $vars['OPENROUTER_API_KEY'] = 'sk-or-invalid' }
    $cf = "https://gateway.ai.cloudflare.com/v1/$($vars['CF_ACCOUNT_ID'])/$($vars['CF_GATEWAY_ID'])/openrouter/v1"
    $vars['T1_API_BASE'] = $cf
    $vars['T2_API_BASE'] = $cf
    $db = Join-Path $root 'data\real.db'
}
$config = Join-Path $root 'gateway\config.yaml'  # the same file in both modes: only the environment differs
$vars['CF_AIG_AUTH_HEADER'] = "Bearer $($vars['CF_AIG_TOKEN'])"
$vars['GATEWAY_MODE'] = $Mode
$vars['GATEWAY_DB'] = $db
$vars['GATEWAY_RUN_ID'] = $RunId
$vars['PYTHONUTF8'] = '1'  # without it a redirected cp1252 stdout crashes the proxy banner (spike F7)

New-Item -ItemType Directory -Force -Path (Split-Path $db) | Out-Null
foreach ($k in $vars.Keys) {
    $derived = @('LITELLM_MASTER_KEY', 'OPENROUTER_API_KEY', 'CF_AIG_TOKEN', 'CF_AIG_AUTH_HEADER', 'GATEWAY_MODE', 'GATEWAY_DB', 'GATEWAY_RUN_ID', 'T1_API_BASE', 'T2_API_BASE', 'PYTHONUTF8')
    $shellValue = [Environment]::GetEnvironmentVariable($k, 'Process')
    if ($k -notin $derived -and $shellValue) { continue }  # a plugin parameter set in the shell wins
    [Environment]::SetEnvironmentVariable($k, [string]$vars[$k], 'Process')
}

Write-Host "gateway: mode=$Mode run=$RunId db=$db port=$Port (127.0.0.1 only)"
if ($Mode -eq 'mock') { Write-Host "master key (mock only): sk-mock-$RunId" }
& $litellm --config $config --host 127.0.0.1 --port $Port --num_workers 1
exit $LASTEXITCODE  # a failed start (for example a bad parameter) must not look like success
