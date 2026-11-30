"""Linux backend using BlueZ (bluetoothctl) and PipeWire/PulseAudio."""

import concurrent.futures
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

EQ_FREQUENCIES = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]


_ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


def _run(cmd: List[str], timeout: int = 5) -> str:
    """Run a command and return stdout, ignoring non-zero exit if needed."""
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return _ANSI_RE.sub("", res.stdout or "").strip()
    except Exception:
        return ""


class LinuxBackend:
    """Manages Bluetooth audio devices and PipeWire system-wide EQ on Linux."""

    def __init__(self) -> None:
        self._eq_proc: Optional[subprocess.Popen] = None
        self._pw_cli_proc: Optional[subprocess.Popen] = None
        self._eq_conf_path: Optional[Path] = None
        self._eq_node_id: Optional[int] = None
        self._eq_target_sink: Optional[str] = None
        self._eq_lock = threading.Lock()
        self._eq_enabled = False
        self._original_sink: Optional[str] = None
        self._last_eq_state: Dict[str, Any] = {
            "enabled": False,
            "preamp": 0.0,
            "bass": 0.0,
            "treble": 0.0,
            "bands": [0.0] * 10,
        }

    def capabilities(self) -> Dict[str, Any]:
        return {
            "os": "linux",
            "bluetooth_cli": bool(shutil.which("bluetoothctl")),
            "audio_server": "pipewire" if shutil.which("pw-cli") else "pulseaudio",
            "system_eq_supported": bool(shutil.which("pipewire") and shutil.which("pactl")),
            "profile_switching": bool(shutil.which("pactl")),
            "eq_active": self._is_eq_running(),
        }

    def _is_eq_running(self) -> bool:
        return self._eq_proc is not None and self._eq_proc.poll() is None

    def list_devices(self) -> List[Dict[str, Any]]:
        """List paired/connected Bluetooth devices with battery and audio profile info."""
        if not shutil.which("bluetoothctl"):
            return []

        raw_devices = _run(["bluetoothctl", "devices"])
        sinks = self._get_pactl_json("sinks")
        cards = self._get_pactl_json("cards")
        default_sink = _run(["pactl", "get-default-sink"])
        upower_batteries = self._get_upower_batteries()

        raw_pairs: List[tuple] = []
        for line in raw_devices.splitlines():
            m = re.match(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.+)$", line.strip())
            if m:
                raw_pairs.append((m.group(1).upper(), m.group(2).strip()))

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            infos = list(pool.map(lambda p: _run(["bluetoothctl", "info", p[0]]), raw_pairs))

        devices: List[Dict[str, Any]] = []
        for (mac, name), info_text in zip(raw_pairs, infos):
            connected = "Connected: yes" in info_text
            paired = "Paired: yes" in info_text
            trusted = "Trusted: yes" in info_text
            icon = self._extract_field(info_text, "Icon") or "audio-headphones"
            is_audio = (
                "Audio Sink" in info_text
                or "Headset" in info_text
                or "Handsfree" in info_text
                or "audio" in icon.lower()
            )
            if not is_audio:
                continue

            battery = self._extract_battery(info_text)
            if battery is None:
                battery = upower_batteries.get(mac)

            mac_underscore = mac.replace(":", "_")
            card = self._find_card_for_mac(cards, mac_underscore)
            sink = self._find_sink_for_mac(sinks, mac_underscore)

            active_profile = card.get("active_profile") if card else None
            profiles = []
            if card and isinstance(card.get("profiles"), dict):
                for p_name, p_data in card["profiles"].items():
                    if p_data.get("available", True) and p_name != "off":
                        profiles.append({
                            "name": p_name,
                            "description": p_data.get("description", p_name),
                            "active": p_name == active_profile,
                        })

            codec = self._infer_codec(active_profile, sink)
            eq_sink = self._find_eq_sink(sinks) if (connected and self._is_eq_running()) else None
            vol_sink = eq_sink or sink
            volume = self._extract_volume(vol_sink)
            muted = bool(vol_sink.get("mute", False)) if vol_sink else False

            devices.append({
                "id": mac,
                "mac": mac,
                "name": name,
                "connected": connected,
                "paired": paired,
                "trusted": trusted,
                "icon": icon,
                "battery": battery,
                "codec": codec,
                "active_profile": active_profile,
                "profiles": profiles,
                "card_name": card.get("name") if card else None,
                "sink_name": sink.get("name") if sink else None,
                "is_default_sink": bool(
                    sink and (
                        sink.get("name") == default_sink
                        or (default_sink == "bluewave_eq_sink" and connected)
                    )
                ),
                "volume": volume,
                "muted": muted,
            })

        # Sort connected devices first
        devices.sort(key=lambda d: (not d["connected"], d["name"].lower()))
        return devices

    def connect_device(self, mac: str) -> Dict[str, Any]:
        out = _run(["bluetoothctl", "connect", mac], timeout=12)
        ok = "Connection successful" in out or "Connected: yes" in _run(["bluetoothctl", "info", mac])
        return {"ok": ok, "message": out or ("Connected" if ok else "Failed to connect")}

    def disconnect_device(self, mac: str) -> Dict[str, Any]:
        out = _run(["bluetoothctl", "disconnect", mac], timeout=8)
        ok = "Successful disconnected" in out or "Connected: no" in _run(["bluetoothctl", "info", mac])
        return {"ok": ok, "message": out or ("Disconnected" if ok else "Failed to disconnect")}

    def set_profile(self, card_name: str, profile: str) -> Dict[str, Any]:
        if not card_name:
            return {"ok": False, "message": "No PulseAudio/PipeWire card found for device"}
        res = subprocess.run(
            ["pactl", "set-card-profile", card_name, profile],
            capture_output=True,
            text=True,
            check=False,
        )
        ok = res.returncode == 0
        return {
            "ok": ok,
            "message": "Profile updated" if ok else (res.stderr.strip() or "Failed to set profile"),
        }

    def set_volume(self, sink_name: str, volume_pct: int) -> Dict[str, Any]:
        if self._is_eq_running():
            target = "bluewave_eq_sink"
            if sink_name:
                _run(["pactl", "set-sink-volume", sink_name, "100%"])
                _run(["pactl", "set-sink-mute", sink_name, "0"])
        else:
            target = sink_name or "@DEFAULT_SINK@"
        pct = max(0, min(150, int(volume_pct)))
        res = subprocess.run(
            ["pactl", "set-sink-volume", target, f"{pct}%"],
            capture_output=True,
            text=True,
            check=False,
        )
        return {"ok": res.returncode == 0, "volume": pct}

    def set_mute(self, sink_name: str, muted: bool) -> Dict[str, Any]:
        target = "bluewave_eq_sink" if self._is_eq_running() else (sink_name or "@DEFAULT_SINK@")
        val = "1" if muted else "0"
        res = subprocess.run(
            ["pactl", "set-sink-mute", target, val],
            capture_output=True,
            text=True,
            check=False,
        )
        return {"ok": res.returncode == 0, "muted": muted}

    def apply_eq(
        self,
        enabled: bool,
        bands: List[float],
        preamp: float = 0.0,
        bass: float = 0.0,
        treble: float = 0.0,
        target_sink: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply or disable the system-wide PipeWire filter-chain EQ."""
        with self._eq_lock:
            self._last_eq_state = {
                "enabled": enabled,
                "preamp": float(preamp),
                "bass": float(bass),
                "treble": float(treble),
                "bands": [float(b) for b in bands[:10]],
            }
            if not enabled:
                self._stop_eq_locked()
                return {"ok": True, "enabled": False, "message": "System-wide EQ bypassed"}

            if not shutil.which("pipewire"):
                return {"ok": False, "enabled": False, "message": "PipeWire binary not found"}

            # Find target Bluetooth sink
            bt_sink = target_sink
            if not bt_sink or bt_sink == "bluewave_eq_sink":
                devices = self.list_devices()
                connected = [d for d in devices if d["connected"] and d.get("sink_name")]
                if connected:
                    bt_sink = connected[0]["sink_name"]
                else:
                    current_default = _run(["pactl", "get-default-sink"])
                    if current_default and current_default != "bluewave_eq_sink":
                        bt_sink = current_default

            if not bt_sink:
                return {"ok": False, "enabled": False, "message": "No active audio sink found"}

            if not self._original_sink:
                cur = _run(["pactl", "get-default-sink"])
                if cur and cur != "bluewave_eq_sink":
                    self._original_sink = cur
                else:
                    self._original_sink = bt_sink

            # Fast live update if filter-chain is already running for the same target sink!
            if self._is_eq_running() and self._eq_target_sink == bt_sink:
                node_id = self._get_eq_node_id()
                if node_id is not None and self._update_live_eq_params(node_id, bands, preamp, bass, treble):
                    self._ensure_eq_routing()
                    self._eq_enabled = True
                    return {
                        "ok": True,
                        "enabled": True,
                        "target_sink": bt_sink,
                        "live_update": True,
                        "message": f"Live EQ updated -> {bt_sink}",
                    }

            # Start (or restart if target sink changed) filter-chain
            self._stop_eq_locked(restore_sink=False)
            conf_text = self._build_pipewire_eq_conf(bands, preamp, bass, treble, bt_sink)
            fd, path_str = tempfile.mkstemp(prefix="bluewave-eq-", suffix=".conf")
            os.close(fd)
            conf_path = Path(path_str)
            conf_path.write_text(conf_text, encoding="utf-8")
            self._eq_conf_path = conf_path

            self._eq_proc = subprocess.Popen(
                ["pipewire", "-c", str(conf_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )

            # Wait briefly for bluewave_eq_sink to register in PipeWire
            sink_ready = False
            for _ in range(25):
                if self._eq_proc.poll() is not None:
                    break
                sinks_out = _run(["pactl", "list", "short", "sinks"])
                if "bluewave_eq_sink" in sinks_out:
                    sink_ready = True
                    break
                time.sleep(0.1)

            if not sink_ready:
                err = ""
                if self._eq_proc.poll() is not None and self._eq_proc.stderr:
                    err = self._eq_proc.stderr.read().strip()
                self._stop_eq_locked(restore_sink=True)
                return {
                    "ok": False,
                    "enabled": False,
                    "message": f"PipeWire EQ failed to start: {err or 'timeout'}",
                }

            self._eq_target_sink = bt_sink
            self._eq_node_id = self._get_eq_node_id()
            # Keep underlying BT hardware sink at 100% so laptop volume keys on bluewave_eq_sink reach full max volume
            prev_vol = self._extract_volume(self._find_sink_for_name(self._get_pactl_json("sinks"), bt_sink))
            _run(["pactl", "set-sink-volume", bt_sink, "100%"])
            _run(["pactl", "set-sink-mute", bt_sink, "0"])
            _run(["pactl", "set-sink-volume", "bluewave_eq_sink", f"{prev_vol}%"])
            _run(["pactl", "set-sink-mute", "bluewave_eq_sink", "0"])
            self._ensure_eq_routing()

            self._eq_enabled = True
            return {
                "ok": True,
                "enabled": True,
                "target_sink": bt_sink,
                "message": f"System-wide 10-band EQ active -> {bt_sink}",
            }

    def set_latency_mode(self, mode: str) -> Dict[str, Any]:
        """Tune PipeWire clock quantum for Gaming (low latency) vs Normal/Music."""
        if not shutil.which("pw-metadata"):
            return {"ok": False, "message": "pw-metadata not available"}
        if mode == "gaming":
            # 256 samples @ 48kHz (~5.3ms internal quantum)
            _run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "256"])
            return {"ok": True, "mode": "gaming", "quantum": 256, "message": "Low-latency PipeWire quantum (256) active"}
        else:
            # Reset to default adaptive quantum
            _run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"])
            return {"ok": True, "mode": mode, "quantum": 0, "message": "Adaptive PipeWire quantum restored"}

    def shutdown(self) -> None:
        """Cleanly terminate the PipeWire EQ process and restore the default sink."""
        with self._eq_lock:
            self._stop_eq_locked(restore_sink=True)

    def _stop_eq_locked(self, restore_sink: bool = True) -> None:
        if restore_sink and self._original_sink:
            _run(["pactl", "set-default-sink", self._original_sink])
            inputs_out = _run(["pactl", "list", "short", "sink-inputs"])
            for line in inputs_out.splitlines():
                parts = line.split()
                if parts and parts[0].isdigit():
                    _run(["pactl", "move-sink-input", parts[0], self._original_sink])
        if self._pw_cli_proc is not None:
            if self._pw_cli_proc.poll() is None:
                self._pw_cli_proc.terminate()
                try:
                    self._pw_cli_proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._pw_cli_proc.kill()
            self._pw_cli_proc = None
        if self._eq_proc is not None:
            if self._eq_proc.poll() is None:
                self._eq_proc.terminate()
                try:
                    self._eq_proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._eq_proc.kill()
            self._eq_proc = None
        if self._eq_conf_path and self._eq_conf_path.exists():
            try:
                self._eq_conf_path.unlink()
            except OSError:
                pass
            self._eq_conf_path = None
        self._eq_node_id = None
        self._eq_target_sink = None
        self._eq_enabled = False

    def _ensure_eq_routing(self) -> None:
        """Ensure bluewave_eq_sink is default and all app streams (except bluewave_eq_playback) route through it."""
        sinks = self._get_pactl_json("sinks")
        eq_sink = next((s for s in sinks if s.get("name") == "bluewave_eq_sink"), None)
        if not eq_sink:
            return
        eq_idx = eq_sink.get("index")
        if _run(["pactl", "get-default-sink"]) != "bluewave_eq_sink":
            _run(["pactl", "set-default-sink", "bluewave_eq_sink"])

        for si in self._get_pactl_json("sink-inputs"):
            props = si.get("properties", {})
            node_name = props.get("node.name", "")
            if node_name == "bluewave_eq_playback":
                continue
            if si.get("sink") != eq_idx and si.get("index") is not None:
                _run(["pactl", "move-sink-input", str(si["index"]), "bluewave_eq_sink"])

    def _get_eq_node_id(self) -> Optional[int]:
        if self._eq_node_id is not None:
            return self._eq_node_id
        out = _run(["pw-dump", "Node"])
        if not out:
            return None
        try:
            nodes = json.loads(out)
        except json.JSONDecodeError:
            return None
        for n in nodes:
            props = n.get("info", {}).get("props", {})
            if props.get("node.name") == "bluewave_eq_sink":
                self._eq_node_id = int(n["id"])
                return self._eq_node_id
        return None

    def _update_live_eq_params(
        self,
        node_id: int,
        bands: List[float],
        preamp: float,
        bass: float,
        treble: float,
    ) -> bool:
        if not shutil.which("pw-cli"):
            return False
        padded = (list(bands) + [0.0] * 10)[:10]
        bass_gain = max(-15.0, min(15.0, float(bass)))
        treble_gain = max(-15.0, min(15.0, float(treble)))
        preamp_lin = 10.0 ** (max(-12.0, min(12.0, float(preamp))) / 20.0)

        parts: List[str] = []

        def add_biquad(name: str, coeffs: tuple, gain_db: float, scale: float = 1.0) -> None:
            b0, b1, b2, a0, a1, a2 = coeffs
            parts.append(
                f'"{name}:Gain" {gain_db:.2f} '
                f'"{name}:b0" {b0 * scale:.8f} '
                f'"{name}:b1" {b1 * scale:.8f} '
                f'"{name}:b2" {b2 * scale:.8f} '
                f'"{name}:a0" {a0:.8f} '
                f'"{name}:a1" {a1:.8f} '
                f'"{name}:a2" {a2:.8f}'
            )

        add_biquad("eq_bass", self._lowshelf_coeffs(90.0, 0.707, bass_gain), bass_gain, scale=preamp_lin)
        for idx, (freq, gain) in enumerate(zip(EQ_FREQUENCIES, padded)):
            clamped = max(-15.0, min(15.0, float(gain)))
            add_biquad(f"eq_b{idx}", self._peaking_coeffs(float(freq), 1.41, clamped), clamped)
        add_biquad("eq_treble", self._highshelf_coeffs(10000.0, 0.707, treble_gain), treble_gain)

        pod_str = "{ params = [ " + " ".join(parts) + " ] }"
        res = subprocess.run(
            ["pw-cli", "set-param", str(node_id), "Props", pod_str],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            self._eq_node_id = None
            return False
        return True

    @staticmethod
    def _peaking_coeffs(freq: float, q: float, gain_db: float, fs: float = 48000.0) -> tuple:
        if abs(gain_db) < 1e-4:
            return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * freq / fs
        cos_w0 = math.cos(w0)
        alpha = math.sin(w0) / (2.0 * q)
        b0 = 1.0 + alpha * A
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * A
        a0 = 1.0 + alpha / A
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / A
        return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)

    @staticmethod
    def _lowshelf_coeffs(freq: float, q: float, gain_db: float, fs: float = 48000.0) -> tuple:
        if abs(gain_db) < 1e-4:
            return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * freq / fs
        cos_w0 = math.cos(w0)
        sin_w0 = math.sin(w0)
        alpha = sin_w0 / (2.0 * q)
        sq = 2.0 * math.sqrt(A) * alpha
        b0 = A * ((A + 1.0) - (A - 1.0) * cos_w0 + sq)
        b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cos_w0)
        b2 = A * ((A + 1.0) - (A - 1.0) * cos_w0 - sq)
        a0 = (A + 1.0) + (A - 1.0) * cos_w0 + sq
        a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cos_w0)
        a2 = (A + 1.0) + (A - 1.0) * cos_w0 - sq
        return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)

    @staticmethod
    def _highshelf_coeffs(freq: float, q: float, gain_db: float, fs: float = 48000.0) -> tuple:
        if abs(gain_db) < 1e-4:
            return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * freq / fs
        cos_w0 = math.cos(w0)
        sin_w0 = math.sin(w0)
        alpha = sin_w0 / (2.0 * q)
        sq = 2.0 * math.sqrt(A) * alpha
        b0 = A * ((A + 1.0) + (A - 1.0) * cos_w0 + sq)
        b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cos_w0)
        b2 = A * ((A + 1.0) + (A - 1.0) * cos_w0 - sq)
        a0 = (A + 1.0) - (A - 1.0) * cos_w0 + sq
        a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cos_w0)
        a2 = (A + 1.0) - (A - 1.0) * cos_w0 - sq
        return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)

    def _build_pipewire_eq_conf(
        self,
        bands: List[float],
        preamp: float,
        bass: float,
        treble: float,
        target_sink: str,
    ) -> str:
        padded = (list(bands) + [0.0] * 10)[:10]
        nodes = []
        links = []

        # Preamp / Bass low-shelf (combine preamp into first shelf + bands)
        # PipeWire bq_lowshelf at 90Hz
        bass_gain = max(-15.0, min(15.0, float(bass) + float(preamp) * 0.5))
        nodes.append(
            f'                    {{ type = builtin label = bq_lowshelf name = eq_bass control = {{ "Freq" = 90.0 "Q" = 0.707 "Gain" = {bass_gain:.2f} }} }}'
        )
        prev_node = "eq_bass"

        for idx, (freq, gain) in enumerate(zip(EQ_FREQUENCIES, padded)):
            node_name = f"eq_b{idx}"
            clamped = max(-15.0, min(15.0, float(gain)))
            nodes.append(
                f'                    {{ type = builtin label = bq_peaking name = {node_name} control = {{ "Freq" = {float(freq):.1f} "Q" = 1.41 "Gain" = {clamped:.2f} }} }}'
            )
            links.append(f'                    {{ output = "{prev_node}:Out" input = "{node_name}:In" }}')
            prev_node = node_name

        treble_gain = max(-15.0, min(15.0, float(treble) + float(preamp) * 0.5))
        nodes.append(
            f'                    {{ type = builtin label = bq_highshelf name = eq_treble control = {{ "Freq" = 10000.0 "Q" = 0.707 "Gain" = {treble_gain:.2f} }} }}'
        )
        links.append(f'                    {{ output = "{prev_node}:Out" input = "eq_treble:In" }}')

        nodes_str = "\n".join(nodes)
        links_str = "\n".join(links)

        return f"""context.properties = {{
    log.level = 0
}}

context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}

