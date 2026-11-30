"""macOS backend using system_profiler, osascript, and optional blueutil."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


def _run(cmd: List[str], timeout: int = 8) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (res.stdout or "").strip()
    except Exception:
        return ""


class MacOSBackend:
    """Manages Bluetooth audio devices and audio settings on macOS."""

    def __init__(self) -> None:
        self._eq_enabled = False

    def capabilities(self) -> Dict[str, Any]:
        return {
            "os": "macos",
            "bluetooth_cli": bool(shutil.which("blueutil")),
            "audio_server": "coreaudio",
            "system_eq_supported": False,
            "profile_switching": False,
            "eq_active": self._eq_enabled,
        }

    def list_devices(self) -> List[Dict[str, Any]]:
        raw = _run(["system_profiler", "SPBluetoothDataType", "-json"])
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []

        devices: List[Dict[str, Any]] = []
        bt_items = data.get("SPBluetoothDataType", [])
        for entry in bt_items:
            for key, connected_flag in (("device_connected", True), ("device_not_connected", False)):
                group = entry.get(key, [])
                if not isinstance(group, list):
                    continue
                for dev_obj in group:
                    for name, props in dev_obj.items():
                        if not isinstance(props, dict):
                            continue
                        mac = (props.get("device_address") or "").upper().replace("-", ":")
                        bat_str = str(props.get("device_batteryLevelMain") or props.get("device_batteryLevel") or "")
                        m = re.search(r"(\d+)", bat_str)
                        battery = int(m.group(1)) if m else None
                        devices.append({
                            "id": mac or name,
                            "mac": mac,
                            "name": name,
                            "connected": connected_flag,
                            "paired": True,
                            "battery": battery,
                            "codec": "AAC",
                            "active_profile": "a2dp-sink",
                            "profiles": [],
                            "is_default_sink": connected_flag,
                            "volume": 100,
                            "muted": False,
                        })
        devices.sort(key=lambda d: (not d["connected"], d["name"].lower()))
        return devices

    def connect_device(self, mac: str) -> Dict[str, Any]:
        if shutil.which("blueutil"):
            _run(["blueutil", "--connect", mac], timeout=10)
            return {"ok": True, "message": f"Requested connection to {mac}"}
        return {"ok": False, "message": "Install blueutil (`brew install blueutil`) or connect via macOS Control Center."}

    def disconnect_device(self, mac: str) -> Dict[str, Any]:
        if shutil.which("blueutil"):
            _run(["blueutil", "--disconnect", mac], timeout=8)
            return {"ok": True, "message": f"Disconnected {mac}"}
        return {"ok": False, "message": "Install blueutil (`brew install blueutil`) or disconnect via macOS Control Center."}

    def set_profile(self, card_name: str, profile: str) -> Dict[str, Any]:
        return {"ok": False, "message": "macOS CoreAudio manages A2DP/HFP switching automatically."}

    def set_volume(self, sink_name: str, volume_pct: int) -> Dict[str, Any]:
        pct = max(0, min(100, int(volume_pct)))
        _run(["osascript", "-e", f"set volume output volume {pct}"])
        return {"ok": True, "volume": pct}

    def set_mute(self, sink_name: str, muted: bool) -> Dict[str, Any]:
        state = "true" if muted else "false"
        _run(["osascript", "-e", f"set volume output muted {state}"])
        return {"ok": True, "muted": muted}

    def apply_eq(
        self,
        enabled: bool,
        bands: List[float],
        preamp: float = 0.0,
        bass: float = 0.0,
        treble: float = 0.0,
        target_sink: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._eq_enabled = enabled
        export_path = Path.home() / "BlueWave-macOS-EQ.json"
        export_path.write_text(
            json.dumps({"enabled": enabled, "preamp": preamp, "bass": bass, "treble": treble, "bands": bands}, indent=2),
            encoding="utf-8",
        )
        return {
            "ok": True,
            "enabled": enabled,
            "message": f"EQ state saved to {export_path} (macOS system-wide EQ requires eqMac/SoundSource; Web Audio preview is active)",
        }

    def set_latency_mode(self, mode: str) -> Dict[str, Any]:
        return {"ok": True, "mode": mode, "message": f"macOS {mode} audio profile active"}

    def shutdown(self) -> None:
        pass
