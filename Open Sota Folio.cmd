@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0runtime\pythonw.exe" (
    echo The bundled runtime was not found.
    echo Extract the entire Sota Folio ZIP before opening the app.
    pause
    exit /b 1
)
set "TCL_LIBRARY=%~dp0runtime\tcl\tcl8.6"
set "TK_LIBRARY=%~dp0runtime\tcl\tk8.6"
start "" /D "%~dp0." "%~dp0runtime\pythonw.exe" -B -X utf8 "%~dp0pdf_to_epub_app.pyw"
