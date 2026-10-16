@echo off
rem Daily job for AI CUP agent (called by Task Scheduler "AICUP-daily")
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
.venv\Scripts\python.exe -m agent.daily %*
