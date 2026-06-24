@echo off
:: ============================================================
::  build.bat — one-click builder for storage_optimizer.exe
::
::  Requirements:
::    - Python 3.10+ on PATH
::    - pip install pyinstaller        (done automatically below)
::    - Optional: UPX on PATH for smaller output
::
::  Output: dist\storage_optimizer.exe
:: ============================================================

setlocal enabledelayedexpansion

echo.
echo ============================================================
echo   Storage Optimizer -- EXE Builder
echo ============================================================
echo.

:: ── 1. Verify Python is available ────────────────────────────
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found on PATH.
    echo         Install from https://python.org and re-run.
    pause
    exit /b 1
)

for /f "tokens=*" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo [OK] Found %PYVER%

:: ── 2. Install / upgrade PyInstaller ─────────────────────────
echo.
echo [*] Installing / upgrading PyInstaller ...
python -m pip install --upgrade pyinstaller --quiet
if errorlevel 1 (
    echo [ERROR] pip install failed. Check your internet connection.
    pause
    exit /b 1
)
echo [OK] PyInstaller ready.

:: ── 3. Clean previous build artefacts ────────────────────────
echo.
echo [*] Cleaning previous build output ...
if exist build\ (
    rmdir /s /q build
    echo     Removed build\
)
if exist dist\ (
    rmdir /s /q dist
    echo     Removed dist\
)

:: ── 4. Run PyInstaller with the spec file ────────────────────
echo.
echo [*] Building exe (this may take 30-60 seconds) ...
pyinstaller storage_optimizer.spec
if errorlevel 1 (
    echo.
    echo [ERROR] PyInstaller failed. Check the output above for details.
    pause
    exit /b 1
)

:: ── 5. Confirm output ─────────────────────────────────────────
echo.
if exist dist\storage_optimizer.exe (
    for %%F in (dist\storage_optimizer.exe) do set SIZE=%%~zF
    set /a SIZE_MB=!SIZE! / 1048576
    echo ============================================================
    echo   BUILD SUCCESSFUL
    echo   Output : dist\storage_optimizer.exe  (~!SIZE_MB! MB)
    echo ============================================================
    echo.
    echo Quick test (dry-run on C: drive):
    echo   dist\storage_optimizer.exe --drives C:
    echo.
) else (
    echo [ERROR] Expected output not found at dist\storage_optimizer.exe
    pause
    exit /b 1
)

endlocal
pause
