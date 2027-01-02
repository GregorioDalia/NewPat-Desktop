@echo off
setlocal DisableDelayedExpansion
call "%~dp0Avvia-Collaudo-Windows.cmd" --suite perf23-defaults-120
exit /b %ERRORLEVEL%
