@echo off
rem Local Models: adds the Sandbox computer, a walled-off Linux system for a model to work in.
rem Run Install.cmd first. This takes about ten minutes and 1.5 GB of downloads, and needs WSL 2 (it says how if it is missing).
rem What it does, step by step, is at the top of setup\make_sandbox.py.
title Local Models: add the Sandbox computer
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run Install.cmd first: the app is not installed in this folder yet.
  echo.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0setup\make_sandbox.py" %*
echo.
if "%~1"=="" pause
exit /b %ERRORLEVEL%
