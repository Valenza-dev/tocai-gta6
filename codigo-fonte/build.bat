@echo off
rem Compila launcher\tocai-launcher.asi (precisa do Visual Studio com C++).
setlocal
set "VCV=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat"
if not exist "%VCV%" (echo vcvars64.bat nao encontrado & exit /b 1)
call "%VCV%" >nul
cd /d "%~dp0"
cl /nologo /O2 /W4 /MT /LD /DUNICODE /D_UNICODE tocai_launcher.c /link /OUT:tocai-launcher.asi /NOIMPLIB kernel32.lib
set ERR=%errorlevel%
del /q tocai_launcher.obj tocai-launcher.exp 2>nul
exit /b %ERR%
