@echo off
chcp 65001 >nul
cd /d "%~dp0.."
python pwa\start_pwa.py
pause
