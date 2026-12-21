@echo off
title League voice coach
cd /d "%~dp0"
python -m coach.main %*
pause
