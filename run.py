"""대시보드 실행 진입점.

    python run.py            # config.yaml 의 host:port 로 실행
    python run.py --reload   # 개발용 자동 리로드
"""
from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

BASE_DIR = Path(__file__).resolve().parent


def _free_port(host: str, start: int, tries: int = 10) -> int:
    for offset in range(tries):
        port = start + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    return start


def _open_browser(url: str, delay: float = 1.6) -> None:
    def _run() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:  # 브라우저 자동 실행은 실패해도 무시
            pass

    threading.Thread(target=_run, daemon=True).start()


def main() -> None:
    parser = argparse.ArgumentParser(description="JG 유튜브 댓글 에이전트 대시보드")
    parser.add_argument("--reload", action="store_true", help="코드 변경 시 자동 재시작")
    parser.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 끄기")
    args = parser.parse_args()

    from app.config import load_config

    cfg = load_config()
    host = cfg.get("server.host", "127.0.0.1")
    port = int(cfg.get("server.port", 8765))
    port = _free_port(host, port)
    url = f"http://{host}:{port}"

    print("\n  대시보드 주소:", url, "\n")
    if not args.no_browser:
        _open_browser(url)

    uvicorn.run("app.main:app", host=host, port=port, reload=args.reload, log_level="info")


if __name__ == "__main__":
    main()
