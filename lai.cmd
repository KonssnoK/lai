@echo off
setlocal
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Create the virtual environment in the LAI checkout first. 1>&2
  exit /b 1
)
"%PY%" "%~dp0lai.py" %*
exit /b %errorlevel%
