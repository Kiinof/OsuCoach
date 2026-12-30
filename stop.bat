@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist "data\osucoach.pid" (
    set /p OSUPID=<"data\osucoach.pid"
    if not "%OSUPID%"=="" taskkill /PID %OSUPID% /F >nul 2>nul
    del /q "data\osucoach.pid" >nul 2>nul
)

taskkill /IM tosu.exe /F >nul 2>nul
endlocal
exit /b 0
