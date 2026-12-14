<#
.SYNOPSIS
  One-time Telegram setup for the alerting layer. Reads TELEGRAM_BOT_TOKEN from .env (never printed), checks it with
  Telegram, waits for you to message the bot, saves your chat id as TELEGRAM_CHAT_ID in .env, and sends a test message.
.EXAMPLE
  .\scripts\telegram_setup.ps1
#>
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Say([string]$Message, [string]$Color = 'White') { Write-Host $Message -ForegroundColor $Color }

$root = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $root '.env'
Say "Telegram setup for LLM Gateway Alerts" Cyan
Say "Reading $envPath (the token is never shown)"

if (-not (Test-Path -LiteralPath $envPath)) { Say "No .env file found. Copy .env.example to .env first." Red; return }
$lines = New-Object 'System.Collections.Generic.List[string]'
foreach ($l in [IO.File]::ReadAllLines($envPath)) { $lines.Add($l) }

$tokenLine = $lines | Where-Object { $_ -match '^\s*TELEGRAM_BOT_TOKEN\s*=' } | Select-Object -First 1
if (-not $tokenLine) {
    Say "There is no TELEGRAM_BOT_TOKEN line in .env." Red
    Say "Add a line:  TELEGRAM_BOT_TOKEN=<the token from BotFather>  then save and run this again." Yellow
    return
}
$t = ($tokenLine -split '=', 2)[1].Trim().Trim('"').Trim("'")

# Shape check, without showing the token
$problems = @()
if ($t.Length -eq 0) { $problems += 'the value after = is empty' }
if ($t -match '\s') { $problems += 'it contains a space' }
if ($t -notmatch ':') { $problems += 'it has no colon (a token looks like 1234567890:AAH...)' }
if ($t -match '^bot') { $problems += 'it starts with "bot" (paste only the token, not a URL)' }
if ($t -match '^https?:') { $problems += 'it is a web address, not the token' }
if ($problems.Count -eq 0 -and $t -notmatch '^\d{6,}:[A-Za-z0-9_-]{30,}$') { $problems += 'it does not have the usual shape: digits, a colon, then 30 or more letters' }
if ($problems.Count -gt 0) {
    Say ("The token in .env looks wrong ({0} characters): {1}." -f $t.Length, ($problems -join '; ')) Red
    Say "Fix: in Telegram, open @BotFather, send /mybots, pick your bot, API Token, copy it, put it after the = sign on the TELEGRAM_BOT_TOKEN line in .env, save, run this again." Yellow
    return
}
Say ("Token shape OK ({0} characters)." -f $t.Length) Green

# Does Telegram accept it?
try {
    $me = Invoke-RestMethod -Uri "https://api.telegram.org/bot$t/getMe" -TimeoutSec 20
} catch {
    $code = $null
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    if ($code -eq 401 -or $code -eq 404) {
        Say "Telegram does not recognise this token (HTTP $code). It may be mistyped or revoked." Red
        Say "Fix: in @BotFather send /mybots, pick your bot, API Token, copy it again into .env, save, run this again." Yellow
    } else {
        Say "Could not reach Telegram (HTTP $code). Check the internet connection and run this again." Red
    }
    return
}
$botName = $me.result.username
Say "Token works. Your bot is @$botName" Green

# Wait for a message from you
Say ""
Say "NOW: open Telegram on your phone, search @$botName, press START (or send: hi)." Yellow
Say "Waiting up to 2 minutes..." Yellow
$chats = [ordered]@{}
$deadline = (Get-Date).AddSeconds(120)
while ((Get-Date) -lt $deadline -and $chats.Count -eq 0) {
    try {
        $u = Invoke-RestMethod -Uri "https://api.telegram.org/bot$t/getUpdates?timeout=10" -TimeoutSec 25
    } catch {
        Say "getUpdates failed; trying again in 5 s." DarkYellow
        Start-Sleep -Seconds 5
        continue
    }
    foreach ($r in $u.result) {
        foreach ($m in @($r.message, $r.edited_message, $r.my_chat_member)) {
            if ($m -and $m.chat -and $m.chat.type -eq 'private') {
                $chats[[string]$m.chat.id] = $m.chat.first_name
            }
        }
    }
}
if ($chats.Count -eq 0) {
    Say "No message reached the bot in 2 minutes. Send @$botName a message, then run this again." Red
    return
}
if ($chats.Count -gt 1) {
    Say "More than one person has messaged the bot:" Yellow
    foreach ($k in $chats.Keys) { Say "  $k  ($($chats[$k]))" }
    Say "Put yours in .env as TELEGRAM_CHAT_ID=<number> yourself." Yellow
    return
}
$chatId = @($chats.Keys)[0]
Say "Found your chat: $chatId ($($chats[$chatId]))" Green

# Save TELEGRAM_CHAT_ID in .env (only that line changes)
$newLine = "TELEGRAM_CHAT_ID=$chatId"
$idx = -1
for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match '^\s*TELEGRAM_CHAT_ID\s*=') { $idx = $i; break } }
if ($idx -ge 0) { $lines[$idx] = $newLine } else { $lines.Add($newLine) }
[IO.File]::WriteAllLines($envPath, $lines, (New-Object System.Text.UTF8Encoding $false))
Say "Saved TELEGRAM_CHAT_ID in .env." Green

# Test message
try {
    Invoke-RestMethod -Method Post -Uri "https://api.telegram.org/bot$t/sendMessage" -TimeoutSec 20 `
        -Body @{ chat_id = $chatId; text = 'LLM Gateway Alerts: test message. Telegram alerting is set up.' } | Out-Null
    Say "Test message sent. Your phone should buzz now." Green
} catch {
    Say "Saving worked, but the test message failed. Run this again in a minute." Red
}
Remove-Variable t
Say "Done. You can close this window." Cyan
