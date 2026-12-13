@echo off
cd /d "%~dp0"
set "PY=%USERPROFILE%\Alarmhelper-Daten\venv\Scripts\python.exe"
if not exist "%PY%" (
  py -3 -m venv "%USERPROFILE%\Alarmhelper-Daten\venv" && "%PY%" -m pip install -r requirements.txt
)
"%PY%" -B -m alarmhelper
pause
