@echo off
setlocal enableextensions
title Metro Exodus Trainer (Overlay)
rem Frida needs admin to attach to the game - self-elevate.
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Requesting administrator rights ^(Frida needs admin to attach^)...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
rem pythonw = no console window over the game; falls back to python if unavailable
where pythonw >nul 2>&1 && (start "" pythonw "%~dp0metro_trainer.py" --overlay) || (start "" python "%~dp0metro_trainer.py" --overlay)
