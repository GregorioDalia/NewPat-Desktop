@echo off
setlocal DisableDelayedExpansion
call "%~dp0Avvia-Collaudo-Windows.cmd" --suite perf22-60
exit /b %ERRORLEVEL%
