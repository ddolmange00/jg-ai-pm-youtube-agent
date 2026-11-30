@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
if errorlevel 1 exit /b 1
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 exit /b 1
.venv\Scripts\python -m PyInstaller --noconfirm --windowed --onedir --name CommentStudio --collect-all playwright --exclude-module webview --exclude-module pythonnet --exclude-module clr --collect-all yt_dlp --add-data "web;web" --add-data "config.example.yaml;." desktop.py
