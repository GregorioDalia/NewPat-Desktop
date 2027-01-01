@echo off
setlocal
call "%~dp0Avvia-Collaudo-Windows.cmd" --suite full
exit /b %ERRORLEVEL%
