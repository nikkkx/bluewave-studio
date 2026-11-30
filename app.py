#!/usr/bin/env python3
"""BlueWave Studio — Universal Cross-Platform Bluetooth Audio Companion."""

import argparse
import json
import mimetypes
import signal
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlparse

from backends import get_backend, get_system_info

ROOT_DIR = Path(__file__).resolve().parent
STATIC_DIR = ROOT_DIR / "static"
PRESETS_FILE = ROOT_DIR / "profiles" / "presets.json"
USER_CONFIG_DIR = Path.home() / ".config" / "bluewave-studio"
USER_CONFIG_FILE = USER_CONFIG_DIR / "user_config.json"


def load_presets() -> Dict[str, Any]:
    with open(PRESETS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def load_user_config() -> Dict[str, Any]:
    if USER_CONFIG_FILE.exists():
        try:
            with open(USER_CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "custom_presets": {},
        "ble_mappings": {},
        "last_eq": {
            "enabled": False,
            "preset": "boat_signature",
            "preamp": 0.0,
            "bass": 0.0,
            "treble": 0.0,
            "bands": [0.0] * 10,
        },
    }


def save_user_config(cfg: Dict[str, Any]) -> None:
    USER_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(USER_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


class AppState:
    def __init__(self) -> None:
        self.backend = get_backend()
        self.presets = load_presets()
        self.user_config = load_user_config()
        self.lock = threading.Lock()
        self._save_timer: Any = None

    def schedule_config_save(self) -> None:
        with self.lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
            snapshot = json.loads(json.dumps(self.user_config))
            self._save_timer = threading.Timer(1.0, lambda: save_user_config(snapshot))
            self._save_timer.daemon = True
            self._save_timer.start()


class BlueWaveHandler(BaseHTTPRequestHandler):
    state: AppState  # attached on server class

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console clean; only log errors
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(format, *args)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json({"ok": True, "app": "BlueWave Studio"})
            return

        if path == "/api/status":
            devices = self.server.state.backend.list_devices()
            self._send_json({
                "system": get_system_info(),
                "capabilities": self.server.state.backend.capabilities(),
                "devices": devices,
                "presets": self.server.state.presets,
                "user_config": self.server.state.user_config,
            })
            return

        if path == "/api/devices":
            self._send_json({"devices": self.server.state.backend.list_devices()})
            return

        if path == "/favicon.ico":
            icon = ROOT_DIR / "assets" / "bluewave-studio.svg"
            if icon.is_file():
                content = icon.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

        # Serve static files
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return

        mime, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()
        backend = self.server.state.backend

        if path == "/api/devices/connect":
            mac = body.get("mac", "")
            self._send_json(backend.connect_device(mac))
            return

        if path == "/api/devices/disconnect":
            mac = body.get("mac", "")
            self._send_json(backend.disconnect_device(mac))
            return

        if path == "/api/devices/profile":
            card_name = body.get("card_name", "")
            profile = body.get("profile", "")
            self._send_json(backend.set_profile(card_name, profile))
            return

        if path == "/api/audio/volume":
            sink_name = body.get("sink_name", "")
            volume = int(body.get("volume", 100))
            self._send_json(backend.set_volume(sink_name, volume))
            return

        if path == "/api/audio/mute":
            sink_name = body.get("sink_name", "")
            muted = bool(body.get("muted", False))
            self._send_json(backend.set_mute(sink_name, muted))
            return

        if path == "/api/eq/apply":
            enabled = bool(body.get("enabled", False))
            bands = body.get("bands", [0.0] * 10)
            preamp = float(body.get("preamp", 0.0))
            bass = float(body.get("bass", 0.0))
            treble = float(body.get("treble", 0.0))
            target_sink = body.get("target_sink")

            res = backend.apply_eq(
                enabled=enabled,
                bands=bands,
                preamp=preamp,
                bass=bass,
                treble=treble,
                target_sink=target_sink,
            )
            with self.server.state.lock:
                self.server.state.user_config["last_eq"] = {
                    "enabled": enabled,
                    "preset": body.get("preset", "custom"),
                    "preamp": preamp,
                    "bass": bass,
                    "treble": treble,
                    "bands": bands,
                }
            self.server.state.schedule_config_save()
            self._send_json(res)
            return

        if path == "/api/mode/latency":
            mode = body.get("mode", "normal")
            self._send_json(backend.set_latency_mode(mode))
            return

        if path == "/api/config/save":
            with self.server.state.lock:
                if "custom_presets" in body and isinstance(body["custom_presets"], dict):
                    self.server.state.user_config["custom_presets"] = body["custom_presets"]
                if "ble_mappings" in body and isinstance(body["ble_mappings"], dict):
                    self.server.state.user_config["ble_mappings"] = body["ble_mappings"]
                save_user_config(self.server.state.user_config)
            self._send_json({"ok": True, "user_config": self.server.state.user_config})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown API endpoint")


def main() -> None:
    parser = argparse.ArgumentParser(description="BlueWave Studio — Universal Bluetooth Audio Companion")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args()

    state = AppState()
    server = ThreadingHTTPServer((args.host, args.port), BlueWaveHandler)
    server.state = state  # type: ignore[attr-defined]

    url = f"http://{args.host}:{args.port}"
    print(f"BlueWave Studio running at {url}")
    print("Press Ctrl+C to stop (restores default audio sink cleanly).")

    def handle_sig(*_args: Any) -> None:
        print("\nShutting down BlueWave Studio...")
        state.backend.shutdown()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    finally:
        state.backend.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
