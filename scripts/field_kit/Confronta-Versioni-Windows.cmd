@echo off
setlocal
call "%~dp0Avvia-Collaudo-Windows.cmd" --choose-versions
exit /b %ERRORLEVEL%
