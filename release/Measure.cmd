@echo off
setlocal
set "vrmRoot=%ProgramFiles%\VRM Workspace"
if not exist "%vrmRoot%\python\python.exe" (
  echo Install VRM Workspace at its default location first.
  exit /b 1
)
"%vrmRoot%\python\python.exe" -IsB "%~dp0verify_install.py" "%vrmRoot%"
if errorlevel 1 exit /b 1
set "vrmRate=%~1"
if not defined vrmRate set /p "vrmRate=Expected center and output refresh rate in Hz: "
if "%~2"=="" (
  "%vrmRoot%\python\python.exe" -EsB "%vrmRoot%\prototypes\webcam\workspace.py" --qualify "%~dp0." "%vrmRate%"
) else (
  "%vrmRoot%\python\python.exe" -EsB "%vrmRoot%\prototypes\webcam\workspace.py" --qualify "%~dp0." "%vrmRate%" "%~2"
)
exit /b %errorlevel%
