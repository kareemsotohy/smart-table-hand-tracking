@echo off
rem Smart Table hand tracker: check the setup, then start the tracker.
rem
rem   start_table.bat                      the tracker only (config.yaml)
rem   start_table.bat "C:\path\to\games"   also serve the games at http://localhost:8000/games/
rem
rem Stop: press q in the preview window (or Ctrl+C here). Close the
rem "Smart Table games" window to stop the game server.

setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "GAMES=%~1"

echo === Smart Table hand tracker ===

if not exist "%PY%" (
    echo.
    echo [FAIL] The virtual environment .venv was not found in %CD%
    py -3.13 --version >nul 2>&1
    if errorlevel 1 (
        echo        Python 3.13 is not installed either. Install it from https://www.python.org
        echo        ^(tick "Add python.exe to PATH" and keep the "py launcher"^), then run:
    ) else (
        echo        Create it once, in this folder:
    )
    echo          py -3.13 -m venv .venv
    echo          .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo        Then start this file again. Details: README.md, "Quick start".
    goto :end_fail
)

if defined GAMES (
    "%PY%" scripts\check_setup.py --games "%GAMES%"
) else (
    "%PY%" scripts\check_setup.py
)
if errorlevel 1 (
    echo.
    echo The tracker was not started. Fix the FAIL lines above, then start this file again.
    goto :end_fail
)

if defined GAMES (
    echo.
    echo Starting the game server in its own window: http://localhost:8000/games/
    start "Smart Table games" "%PY%" adapter\dev_server.py --games "%GAMES%"
)

echo.
echo Starting the tracker. Games connect to ws://localhost:8765
echo To stop: press q in the preview window, or Ctrl+C here.
if defined GAMES echo Close the "Smart Table games" window to stop the game server.
echo.
"%PY%" main.py
set "CODE=%ERRORLEVEL%"
echo.
echo The tracker stopped (exit code %CODE%).
pause
endlocal & exit /b %CODE%

:end_fail
echo.
pause
endlocal & exit /b 1
