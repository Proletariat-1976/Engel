"""Desktop & local HTTP launcher for Engel."""

from __future__ import annotations

import argparse
import ctypes
import os
import secrets
import socket
import sys
import threading
import time
import traceback

import httpx
import uvicorn

from app.api.server import create_app
from app.audio.kokoro_worker import shutdown_all_workers
from app.core.translation_worker import shutdown_translation_workers
from app.paths import FRONTEND_DIR, USER_DATA_DIR, ensure_runtime_dirs
from app.startup_trace import record_startup

THEME_BG_COLORS = {
    "serika": "#323437",
    "dark": "#323437",
    "paper": "#f8f6ed",
    "light": "#f8f6ed",
    "night": "#142825",
    "gruvbox": "#282828",
}


def _ensure_stdio() -> None:
    """Under pythonw.exe / --noconsole, stdout and stderr are None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _show_windows_error(title: str, message: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        pass


def _set_windows_app_id() -> None:
    """Use Engel's own taskbar icon and identity instead of pythonw.exe."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Engel.Desktop")
    except Exception:
        pass


def _acquire_single_instance_mutex() -> int | None:
    """Prevent double-click race launching two desktop instances on the same SQLite DB."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\EngelDesktopSingleInstance")
        ERROR_ALREADY_EXISTS = 183
        if handle and kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            # Try focusing an already-open Engel window
            hwnd = ctypes.windll.user32.FindWindowW(None, "Engel")
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            return -1
        return int(handle) if handle else None
    except Exception:
        return None


def _release_single_instance_mutex(handle: int | None) -> None:
    if sys.platform == "win32" and handle and handle > 0:
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass


def _bind_socket(host: str = "127.0.0.1", port: int | None = None) -> tuple[socket.socket, int]:
    """Bind socket once and pass directly to uvicorn to avoid TOCTOU races & silent port conflicts."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port or 0))
        sock.listen(128)
        chosen_port = int(sock.getsockname()[1])
        return sock, chosen_port
    except Exception:
        sock.close()
        raise


def _wait_for_server(
    url: str,
    token: str,
    thread: threading.Thread,
    timeout_sec: float = 30.0,
) -> bool:
    deadline = time.monotonic() + timeout_sec
    with httpx.Client(trust_env=False, timeout=0.5) as client:
        while time.monotonic() < deadline:
            if not thread.is_alive():
                return False
            try:
                resp = client.get(f"{url}/api/ready", headers={"X-Engel-Token": token})
                if resp.status_code == 200:
                    return True
            except httpx.RequestError:
                pass
            time.sleep(0.08)
    return False


def _run_server(server: uvicorn.Server, sock: socket.socket) -> None:
    """Keep failures from the background HTTP thread visible under pythonw.exe."""
    try:
        server.run(sockets=[sock])
    except BaseException:
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        (USER_DATA_DIR / "startup_error.log").write_text(traceback.format_exc(), encoding="utf-8")
        record_startup("HTTP server thread failed")
        raise


def start_background_server(
    host: str = "127.0.0.1",
    port: int | None = None,
) -> tuple[str, str, uvicorn.Server, threading.Thread, str]:
    record_startup("server setup begin")
    _ensure_stdio()
    sock, chosen_port = _bind_socket(host, port)
    record_startup("loopback socket bound")
    token = secrets.token_urlsafe(24)
    asgi_app = create_app(session_token=token)
    record_startup("application and profile initialized")
    db = getattr(asgi_app.state, "db", None)
    try:
        saved_theme = db.get_settings().theme if db is not None else "paper"
    except Exception:
        saved_theme = "paper"
    bg_color = THEME_BG_COLORS.get(saved_theme, "#323437")

    # log_config=None avoids uvicorn's DefaultFormatter calling sys.stdout.isatty() under pythonw.exe
    config = uvicorn.Config(
        asgi_app,
        host=host,
        port=chosen_port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(
        target=_run_server,
        args=(server, sock),
        daemon=True,
        name="engel-http-server",
    )
    thread.start()
    record_startup("HTTP server thread started")
    url = f"http://{host}:{chosen_port}"
    if not _wait_for_server(url, token, thread):
        server.should_exit = True
        thread.join(timeout=2.0)
        raise RuntimeError(f"本地服务启动失败或超时：{url}")
    record_startup("HTTP server ready")
    return url, token, server, thread, bg_color


def run_desktop() -> None:
    _ensure_stdio()
    record_startup("desktop entry")
    parser = argparse.ArgumentParser(description="Engel Desktop")
    parser.add_argument("--server-only", action="store_true", help="仅启动本地 HTTP 服务，不弹出桌面窗口")
    parser.add_argument("--port", type=int, default=None, help="指定本地端口（默认随机空闲端口）")
    parser.add_argument("--debug", action="store_true", help="开启 WebView2 调试模式")
    args = parser.parse_args()

    mutex_handle: int | None = None
    if not args.server_only:
        _set_windows_app_id()
        mutex_handle = _acquire_single_instance_mutex()
        if mutex_handle == -1:
            record_startup("duplicate launch ignored")
            return
        record_startup("single-instance lock acquired")

    try:
        url, _token, server, thread, bg_color = start_background_server(port=args.port)

        if args.server_only:
            print(f"Engel 本地服务已运行：{url}")
            print("按 Ctrl+C 退出。")
            try:
                while thread.is_alive():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                server.should_exit = True
                thread.join(timeout=2.5)
            finally:
                shutdown_all_workers()
                shutdown_translation_workers()
            return

        import webview
        record_startup("pywebview imported")

        webview.settings['ALLOW_DOWNLOADS'] = True  # save local backups and exported books
        window = webview.create_window(
            title="Engel",
            url=url,
            width=1100,
            height=760,
            min_size=(820, 580),
            background_color=bg_color,
            text_select=True,
        )

        def _on_closed() -> None:
            server.should_exit = True

        window.events.closed += _on_closed
        icon_path = FRONTEND_DIR / "favicon.ico"
        icon_arg = str(icon_path) if icon_path.is_file() else None
        try:
            webview.start(gui="edgechromium", debug=args.debug, icon=icon_arg)
        finally:
            record_startup("WebView2 main loop returned")
            server.should_exit = True
            thread.join(timeout=2.5)
            shutdown_all_workers()
            shutdown_translation_workers()
    except Exception as exc:
        ensure_runtime_dirs()
        tb = traceback.format_exc()
        log_file = USER_DATA_DIR / "startup_error.log"
        log_file.write_text(tb, encoding="utf-8")
        record_startup("startup exception", type(exc).__name__)
        if not args.server_only:
            _show_windows_error(
                "Engel 启动失败",
                f"启动遇到异常，详细日志已写入：\n{log_file}\n\n{tb[-600:]}",
            )
        raise
    finally:
        _release_single_instance_mutex(mutex_handle)


def run_server_only() -> None:
    _ensure_stdio()
    url, _token, server, thread, _bg = start_background_server(port=8765)
    print(f"Engel 本地服务已运行：{url}")
    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=2.5)
    finally:
        shutdown_all_workers()
        shutdown_translation_workers()


if __name__ == "__main__":
    run_desktop()
