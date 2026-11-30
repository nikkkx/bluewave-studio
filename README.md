# BlueWave Studio — Universal Bluetooth Audio Companion

A zero-dependency, cross-platform (Linux, Windows, macOS) companion app for **any** Bluetooth headphone, earbud, or speaker (boAt Rockerz 512 ANC, Sony, JBL, Soundcore, Noise, OnePlus, etc.).

## Features
- **Universal Device Detection**: Lists paired & connected Bluetooth audio devices, battery %, active codec (AAC/SBC/aptX/LDAC), volume, and A2DP/HFP profile switching.
- **10-Band System-Wide Equalizer & Sound Maintenance**:
  - **Linux**: Uses PipeWire `filter-chain` (`bq_lowshelf` + 10× `bq_peaking` + `bq_highshelf`) to apply EQ system-wide to your Bluetooth sink.
  - **Windows**: Writes live Equalizer APO `config.txt` (or exports a portable config).
  - **macOS / All Browsers**: Built-in Web Audio API real-time EQ preview & test bench.
- **Presets & Modes**: Built-in `boAt Signature`, `Basshead`, `BEAST™ Gaming` (low-latency PipeWire quantum + footstep EQ), `Vocal / Podcast`, `Rock`, `Pop`, `Cinema`, `Flat`, plus custom saved presets.
- **Universal BLE GATT Explorer & Mode Mapper**: Connect via Web Bluetooth (Chrome/Edge/Brave) to inspect GATT services/characteristics and bind hex commands to ANC / Ambient / Normal / Gaming buttons for any brand.

## Quick Start

### Linux / macOS
```bash
chmod +x start.sh
./start.sh
```
Or:
```bash
python3 app.py
```

### Windows
Double-click `start.bat` or run:
```bat
python app.py
```

Then open `http://127.0.0.1:8765` in your browser (auto-opens by default).
