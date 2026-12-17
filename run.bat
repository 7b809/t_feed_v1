@echo off
setlocal
cd /d "%~dp0"
if not exist "myenv\Scripts\python.exe" (
  python -m venv myenv
  if errorlevel 1 exit /b 1
)
call "myenv\Scripts\activate.bat"
if errorlevel 1 exit /b 1
python -m pip install --upgrade pip
if errorlevel 1 exit /b 1
python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
if "%API_HOST%"=="" set "API_HOST=0.0.0.0"
if "%API_PORT%"=="" set "API_PORT=8001"
python -m uvicorn main:app --host %API_HOST% --port %API_PORT%
endlocal
