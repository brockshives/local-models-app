@echo off
rem Local Models: the one-click installer. Double-click this file.
rem It checks the PC, downloads the model engine and the models you tick, makes a Desktop shortcut and opens the app.
rem Safe to run again: it skips whatever is already there. What it does, step by step, is in setup\install.ps1.
title Local Models: install
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\install.ps1" %*
echo.
if "%~1"=="" pause
exit /b %ERRORLEVEL%
