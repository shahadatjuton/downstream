@echo off
rem Double-click to install or update IDM Clone for this Windows user.
rem Works with Smart App Control turned on: the app runs on the signed python.org interpreter.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
if errorlevel 1 (
  echo.
  echo Installation failed. See the messages above.
)
echo.
pause
