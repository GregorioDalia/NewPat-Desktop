@echo off
setlocal DisableDelayedExpansion
call "%~dp0Avvia-Collaudo-Windows.cmd" --suite single-60 --probe-io --compare-screen
exit /b %ERRORLEVEL%
