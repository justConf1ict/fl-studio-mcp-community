@echo off
setlocal
"%~dp0..\.venv\Scripts\python.exe" -B "%~dp0open_fl_session.py" %*
set "rc=%errorlevel%"
if not "%rc%"=="0" if "%~1"=="" pause
exit /b %rc%
