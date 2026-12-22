@echo off
setlocal
set "APP_DIR=%~dp0"
set "MAIN_PY=%APP_DIR%main.py"

where pyw.exe >nul 2>&1
if %errorlevel%==0 (
    start "" pyw.exe "%MAIN_PY%" %*
    exit /b 0
)

if exist "C:\Users\tais4\AppData\Local\Programs\Python\Python312\pythonw.exe" (
    start "" "C:\Users\tais4\AppData\Local\Programs\Python\Python312\pythonw.exe" "%MAIN_PY%" %*
    exit /b 0
)

start "" pythonw "%MAIN_PY%" %*
exit /b 0
