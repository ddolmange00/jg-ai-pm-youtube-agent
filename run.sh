#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "============================================"
echo "  JG 유튜브 댓글 에이전트 - 시작"
echo "============================================"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[오류] python3 가 없습니다. Python 3.10 이상을 설치하세요."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/4] 가상환경 만드는 중..."
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo "[2/4] 필요한 패키지 확인 중..."
if ! python -c "import fastapi, uvicorn, yaml, requests, yt_dlp, playwright" 2>/dev/null; then
  echo "    패키지 설치 중... (처음 한 번만)"
  python -m pip install --upgrade pip >/dev/null
  python -m pip install -r requirements.txt
fi

echo "[3/4] 설정 파일 확인 중..."
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
fi

echo "[4/4] 대시보드 실행 중... (끝내려면 Ctrl+C)"
python run.py
