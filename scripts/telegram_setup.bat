@echo off
rem Double-click to run the one-time Telegram setup. Window stays open so you can read the result.
powershell -NoProfile -NoExit -ExecutionPolicy Bypass -File "%~dp0telegram_setup.ps1"
