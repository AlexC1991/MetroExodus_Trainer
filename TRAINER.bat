@echo off
setlocal enableextensions
title Metro Exodus Trainer
rem Frida needs admin to attach to the game - self-elevate.
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Requesting administrator rights ^(Frida needs admin to attach^)...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
python "%~dp0metro_trainer.py"
if errorlevel 1 (
  echo.
  echo If you saw "python is not recognized", install Python 3.12 ^(tick "Add to PATH"^),
  echo then in this folder run:  pip install -r requirements.txt
  pause
)
