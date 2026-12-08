@echo off
rem Double-click to open the actionmic app. Closing this window quits the app.
cd /d "%~dp0"
".venv\Scripts\python.exe" actionmic.py app
if errorlevel 1 pause
