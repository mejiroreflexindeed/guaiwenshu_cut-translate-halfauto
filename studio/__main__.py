"""`python -m studio` opens the desktop window. `--server` runs only the local service (for development and tests)."""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import traceback

import uvicorn


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def serve(port: int) -> uvicorn.Server:
    from .server import app
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    return uvicorn.Server(config)


def main() -> int:
    parser = argparse.ArgumentParser(prog="studio", description="烤肉工作台")
    parser.add_argument("--server", action="store_true", help="只运行本机服务，不打开窗口")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--browser", action="store_true", help="用系统浏览器打开界面，而不是独立窗口")
    args = parser.parse_args()
    port = args.port or free_port()
    server = serve(port)
    url = f"http://127.0.0.1:{port}/"
    if args.server:
        print(url, flush=True)
        server.run()
        return 0
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if args.browser:
        import webbrowser
        webbrowser.open(url)
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    else:
        from . import shell
        shell.run(url)
    server.should_exit = True
    thread.join(timeout=10)
    return 0


def run() -> int:
    """Started by double-click there is no console: give libraries somewhere to write, and never fail without a word."""
    from . import paths
    logs = paths.app_data() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        stream = open(logs / "console.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    try:
        return main()
    except Exception as exc:  # noqa: BLE001 - the last resort: record it and tell the user in a message box
        with open(logs / "startup.log", "a", encoding="utf-8") as handle:
            handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n{traceback.format_exc()}")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"烤肉工作台没能启动：\n\n{type(exc).__name__}: {exc}\n\n详细记录在：\n{logs / 'startup.log'}", "烤肉工作台", 0x10)
        return 1


if __name__ == "__main__":
    sys.exit(run())
