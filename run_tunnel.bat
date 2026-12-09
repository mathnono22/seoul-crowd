@echo off
cd /d %~dp0
:loop
cloudflared.exe tunnel --url http://localhost:8000
echo 터널이 종료되어 5초 후 다시 시작합니다...
timeout /t 5 /nobreak >nul
goto loop