# BlueWave Studio

BlueWave Studio is a local web interface for Bluetooth audio controls and equalizer settings. It runs a Python server and serves a browser interface. Device and system audio capabilities depend on the selected operating system, installed tools, browser, and audio stack.

## Support matrix

| Platform | Device discovery and controls | Equalizer behavior | Limits visible in this repository |
| --- | --- | --- | --- |
| Linux | `bluetoothctl` plus PulseAudio/PipeWire tools such as `pactl`; battery data may use UPower | PipeWire filter-chain EQ when the required tools and audio setup are available | System-wide EQ needs a working PipeWire/PulseAudio environment and a connected sink. |
| Windows | PowerShell PnP discovery | Writes Equalizer APO configuration when installed; otherwise exports a configuration file | Connect/disconnect and profile switching direct users to Windows settings. Volume and mute methods currently report requested state without applying an OS mixer change. |
| macOS | `system_profiler` discovery; optional `blueutil` connection requests | Saves an EQ settings file; system-wide EQ needs a separate audio tool | The backend reports EQ state/export, not system-wide EQ application. Profile switching is managed by macOS. |
| Browser | Web Audio EQ preview in the app | Applies to the app's browser audio preview | This is a preview path, not system-wide audio processing. Web Bluetooth GATT access requires a supported browser and user permission. |

The application does not provide universal access to every device's battery, codec, profile, or ANC controls. Device firmware and operating system APIs determine which details are available. BLE GATT inspection and command mapping are exploratory and device-specific; inspect commands before sending them.

## Requirements

The Python server uses the standard library in the checked-in application files. Platform integrations depend on system utilities and services listed in the support matrix. The repository has no dependency lock file or automated test suite, and no platform-wide verification claim is made here.

## Run locally

Python 3 is required. On Linux and macOS, inspect `start.sh` and then run it, or launch the server directly:

```sh
./start.sh
# or
python3 app.py
```

On Windows, inspect `start.bat` and then run it, or use:

```bat
python app.py
```

The server binds to `127.0.0.1` by default on port `8765`; `app.py` also accepts a configurable `--host`. Keep it on loopback and do not expose the control server to an untrusted network.

## Before using system controls

- Confirm the detected device and audio backend in the interface.
- Start with a reversible preset and low volume.
- Review permissions and generated configuration before enabling system-wide changes.
- Use the operating system's Bluetooth settings if a backend reports that it cannot perform a control.

## Repository map

- `app.py` — local web server and API
- `backends/` — Linux, macOS, and Windows integrations
- `static/` — browser interface
- `profiles/presets.json` — bundled equalizer presets
- `start.sh`, `start.bat` — launch helpers
