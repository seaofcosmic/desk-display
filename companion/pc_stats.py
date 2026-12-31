"""Computer readings for the Desk Display's System app: CPU, memory, disk, temperatures.

CPU, memory and disk work everywhere. Temperatures depend on the computer:
    Windows  CPU and graphics temperature if LibreHardwareMonitor (free) is running;
             graphics temperature from NVIDIA cards without it.
    Mac      not available. macOS does not give temperatures to ordinary apps.

Kept light: the NVIDIA temperature is read straight from the driver's library (no extra programs
started), and PowerShell is only started to ask LibreHardwareMonitor while it is actually running.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from typing import Optional

try:
    import psutil
except ImportError:          # the System app then shows "--"
    psutil = None

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _run(cmd, timeout=8.0) -> Optional[str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def _sane(value) -> Optional[int]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return int(round(v)) if 1 <= v <= 125 else None


def pick_temps(sensors) -> tuple:
    """From LibreHardwareMonitor's temperature sensors -> (cpu, graphics)."""
    if isinstance(sensors, dict):
        sensors = [sensors]
    cpu = gpu = None
    cpu_all, gpu_all = [], []
    for s in sensors or []:
        name, parent, value = str(s.get("Name", "")), str(s.get("Parent", "")).lower(), _sane(s.get("Value"))
        if value is None:
            continue
        if "cpu" in parent:
            cpu_all.append(value)
            if name in ("CPU Package", "Core (Tctl/Tdie)", "Core Average") and cpu is None:
                cpu = value
        elif "gpu" in parent:
            gpu_all.append(value)
            if name == "GPU Core" and gpu is None:
                gpu = value
    return (cpu if cpu is not None else (max(cpu_all) if cpu_all else None),
            gpu if gpu is not None else (max(gpu_all) if gpu_all else None))


# Hardware monitor program -> the WMI namespace it fills in.
MONITORS = {"librehardwaremonitor.exe": "root/LibreHardwareMonitor",
            "openhardwaremonitor.exe": "root/OpenHardwareMonitor"}


def _running_monitor() -> Optional[str]:
    """The namespace of a hardware monitor that is running now, or None. Cheap: no programs started.
    Raises if the process list can't be read this time; the caller keeps what it knew."""
    for p in psutil.process_iter(["name"]):
        ns = MONITORS.get((p.info.get("name") or "").lower())
        if ns:
            return ns
    return None


def _hardware_monitor(namespace: str) -> tuple:
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                f"Get-CimInstance -Namespace {namespace} -ClassName Sensor -ErrorAction Stop | "
                "Where-Object SensorType -eq 'Temperature' | Select-Object Name,Value,Parent | ConvertTo-Json -Compress"])
    if out:
        try:
            return pick_temps(json.loads(out))
        except ValueError:
            pass
    return None, None


class Nvml:
    """NVIDIA's driver library (nvml.dll on Windows, libnvidia-ml on Linux), loaded once and asked
    directly: no nvidia-smi or PowerShell process each time."""

    def __init__(self):
        self.lib = None
        self.handle = None
        names = ([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
                  os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll")]
                 if sys.platform == "win32" else ["libnvidia-ml.so.1"])
        for name in names:
            try:
                lib = ctypes.CDLL(name)
                if lib.nvmlInit_v2() != 0:
                    continue
                handle = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                    lib.nvmlShutdown()
                    continue
                self.lib, self.handle = lib, handle
                return
            except Exception:
                continue

    def temp(self) -> Optional[int]:
        if self.lib is None:
            return None
        t = ctypes.c_uint()
        try:
            if self.lib.nvmlDeviceGetTemperature(self.handle, 0, ctypes.byref(t)) != 0:   # 0 = the GPU core
                return None
        except Exception:
            return None
        return _sane(t.value)


def _linux() -> tuple:
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return None, None
    for chip in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz"):
        if temps.get(chip):
            return _sane(max(t.current for t in temps[chip])), None
    return None, None


class PcStats:
    def __init__(self):
        self.cpu_temp: Optional[int] = None
        self.gpu_temp: Optional[int] = None
        self.available = psutil is not None
        if self.available:
            psutil.cpu_percent(interval=None)        # the first call only sets a starting point
            threading.Thread(target=self._temp_loop, daemon=True).start()

    GPU_EVERY = 15        # seconds between graphics temperature readings (from the driver, cheap)
    CPU_EVERY = 30        # seconds between asking the running hardware monitor (starts PowerShell)
    LOOK_EVERY = 60       # seconds between checks for a hardware monitor that has started or stopped
    NVML_RETRY = 300      # seconds between tries to load the NVIDIA library when it isn't there

    def _temp_loop(self):
        nvml, nvml_tried = None, -1e9
        monitor, monitor_looked, cpu_at = None, -1e9, -1e9
        cpu = lhm_gpu = None
        while True:
            try:
                now = time.monotonic()
                if sys.platform.startswith("linux"):
                    cpu, lhm_gpu = _linux()
                elif sys.platform == "win32":
                    if now - monitor_looked >= self.LOOK_EVERY:
                        monitor_looked = now
                        try:
                            found = _running_monitor()
                        except Exception:
                            found = monitor           # couldn't look this time: keep what we knew
                        if found != monitor:
                            monitor, cpu_at = found, -1e9
                    if monitor is None:
                        cpu = lhm_gpu = None
                    elif now - cpu_at >= self.CPU_EVERY:
                        cpu_at = now
                        cpu, lhm_gpu = _hardware_monitor(monitor)
                if (nvml is None or nvml.lib is None) and now - nvml_tried >= self.NVML_RETRY:
                    nvml_tried = now
                    nvml = Nvml()
                gpu = nvml.temp() if nvml else None
                self.cpu_temp = cpu
                self.gpu_temp = gpu if gpu is not None else lhm_gpu
            except Exception:
                pass                              # a bad reading must never stop the readings
            time.sleep(self.GPU_EVERY)

    def payload(self) -> Optional[bytes]:
        if not self.available:
            return None
        try:
            cpu = int(round(psutil.cpu_percent(interval=None)))
            mem = int(round(psutil.virtual_memory().percent))
            root = (os.environ.get("SystemDrive", "C:") + "\\") if sys.platform == "win32" else "/"
            disk = int(round(psutil.disk_usage(root).percent))
        except Exception:
            return None
        def show(v):
            return "-" if v is None else str(v)
        return f"{cpu}\n{mem}\n{disk}\n{show(self.cpu_temp)}\n{show(self.gpu_temp)}\n".encode()
