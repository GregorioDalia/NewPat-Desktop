@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0avvio_windows.ps1" %*
set "KitExit=%ERRORLEVEL%"
echo.
pause
exit /b %KitExit%
