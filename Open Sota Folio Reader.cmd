@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0runtime\python.exe" (
    echo The bundled runtime was not found.
    echo Extract the entire Sota Folio ZIP before opening the reader.
    pause
    exit /b 1
)
"%~dp0runtime\python.exe" -B -X utf8 -m sota_folio.reader %*
exit /b %errorlevel%
