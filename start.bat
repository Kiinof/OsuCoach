@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" goto launch_silent

echo ========================================================
echo   OsuCoach - Premiere installation de l'environnement
echo ========================================================
where uv >nul 2>nul
if %errorlevel%==0 (
    uv venv .venv --python 3.11
    uv pip install --python .venv\Scripts\python.exe -r requirements.txt
) else (
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements.txt
)
if %errorlevel% neq 0 (
    echo [ERREUR] Impossible d'installer les dependances Python.
    pause
    exit /b 1
)

:launch_silent
start "" ".venv\Scripts\pythonw.exe" -m backend.launcher
endlocal
exit /b 0
