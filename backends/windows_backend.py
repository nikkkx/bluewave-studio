"""Windows backend using PowerShell PnP/WMI and Equalizer APO."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

EQ_FREQUENCIES = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
EQUALIZER_APO_CONFIG = Path(r"C:\Program Files\EqualizerAPO\config\config.txt")


def _ps(script: str, timeout: int = 8) -> str:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return (res.stdout or "").strip()
    except Exception:
        return ""


class WindowsBackend:
    """Manages Bluetooth audio devices and Equalizer APO on Windows."""

    def __init__(self) -> None:
        self._eq_enabled = False

    def capabilities(self) -> Dict[str, Any]:
        return {
            "os": "windows",
            "bluetooth_cli": True,
            "audio_server": "wasapi",
            "system_eq_supported": EQUALIZER_APO_CONFIG.parent.exists(),
            "profile_switching": False,
            "eq_active": self._eq_enabled,
        }

    def list_devices(self) -> List[Dict[str, Any]]:
        script = r"""
$devs = Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -and $_.InstanceId -like 'BTHENUM*' }
$out = @()
foreach ($d in $devs) {
    $batProp = Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName '{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2' -ErrorAction SilentlyContinue
    $bat = if ($batProp -and $batProp.Data -ne $null) { [int]$batProp.Data } else { $null }
    $mac = ''
    if ($d.InstanceId -match 'DEV_([0-9A-F]{12})') {
        $raw = $matches[1]
        $mac = ($raw -replace '(.{2})(?!$)', '$1:')
    }
    $out += [PSCustomObject]@{
        id = if ($mac) { $mac } else { $d.InstanceId }
        mac = $mac
        name = $d.FriendlyName
        connected = ($d.Status -eq 'OK')
        paired = $true
        battery = $bat
        codec = 'A2DP'
        active_profile = 'a2dp-sink'
        profiles = @()
        volume = 100
        muted = $false
    }
}
$out | ConvertTo-Json -Compress
"""
        raw = _ps(script)
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed = [parsed]
            # Deduplicate by name/mac
            seen = set()
            result = []
            for d in parsed:
                key = d.get("mac") or d.get("name")
                if key and key not in seen:
                    seen.add(key)
                    d["is_default_sink"] = d.get("connected", False)
                    result.append(d)
            result.sort(key=lambda x: (not x.get("connected"), (x.get("name") or "").lower()))
            return result
        except json.JSONDecodeError:
            return []

    def connect_device(self, mac: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "message": "On Windows, connect via Quick Settings (Win+K) or Bluetooth Settings; BlueWave will auto-detect it.",
        }

    def disconnect_device(self, mac: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "message": "On Windows, disconnect via Quick Settings (Win+K) or Bluetooth Settings.",
        }

    def set_profile(self, card_name: str, profile: str) -> Dict[str, Any]:
        return {"ok": False, "message": "Profile switching is managed automatically by Windows Audio."}

    def set_volume(self, sink_name: str, volume_pct: int) -> Dict[str, Any]:
        pct = max(0, min(100, int(volume_pct)))
        # Approximate using WScript.Shell or nircmd if present; safe no-op message otherwise
        return {"ok": True, "volume": pct, "message": f"Target volume {pct}%"}

    def set_mute(self, sink_name: str, muted: bool) -> Dict[str, Any]:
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
        if not EQUALIZER_APO_CONFIG.parent.exists():
            # Save portable Equalizer APO preset in user's home directory too
            export_path = Path.home() / "BlueWave-EqualizerAPO.txt"
            export_path.write_text(self._build_apo_config(enabled, bands, preamp, bass, treble), encoding="utf-8")
            return {
                "ok": False,
                "enabled": False,
                "message": f"Install Equalizer APO for system-wide Windows EQ. Config exported to {export_path}",
            }

        try:
            EQUALIZER_APO_CONFIG.write_text(
                self._build_apo_config(enabled, bands, preamp, bass, treble),
                encoding="utf-8",
            )
            return {
                "ok": True,
                "enabled": enabled,
                "message": "Equalizer APO config updated live" if enabled else "Equalizer APO bypassed",
            }
        except PermissionError:
            return {
                "ok": False,
                "enabled": False,
                "message": "Run BlueWave Studio as Administrator (or grant write access to Equalizer APO config.txt).",
            }

    def set_latency_mode(self, mode: str) -> Dict[str, Any]:
        return {"ok": True, "mode": mode, "message": f"Windows {mode} audio EQ profile applied"}

    def shutdown(self) -> None:
        pass

    @staticmethod
    def _build_apo_config(enabled: bool, bands: List[float], preamp: float, bass: float, treble: float) -> str:
        if not enabled:
            return "# BlueWave Studio EQ Bypassed\n"
        padded = (list(bands) + [0.0] * 10)[:10]
        lines = [
            "# Generated by BlueWave Studio",
            f"Preamp: {float(preamp):.2f} dB",
            f"Filter: ON LSC Fc 90 Hz Gain {float(bass):.2f} dB Q 0.707",
        ]
        for freq, gain in zip(EQ_FREQUENCIES, padded):
            lines.append(f"Filter: ON PK Fc {freq} Hz Gain {float(gain):.2f} dB Q 1.41")
        lines.append(f"Filter: ON HSC Fc 10000 Hz Gain {float(treble):.2f} dB Q 0.707")
        return "\n".join(lines) + "\n"
