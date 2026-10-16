@echo off
rem Generate today's D-Plan from the newest DataPack (Downloads or inbox), then open the output folder
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
.venv\Scripts\python.exe -m agent.daily --dplan
for /f "delims=" %%d in ('dir /b /ad /o-n out ^| findstr /r "^20[0-9][0-9]-"') do (start "" "out\%%d" & goto :done)
:done
pause
