@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo   JG 유튜브 댓글 에이전트 - 시작
echo ============================================

where python >nul 2>nul
if errorlevel 1 (
  echo [오류] Python 이 설치되어 있지 않습니다.
  echo https://www.python.org/downloads/ 에서 설치하세요. (설치 시 "Add python.exe to PATH" 체크)
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/4] 가상환경 만드는 중...
  python -m venv .venv
)

call ".venv\Scripts\activate.bat"

echo [2/4] 필요한 패키지 확인 중...
python -c "import fastapi, uvicorn, yaml, requests, yt_dlp, playwright" 2>nul
if errorlevel 1 (
  echo     패키지 설치 중... (처음 한 번만, 1~3분)
  python -m pip install --upgrade pip >nul
  python -m pip install -r requirements.txt
)

echo [3/4] 설정 파일 확인 중...
if not exist "config.yaml" copy "config.example.yaml" "config.yaml" >nul

echo [4/4] 대시보드 실행 중... 브라우저가 자동으로 열립니다.
echo     (끝내려면 이 창에서 Ctrl+C)
python run.py

pause
