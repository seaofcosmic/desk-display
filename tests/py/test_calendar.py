"""Calendar: overdue tasks show at the top as LATE until they're Done; the next 14 days follow.

Runs against made-up rows in the shape of Notion's API, with the To Do List database's columns.

    python tests/py/test_calendar.py
"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "companion"))
import notion_calendar as nc  # noqa: E402

NOW = dt.datetime(2026, 12, 7, 15, 0)          # a Monday, 3 PM
TODAY = NOW.date()
D = lambda days: (TODAY + dt.timedelta(days=days)).isoformat()
T = lambda days, h, m=0: dt.datetime.combine(TODAY + dt.timedelta(days=days), dt.time(h, m)).isoformat()
CANVAS = "Student Calendar (Canvas)"

SOURCE = {"id": "ds1", "properties": {
    "Task name": {"type": "title"}, "Due date": {"type": "date"}, "Done": {"type": "checkbox"},
    "Status": {"type": "status"}, "Event ID": {"type": "rich_text"}, "Source calendar": {"type": "rich_text"},
    "Description": {"type": "rich_text"}, "Priority": {"type": "select"}}}


def row(title, start, end=None, done=False, status="Not started", event_id="", calendar=""):
    text = lambda s: {"rich_text": [{"plain_text": s}] if s else []}
    return {"properties": {
        "Task name": {"title": [{"plain_text": title}]},
        "Due date": {"date": {"start": start, "end": end}},
        "Done": {"checkbox": done},
        "Status": {"status": {"name": status}},
        "Event ID": text(event_id),
        "Source calendar": text(calendar)}}


ROWS = [
    # overdue tasks: should be LATE
    row("Math worksheet", D(-3), event_id="c1", calendar=CANVAS),               # all-day Canvas assignment
    row("Essay draft", T(-1, 11, 59), event_id="c2", calendar=CANVAS),          # timed, due yesterday
    row("Lab report", T(0, 9, 0), event_id="c3", calendar=CANVAS),              # due this morning
    row("Clean room", D(-2)),                                                   # added by hand
    # overdue but not LATE
    row("Old quiz", D(-8), event_id="c4", calendar=CANVAS),                     # more than 7 days ago
    row("Finished poster", D(-1), done=True, event_id="c5", calendar=CANVAS),   # ticked Done
    row("Finished by status", D(-1), status="Done"),                            # Status Done
    row("Hanukkah", D(-1), event_id="h1", calendar="Holidays in United States"),  # a past event, not a task
    row("Dentist", T(0, 10, 0), T(0, 11, 0), event_id="g1", calendar="me@example.com"),  # over this morning
    # upcoming
    row("Science test", D(0), event_id="c6", calendar=CANVAS),                  # all day today
    row("Project due", T(0, 23, 59), event_id="c7", calendar=CANVAS),           # later today: not late yet
    row("Piano", T(2, 16, 30), T(2, 17, 0), event_id="g2", calendar="me@example.com"),
    row("Book report", D(10), event_id="c8", calendar=CANVAS),                  # 10 days out: newly in range
    row("Winter break", D(14), event_id="h2", calendar="Holidays in United States"),  # the last day in range
    row("Too far", D(15)),                                                      # beyond 14 days
]

queries = []


def fake_call(token, method, path, body=None):
    queries.append(body)
    return {"results": ROWS, "has_more": False}


cols = nc.pick_columns(SOURCE)
assert cols[:2] == ("Task name", "Due date") and cols[2] == ["Done"] and cols[4:] == ("Event ID", "Source calendar"), cols

events = nc.read_events("tok", "ds1", cols, now=NOW, call=fake_call)
fmt = lambda h, m, h24: f"{h:02d}:{m:02d}" if h24 else f"{(h + 11) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"
asc = lambda s, n: s.encode("ascii", "replace")[:n]
lines = nc.events_payload(events, False, fmt, asc, now=NOW).decode().strip().split("\n")
print("\n".join(lines))

# the query asks Notion for 7 days back to 14 ahead, and leaves out ticked Done boxes
f = queries[0]["filter"]["and"]
assert f[0]["date"]["on_or_after"] == D(-8) and f[1]["date"]["on_or_before"] == D(15), f
assert {"property": "Done", "checkbox": {"equals": False}} in f, f

assert lines[0] == "OK"
late = [l for l in lines[1:] if l.startswith("LATE|")]
rest = [l for l in lines[1:] if not l.startswith("LATE|")]
# LATE first, oldest first, labeled with the day each was due
assert lines[1:1 + len(late)] == late, lines
assert late == ["LATE|FRI 4|Math worksheet", "LATE|SAT 5|Clean room", "LATE|SUN 6|Essay draft",
                "LATE|TODAY|Lab report"], late
assert rest == ["TODAY|ALL DAY|Science test", "TODAY|11:59 PM|Project due", "WED 9|4:30 PM|Piano",
                "THU 17|ALL DAY|Book report", "MON 21|ALL DAY|Winter break"], rest

# ticking Done takes a LATE item off (the next read leaves it out)
ROWS[0] = row("Math worksheet", D(-3), done=True, event_id="c1", calendar=CANVAS)
events = nc.read_events("tok", "ds1", cols, now=NOW, call=fake_call)
assert not any(e["title"] == "Math worksheet" for e in events)

# a task falls due between reads: it turns LATE at the next send, without asking Notion again
later = NOW.replace(hour=23, minute=59, second=30)
lines2 = nc.events_payload(events, False, fmt, asc, now=later).decode().split("\n")
assert "LATE|TODAY|Project due" in lines2, lines2
# and after a week it drops off for good
week = NOW + dt.timedelta(days=8)
assert not any("Math" in l or "Clean room" in l for l in nc.events_payload(events, False, fmt, asc, now=week).decode().split("\n"))

# the calendars that count as tasks can be changed: with none, synced rows are never LATE
events = nc.read_events("tok", "ds1", cols, now=NOW, call=fake_call, late_calendars=[])
late = [l for l in nc.events_payload(events, False, fmt, asc, now=NOW).decode().split("\n") if l.startswith("LATE|")]
assert late == ["LATE|SAT 5|Clean room"], late

# limits: at most 10 LATE and 20 in all, upcoming still gets the rest
many_late = [{"date": TODAY - dt.timedelta(days=1), "start": None, "end": None, "title": f"late {i:02d}",
              "task": True, "due": TODAY - dt.timedelta(days=1)} for i in range(15)]
many_soon = [{"date": TODAY + dt.timedelta(days=1), "start": None, "end": None, "title": f"soon {i:02d}",
              "task": True, "due": TODAY + dt.timedelta(days=1)} for i in range(15)]
out = nc.events_payload(many_late + many_soon, False, fmt, asc, now=NOW).decode().strip().split("\n")[1:]
assert len(out) == nc.MAX_SENT == 20, len(out)
assert sum(l.startswith("LATE|") for l in out) == nc.MAX_LATE == 10
assert len("\n".join(out)) < 6144                  # fits a small frame (SMALL_MAX)
assert all(len(l.split("|")[0]) < 10 and len(l.split("|")[1]) < 10 for l in out)   # fits CalEvent.day/time

# old-style events (demo, or a database without sync columns) still work, and the demo shows a LATE row
cols4 = nc.pick_columns({"properties": {"Name": {"type": "title"}, "Date": {"type": "date"}}})
assert cols4[4:] == (None, None)
demo = nc.events_payload(nc.demo_events(NOW), True, fmt, asc, now=NOW).decode()
assert "LATE|SAT 5|Demo: late homework" in demo, demo
print("ok")
