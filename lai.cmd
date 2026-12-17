@echo off
setlocal
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Create the virtual environment in the LAI checkout first. 1>&2
  exit /b 1
)
rem The dashboard exits with 75 when its Restart button is used: start it again on the current checkout.
if /i "%~1"=="dashboard" set "LAI_RESTARTABLE=1"
:run
"%PY%" "%~dp0lai.py" %*
if defined LAI_RESTARTABLE if %errorlevel%==75 goto run
exit /b %errorlevel%
