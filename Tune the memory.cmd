@echo off
rem Local Models: gives each installed model the largest working memory that really fits this PC's graphics card.
rem Run Install.cmd first. Close other things that use the graphics card. A few minutes per model.
rem How it measures, and how to set a size by hand, is at the top of setup\tune_memory.py and in the README.
title Local Models: tune the working memory
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run Install.cmd first: the app is not installed in this folder yet.
  echo.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0setup\tune_memory.py" %*
echo.
if "%~1"=="" pause
exit /b %ERRORLEVEL%
