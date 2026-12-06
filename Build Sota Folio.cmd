@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\python.exe" -B -X utf8 "%~dp0Build\build.py" %*
set "BUILD_STATUS=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %BUILD_STATUS%