context.modules = [
    {{ name = libpipewire-module-rt
        args = {{ nice.level = -11 }}
        flags = [ ifexists nofail ]
    }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "BlueWave EQ Output"
            media.name       = "BlueWave EQ Output"
            filter.graph = {{
                nodes = [
{nodes_str}
                ]
                links = [
{links_str}
                ]
            }}
            audio.channels = 2
            audio.position = [ FL FR ]
            capture.props = {{
                node.name      = "bluewave_eq_sink"
                media.class    = Audio/Sink
            }}
            playback.props = {{
                node.name      = "bluewave_eq_playback"
                target.object  = "{target_sink}"
                node.passive   = true
            }}
        }}
    }}
]
"""

    @staticmethod
    def _get_pactl_json(kind: str) -> List[Dict[str, Any]]:
        out = _run(["pactl", "-f", "json", "list", kind])
        if not out:
            return []
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return []

    @staticmethod
    def _get_upower_batteries() -> Dict[str, int]:
        out = _run(["upower", "-d"])
        batteries: Dict[str, int] = {}
        current_mac: Optional[str] = None
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("serial:"):
                val = s.split(":", 1)[1].strip().upper()
                if re.match(r"^[0-9A-F:]{17}$", val):
                    current_mac = val
            elif s.startswith("percentage:") and current_mac:
                m = re.search(r"(\d+)%", s)
                if m:
                    batteries[current_mac] = int(m.group(1))
                    current_mac = None
        return batteries

    @staticmethod
    def _extract_field(text: str, field: str) -> Optional[str]:
        m = re.search(rf"^\s*{re.escape(field)}:\s*(.+)$", text, re.MULTILINE)
        return m.group(1).strip() if m else None

    @staticmethod
    def _extract_battery(text: str) -> Optional[int]:
        m = re.search(r"Battery Percentage:\s*0x[0-9a-fA-F]+\s*\((\d+)\)", text)
        if m:
            return int(m.group(1))
        m2 = re.search(r"Battery Percentage:\s*(\d+)", text)
        return int(m2.group(1)) if m2 else None

    @staticmethod
    def _find_card_for_mac(cards: List[Dict[str, Any]], mac_under: str) -> Optional[Dict[str, Any]]:
        for c in cards:
            if mac_under in (c.get("name") or "").upper():
                return c
        return None

    @staticmethod
    def _find_sink_for_mac(sinks: List[Dict[str, Any]], mac_under: str) -> Optional[Dict[str, Any]]:
        for s in sinks:
            if mac_under in (s.get("name") or "").upper():
                return s
        return None

    @staticmethod
    def _find_sink_for_name(sinks: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
        for s in sinks:
            if s.get("name") == name:
                return s
        return None

    @staticmethod
    def _find_eq_sink(sinks: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for s in sinks:
            if s.get("name") == "bluewave_eq_sink":
                return s
        return None

    @staticmethod
    def _infer_codec(active_profile: Optional[str], sink: Optional[Dict[str, Any]]) -> str:
        src = (active_profile or "") + " " + json.dumps((sink or {}).get("properties", {}))
        low = src.lower()
        for codec in ("ldac", "aptx_hd", "aptx-hd", "aptx", "aac", "sbc_xq", "sbc-xq", "sbc", "msbc", "cvsd"):
            if codec in low:
                return codec.upper().replace("_", "-")
        return "A2DP" if "a2dp" in low else ("HFP" if "headset" in low else "BT")

    @staticmethod
    def _extract_volume(sink: Optional[Dict[str, Any]]) -> int:
        if not sink or not isinstance(sink.get("volume"), dict):
            return 100
        for ch_data in sink["volume"].values():
            pct_str = ch_data.get("value_percent", "")
            m = re.search(r"(\d+)%", pct_str)
            if m:
                return int(m.group(1))
        return 100
