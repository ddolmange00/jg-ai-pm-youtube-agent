"""Windows desktop with an embedded Qt WebEngine and a private loopback server."""
import argparse
import socket
import sys
import threading
import time

import uvicorn
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox


def main() -> int:
    from app.main import app, runner

    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args()
    qt = QApplication([sys.argv[0]])
    qt.setApplicationName("댓글 스튜디오")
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

            class StudioWindow(QMainWindow):
                def closeEvent(self, event):
                    if runner.active() and QMessageBox.question(
                        self, "게시 진행 중", "게시 확인을 중단하고 종료할까요?"
                    ) != QMessageBox.StandardButton.Yes:
                        event.ignore()
                        return
                    super().closeEvent(event)

            window = StudioWindow()
            window.setWindowTitle("댓글 스튜디오")
            window.resize(1440, 900)
            window.setMinimumSize(760, 560)
            view = QWebEngineView(window)
            window.setCentralWidget(view)

            def open_link(request):
                if request.isUserInitiated() and request.requestedUrl().scheme() in {"http", "https"}:
                    QDesktopServices.openUrl(request.requestedUrl())

            page = view.page()
            page.newWindowRequested.connect(open_link)
            if args.smoke_test:
                # Read live DOM state after app.js has rendered the API-supplied account list.
                probe = QTimer(window)
                probe.setInterval(400)
                def check_editor():
                    page.runJavaScript(
                        "Boolean(document.querySelector('#draftText') && "
                        "document.querySelector('#accountSelect')?.options.length > 1 && "
                        "document.querySelector('#manageProfiles')?.onclick)",
                        QWebEnginePage.JavaScriptWorldId.MainWorld.value,
                        lambda ready: qt.exit(0) if ready else None,
                    )
                probe.timeout.connect(check_editor)
                probe.start()
                QTimer.singleShot(60000, lambda: qt.exit(2))
            view.load(QUrl(f"http://127.0.0.1:{port}/"))
            window.show()
            return qt.exec()
        finally:
            server.should_exit = True
            worker.join(timeout=5)


if __name__ == "__main__":
    sys.exit(main())
