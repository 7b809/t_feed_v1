@echo off
cls
cd /d "%~dp0"

echo ================================================
echo              Consumer Agent
echo ================================================
echo.

set "VENV_PATH="
if exist "myenv\Scripts\python.exe" (
    set "VENV_PATH=%CD%\myenv"
    echo Virtual environment found in current folder.
) else if exist "..\myenv\Scripts\python.exe" (
    set "VENV_PATH=%CD%\..\myenv"
    echo Virtual environment found in parent folder.
) else (
    echo Virtual environment not found. Creating myenv...
    python -m venv myenv
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment.
        pause
        exit /b 1
    )
    set "VENV_PATH=%CD%\myenv"
)

call "%VENV_PATH%\Scripts\activate.bat"
if errorlevel 1 (
    echo ERROR: Failed to activate virtual environment.
    pause
    exit /b 1
)

echo.
echo Runtime data in storage\ and logs\ will be preserved.
echo Installing dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Dependency installation failed.
    pause
    exit /b 1
)

echo.
echo Starting Consumer Agent with Uvicorn...
python -m uvicorn main:app --host 0.0.0.0 --port 8001
