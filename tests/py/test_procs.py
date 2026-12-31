"""The Apple Music process scan in audio_levels must survive processes that come and go.

Runs anywhere: psutil and proc-tap are replaced with fakes that fail the way the real ones do on
Windows. A process can exit between being listed and being looked at (NoSuchProcess), can refuse
to be looked at (AccessDenied), and psutil's ppid() on Windows can raise a bare OSError straight
out of `return ppid_map()[self.pid]` when the system's process snapshot fails.

    python tests/py/test_procs.py
"""
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "companion"))


# ---------------------------------------------------------------- a fake psutil
class Error(Exception): pass
class NoSuchProcess(Error): pass
class AccessDenied(Error): pass
class ZombieProcess(NoSuchProcess): pass


# pid: (name, ppid, how it fails). Failure kinds: "gone" = exits before it can be looked at,
# "denied" = no access to anything, "ppid_os" = parent lookup raises a bare OSError (the snapshot
# failed), "ppid_gone" = exits between name and parent lookup, "name_os" = an unexpected OSError.
TABLE = {}
PIDS_FAIL = [False]
CALLS = {"ppid": 0}


def reset(table):
    TABLE.clear()
    TABLE.update(table)
    PIDS_FAIL[0] = False
    CALLS["ppid"] = 0


class Process:
    def __init__(self, pid=None):
        if pid not in TABLE or TABLE[pid][2] == "gone":
            raise NoSuchProcess(pid)
        self.pid = pid

    def name(self):
        how = TABLE[self.pid][2]
        if how == "denied":
            raise AccessDenied(self.pid)
        if how == "name_os":
            raise OSError(31, "A device attached to the system is not functioning")
        return TABLE[self.pid][0]

    def ppid(self):
        CALLS["ppid"] += 1
        how = TABLE[self.pid][2]
        if how == "ppid_os":            # what psutil's Windows ppid() does when CreateToolhelp32Snapshot fails
            raise OSError(24, "The program issued a command but the command length is incorrect")
        if how == "ppid_gone":
            raise NoSuchProcess(self.pid)
        if how == "denied":
            raise AccessDenied(self.pid)
        return TABLE[self.pid][1]


def pids():
    if PIDS_FAIL[0]:
        raise OSError(24, "snapshot failed")
    return sorted(TABLE)


def process_iter(attrs=None, ad_value=None):
    """Like psutil's own: skips NoSuchProcess, fills AccessDenied with ad_value, and lets any other
    error (such as the bare OSError from ppid()) escape and end the loop."""
    for pid in pids():
        try:
            p = Process(pid)
            info = {}
            for a in attrs or ():
                try:
                    info[a] = pid if a == "pid" else getattr(p, a)()
                except (AccessDenied, ZombieProcess):
                    info[a] = ad_value
            p.info = info
            yield p
        except NoSuchProcess:
            pass


def pid_exists(pid):
    return pid in TABLE and TABLE[pid][2] != "gone"


fake_psutil = types.ModuleType("psutil")
for _n in ("Error", "NoSuchProcess", "AccessDenied", "ZombieProcess", "Process", "pids", "process_iter", "pid_exists"):
    setattr(fake_psutil, _n, globals()[_n])
sys.modules["psutil"] = fake_psutil


# ---------------------------------------------------------------- a fake proc-tap
class Capture:
    fail_start = set()
    opened = []

    def __init__(self, pid, on_data=None):
        self.pid, self.on_data, self.closed = pid, on_data, False

    def start(self):
        if self.pid in Capture.fail_start:
            raise RuntimeError(f"process {self.pid} has no audio session")
        Capture.opened.append(self.pid)

    def close(self):
        self.closed = True


fake_proctap = types.ModuleType("proctap")
fake_proctap.ProcessAudioCapture = Capture
sys.modules["proctap"] = fake_proctap

import audio_levels  # noqa: E402

audio_levels.sys.platform = "win32"         # take the Windows path on any machine
logs = []
log = lambda *a: logs.append(" ".join(map(str, a)))

# ---- 1. a scan where every kind of trouble happens at once still finds Apple Music, main process first
reset({
    4: ("System", 0, None),
    100: ("explorer.exe", 4, None),
    200: ("AppleMusic.exe", 100, None),
    201: ("AppleMusic.exe", 200, None),              # a helper: its parent is Apple Music itself
    202: ("AppleMusic.exe", 200, "ppid_os"),         # the snapshot failed while asking for its parent
    300: ("AMPLibraryAgent.exe", 100, "ppid_gone"),  # exited between the two lookups
    400: ("svchost.exe", 4, "denied"),
    401: ("AppleMusic.exe", 4, "denied"),            # can't even read its name
    500: ("ghost.exe", 4, "gone"),                   # listed, then gone
    600: ("weird.exe", 4, "name_os"),
})
lst = audio_levels.AppListener("applemusic")
lst.log = log
cands = lst._candidates()
print("candidates:", cands)
pids_found = [pid for pid, _ in cands]
assert pids_found[0] == 200, cands                   # the main process first
assert set(pids_found) == {200, 201, 202, 300}, cands
assert pids_found.index(300) == 3, cands             # the library agent after every AppleMusic process
assert CALLS["ppid"] <= 4, CALLS                     # parents only asked for the matches, not every process

# ---- 2. the whole process list failing doesn't raise: no candidates this time
PIDS_FAIL[0] = True
assert lst._candidates() == []
assert any("process" in l.lower() for l in logs), logs
PIDS_FAIL[0] = False

# ---- 3. Levels.read never raises, whatever psutil and proc-tap do, and never listens to anything else
reset({
    100: ("explorer.exe", 4, None),
    200: ("AppleMusic.exe", 100, None),
    201: ("AppleMusic.exe", 200, "ppid_os"),
})
logs.clear()
lv = audio_levels.Levels(log, verbose=False, app="applemusic")
assert lv.app_only and not lv.still, logs
assert lv.read(True) == bytes(16)
assert Capture.opened == [200], Capture.opened
assert lv.listener.pid == 200

# the process being listened to exits, and the snapshot fails on the next look
TABLE[200] = ("AppleMusic.exe", 100, "gone")
PIDS_FAIL[0] = True
lv.listener.next_look = 0.0
assert lv.read(True) == bytes(16)
assert lv.listener.cap is None

# skip_current() runs outside the listener's own read(): it must not raise either
lv.listener.pid = 999
lv.heard_app = False
lv.silent_since = audio_levels.time.monotonic() - 60
assert lv.read(True) == bytes(16)
PIDS_FAIL[0] = False

# a capture that can't start is closed, and the next candidate is tried
reset({
    200: ("AppleMusic.exe", 100, None),
    201: ("AppleMusic.exe", 200, None),
})
Capture.fail_start = {200}
lv2 = audio_levels.Levels(log, app="applemusic")
lv2.read(True)
lv2.listener.next_look = 0.0
lv2.read(True)
assert lv2.listener.pid == 201, (lv2.listener.pid, logs)

# ---- 4. a listener blowing up in a way nobody planned for still gives empty bars, not an exception
class Broken:
    def read(self): raise ValueError("boom")
    def skip_current(self): raise OSError("boom")
lv3 = audio_levels.Levels(log, app="applemusic")
lv3.listener = Broken()
lv3.silent_since = audio_levels.time.monotonic() - 60
assert lv3.read(True) == bytes(16)
assert lv3.read(True) == bytes(16)

print("ok")
