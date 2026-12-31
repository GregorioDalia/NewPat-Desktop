@echo off
setlocal DisableDelayedExpansion
call "%~dp0Avvia-Collaudo-Windows.cmd" --suite single-60
exit /b %ERRORLEVEL%
