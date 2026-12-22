@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE="
if exist "C:\Users\tais4\AppData\Local\Programs\Python\Python312\python.exe" (
    set "PYTHON_EXE=C:\Users\tais4\AppData\Local\Programs\Python\Python312\python.exe"
) else (
    where py.exe >nul 2>&1
    if %errorlevel%==0 (
        set "PYTHON_EXE=py.exe -3"
    ) else (
        set "PYTHON_EXE=python"
    )
)

echo [1/3] Generating icon...
%PYTHON_EXE% -c "from pathlib import Path; from icon_gen import ensure_icon_file; ensure_icon_file(Path('assets/sd_icon.ico'))"
if errorlevel 1 exit /b 1

echo [2/3] Ensuring PyInstaller is installed...
%PYTHON_EXE% -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    %PYTHON_EXE% -m pip install pyinstaller
    if errorlevel 1 exit /b 1
)

echo [3/3] Building dist\SDCardOrganizer.exe ...
%PYTHON_EXE% -m PyInstaller --noconfirm --clean --onefile --windowed --name SDCardOrganizer --icon "assets\sd_icon.ico" main.py
if errorlevel 1 exit /b 1

echo.
echo Build complete: %cd%\dist\SDCardOrganizer.exe
exit /b 0
