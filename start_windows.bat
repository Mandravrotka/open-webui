@echo off
chcp 65001 >nul
call "%~dp0backend\start_windows.bat" %*
