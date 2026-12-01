@echo off
rem Double-click to open the automeet app. Closing this window quits the app.
cd /d "%~dp0"
".venv\Scripts\python.exe" automeet.py app
if errorlevel 1 pause
