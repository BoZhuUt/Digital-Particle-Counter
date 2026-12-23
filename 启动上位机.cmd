@echo off
cd /d "%~dp0"
python -c "import tkinter, numpy, matplotlib, serial"
if errorlevel 1 goto failed
start "" pythonw "host\viewer.py"
exit /b 0
:failed
echo Please install host/requirements.txt with Python first.
pause
