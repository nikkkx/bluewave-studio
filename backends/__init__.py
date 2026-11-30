"""OS backend router for BlueWave Studio."""

import platform
from typing import Any, Dict


def get_backend():
    """Return the appropriate OS backend instance."""
    system = platform.system().lower()
    if system == "linux":
        from .linux_backend import LinuxBackend
        return LinuxBackend()
    elif system == "windows":
        from .windows_backend import WindowsBackend
        return WindowsBackend()
    elif system == "darwin":
        from .macos_backend import MacOSBackend
        return MacOSBackend()
    else:
        from .linux_backend import LinuxBackend
        return LinuxBackend()


def get_system_info() -> Dict[str, Any]:
    """Return basic OS and runtime capability info."""
    return {
        "os": platform.system(),
        "release": platform.release(),
        "arch": platform.machine(),
        "python": platform.python_version(),
    }
