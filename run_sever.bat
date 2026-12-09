@echo off
cd /d %~dp0
:loop
.venv\Scripts\python.exe app.py
echo 서버가 종료되어 5초 후 다시 시작합니다...
timeout /t 5 /nobreak >nul
goto loop