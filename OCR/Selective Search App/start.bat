@echo off
rem Selective Search - start the web app on http://localhost:8000
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo Creating the Python environment (first time only) ...
  python -m venv venv || goto :err
  venv\Scripts\python.exe -m pip install -r requirements.txt || goto :err
)
echo Open http://localhost:8000 in the browser. Close this window to stop.
venv\Scripts\python.exe app.py
goto :eof
:err
echo Setup failed - see the message above.
pause
