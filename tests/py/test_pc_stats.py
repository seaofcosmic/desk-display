"""System app temperatures stay light on the computer.

Simulates an hour on Windows with a fake clock and counts the programs started:
no PowerShell at all without LibreHardwareMonitor, one every 30 s with it, and the NVIDIA
temperature read from the driver library without starting anything.

    python tests/py/test_pc_stats.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "companion"))
import pc_stats  # noqa: E402

pc_stats.sys.platform = "win32"


class Clock:
    def __init__(self, seconds):
        self.t, self.end = 0.0, seconds
    def monotonic(self):
        return self.t
    def sleep(self, s):
        self.t += s
        if self.t >= self.end:
            raise StopIteration


def simulate(seconds, monitor=None, nvidia=True, lhm=(55, 48), scan_fails_at=()):
    clock = Clock(seconds)
    pc_stats.time.monotonic, pc_stats.time.sleep = clock.monotonic, clock.sleep
    calls = {"powershell": 0, "scan": 0, "nvml_load": 0, "nvml_read": 0}

    def run(cmd, timeout=8.0):
        calls["powershell" if cmd[0] == "powershell" else cmd[0]] = calls.get(cmd[0], 0) + 1
        return None
    def hardware_monitor(ns):
        assert ns == pc_stats.MONITORS["librehardwaremonitor.exe"], ns
        run(["powershell"])
        return lhm
    def running_monitor():
        calls["scan"] += 1
        if int(clock.t) in scan_fails_at:
            raise OSError("snapshot failed")
        return pc_stats.MONITORS["librehardwaremonitor.exe"] if monitor else None
    class FakeNvml:
        def __init__(self):
            calls["nvml_load"] += 1
            self.lib = object() if nvidia else None
        def temp(self):
            calls["nvml_read"] += 1
            return 61 if self.lib else None

    pc_stats._run, pc_stats._hardware_monitor = run, hardware_monitor
    pc_stats._running_monitor, pc_stats.Nvml = running_monitor, FakeNvml
    stats = pc_stats.PcStats.__new__(pc_stats.PcStats)
    stats.cpu_temp = stats.gpu_temp = None
    try:
        stats._temp_loop()
    except StopIteration:
        pass
    return stats, calls


# NVIDIA card, no LibreHardwareMonitor: graphics temperature, no CPU, and no PowerShell at all
s, c = simulate(3600, monitor=False)
print("no monitor:", c, s.cpu_temp, s.gpu_temp)
assert (s.cpu_temp, s.gpu_temp) == (None, 61)
assert c["powershell"] == 0 and c["nvml_load"] == 1 and c["nvml_read"] == 240
assert c["scan"] == 60                                 # one cheap process check a minute

# with LibreHardwareMonitor: CPU from it every 30 s, graphics still from the driver
s, c = simulate(3600, monitor=True)
print("with monitor:", c, s.cpu_temp, s.gpu_temp)
assert (s.cpu_temp, s.gpu_temp) == (55, 61)
assert c["powershell"] == 120                          # was 360 to 720 an hour, plus 360 nvidia-smi runs

# no NVIDIA card: graphics temperature from LibreHardwareMonitor; the library is retried every 5 minutes
s, c = simulate(3600, monitor=True, nvidia=False)
assert (s.cpu_temp, s.gpu_temp) == (55, 48)
assert c["nvml_load"] == 12

# nothing to read anywhere: no PowerShell, both temperatures empty
s, c = simulate(3600, monitor=False, nvidia=False)
assert (s.cpu_temp, s.gpu_temp) == (None, None) and c["powershell"] == 0

# a failed process check keeps the monitor it already knew
s, c = simulate(600, monitor=True, scan_fails_at=range(60, 600))
assert s.cpu_temp == 55 and c["powershell"] == 20, c
print("ok")
