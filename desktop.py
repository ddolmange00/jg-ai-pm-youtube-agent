"""Native desktop entry point. Bind the private loopback socket before opening the window."""
import socket
import threading
import time

import uvicorn


def main():
    import webview
    from app.main import app, runner

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 12
            while not server.started:
                if not worker.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("로컬 서버를 시작하지 못했습니다.")
                time.sleep(0.05)
            window = webview.create_window("댓글 스튜디오", f"http://127.0.0.1:{port}",
                                           width=1440, height=900, min_size=(760, 560))
            def allow_close():
                if runner.active():
                    return window.create_confirmation_dialog("게시 진행 중", "게시 확인을 중단하고 종료할까요?")
                return True
            window.events.closing += allow_close
            webview.start()
        finally:
            server.should_exit = True
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
