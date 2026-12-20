@echo off
rem Inicia o player do Tocai em segundo plano (sem janela). Ele fecha sozinho quando o jogo fecha (o launcher nao conta).
setlocal
set "HERE=%~dp0"
if exist "%HERE%daemon\tocai_daemon.py" (set "DAEMON=%HERE%daemon\tocai_daemon.py") else (set "DAEMON=%HERE%tocai_daemon.py")
call :findpy
if not defined PYW (
  echo [Tocai] Python 3 nao encontrado. Instale em https://www.python.org e rode: py -m pip install -U yt-dlp
  pause
  exit /b 1
)
start "" "%PYW%" "%DAEMON%" --watch-game
echo [Tocai] Player iniciado em segundo plano.
exit /b 0

:findpy
set "PYW="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" & goto :eof
for %%P in (pythonw.exe) do if not "%%~$PATH:P"=="" set "PYW=%%~$PATH:P" & goto :eof
where pyw >nul 2>nul && set "PYW=pyw"
goto :eof
