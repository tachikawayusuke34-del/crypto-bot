@echo off
cd /d "%~dp0"
start "trader monitor" cmd /k py position_monitor.py
start "material collector" cmd /k py collector.py
