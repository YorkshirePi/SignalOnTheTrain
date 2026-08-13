"""Single-file entry point for the packaged SignalOnTheTrain executable.

Runs the FastAPI app in-process with uvicorn and opens the default browser.
This is the PyInstaller --onefile entry point (see ../build_exe.bat); it also
runs fine directly with `python launcher.py` from a source checkout.
"""
from __future__ import annotations

import socket
import threading
import time
import webbrowser

import uvicorn

from app.main import app

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((HOST, port)) != 0


def _find_free_port(start: int) -> int:
    port = start
    while not _port_is_free(port):
        port += 1
    return port


def _open_browser_soon(url: str) -> None:
    time.sleep(1.0)
    webbrowser.open(url)


def main() -> None:
    port = _find_free_port(DEFAULT_PORT)
    url = f"http://{HOST}:{port}"
    threading.Thread(target=_open_browser_soon, args=(url,), daemon=True).start()
    print(f"SignalOnTheTrain running at {url}")
    print("Connect your PC to your phone's hotspot, then keep this window open.")
    print("Close this window to stop the server.")
    uvicorn.run(app, host=HOST, port=port, log_level="info")


if __name__ == "__main__":
    main()
