@echo off
cd /d "%~dp0"
set "PYW="
if exist "venv\Scripts\pythonw.exe" set "PYW=venv\Scripts\pythonw.exe"
if not defined PYW if exist ".venv\Scripts\pythonw.exe" set "PYW=.venv\Scripts\pythonw.exe"
if not defined PYW (
    for %%I in (pyw.exe pythonw.exe) do (
        if not defined PYW (
            for /f "delims=" %%P in ('where %%I 2^>nul') do if not defined PYW set "PYW=%%P"
        )
    )
)
if not defined PYW (
    echo Could not find pythonw.exe. Install Python 3.11+ from https://www.python.org/downloads/
    echo or run launch-windows.ps1 once to create the venv, then try again.
    pause
    exit /b 1
)
start "" "%PYW%" -m scripts.windows_workspace_picker
