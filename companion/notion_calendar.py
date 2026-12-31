"""Calendar for the Desk Display: upcoming items from a Notion database.

Needs two things in settings.json:
    "notion_token"        the secret of a Notion integration you create (starts with ntn_)
    "notion_database_id"  the database to read; it must be shared with that integration

It reads only. The first date column is used as the date (or name one with
"notion_date_property"). Rows ticked off with a Done checkbox or a Done status are skipped.

Shows the next DAYS_AHEAD days. Tasks whose due date has passed in the last LATE_DAYS days and
that aren't Done yet go at the top, marked LATE. A task is a row you added yourself, or a row a
calendar sync brought in from a calendar named in LATE_CALENDARS (school assignments from Canvas).
Other synced rows, such as holidays, are events: once they're over they simply drop off.
"""
from __future__ import annotations

import datetime
import json
import re
import urllib.error
import urllib.request
from typing import Optional

API = "https://api.notion.com/v1"
API_VERSION = "2025-09-03"
DAYS_AHEAD = 14          # upcoming items: today and the next two weeks
LATE_DAYS = 7            # tasks overdue by up to this many days stay on the list, marked LATE
MAX_SENT = 20            # the display keeps at most 20 (EVT_MAX in apps.h): four pages of five
MAX_LATE = 10            # at most this many of them LATE, so upcoming items always get a place
LATE_CALENDARS = ("canvas",)        # synced calendars whose items are tasks (settings: "notion_late_calendars")
SYNC_ID_NAMES = ("event id",)       # a text column a calendar sync fills in: rows with it are synced events
SYNC_SOURCE_NAMES = ("source calendar", "calendar")   # the text column naming the calendar a row came from
DONE_NAMES = {"done", "complete", "completed", "finished", "canceled", "cancelled"}


class CalendarError(Exception):
    """Carries a short message that fits on the display."""


def _call(token: str, method: str, path: str, body: Optional[dict] = None, timeout: float = 12.0):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Notion-Version": API_VERSION, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def clean_id(text: str) -> str:
    """Accepts a bare id, an id with dashes, or a whole Notion link."""
    found = re.findall(r"[0-9a-fA-F]{32}", text.replace("-", ""))
    if not found:
        raise CalendarError("The Notion database id looks wrong")
    return found[0].lower()


def find_data_source(token: str, database_id: str, call=_call) -> dict:
    """A Notion database holds one or more data sources; rows are read from a data source."""
    ident = clean_id(database_id)
    try:
        sources = call(token, "GET", f"/databases/{ident}").get("data_sources") or []
        if sources:
            ident = sources[0]["id"]
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise
    return call(token, "GET", f"/data_sources/{ident}")


def pick_columns(source: dict, date_override: str = ""):
    """-> (title column, date column, [checkbox columns that mean done], [status columns],
           sync id column or None, sync calendar column or None)"""
    props = source.get("properties", {})
    title = next((n for n, p in props.items() if p.get("type") == "title"), None)
    dates = [n for n, p in props.items() if p.get("type") == "date"]
    if date_override:
        date = date_override if date_override in dates else None
    else:
        preferred = ["due date", "due", "date", "starts", "start", "when"]
        date = next((n for want in preferred for n in dates if n.lower() == want), dates[0] if dates else None)
    if not title or not date:
        raise CalendarError("That Notion database has no date column")
    checks = [n for n, p in props.items() if p.get("type") == "checkbox" and n.lower() in DONE_NAMES]
    statuses = [n for n, p in props.items() if p.get("type") == "status"]
    texts = [n for n, p in props.items() if p.get("type") == "rich_text"]
    sync_id = next((n for want in SYNC_ID_NAMES for n in texts if n.lower() == want), None)
    sync_source = next((n for want in SYNC_SOURCE_NAMES for n in texts if n.lower() == want), None)
    return title, date, checks, statuses, sync_id, sync_source


def _text(prop) -> str:
    return "".join(t.get("plain_text", "") for t in ((prop or {}).get("rich_text") or [])).strip()


def is_task(props: dict, sync_id, sync_source, late_calendars=LATE_CALENDARS) -> bool:
    """Can this row be LATE? Rows added by hand are tasks. Rows a calendar sync brought in are
    events, unless they came from one of late_calendars (matched by part of its name)."""
    if not sync_id or not _text(props.get(sync_id)):
        return True
    calendar = _text(props.get(sync_source)).lower() if sync_source else ""
    return any(c and c.lower() in calendar for c in late_calendars)


def _parse_when(text: str):
    """Notion date text -> (local date or datetime, is all day)"""
    if "T" not in text:
        return datetime.date.fromisoformat(text[:10]), True
    dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt, False


def read_events(token: str, source_id: str, columns, now: Optional[datetime.datetime] = None, call=_call,
                late_calendars=LATE_CALENDARS):
    """-> list of {"date", "start" (datetime, or None for all day), "end", "title", "task", "due"}, soonest first.

    Includes tasks that fell due in the last LATE_DAYS days and aren't Done: events_payload() puts
    those at the top as LATE. "due" is when a task counts as late: the end of a date range, else the date."""
    now = now or datetime.datetime.now()
    title_col, date_col, checks, statuses = columns[:4]
    sync_id, sync_source = (tuple(columns[4:6]) + (None, None))[:2]
    first = (now.date() - datetime.timedelta(days=LATE_DAYS + 1)).isoformat()
    last = (now.date() + datetime.timedelta(days=DAYS_AHEAD + 1)).isoformat()
    filters = [{"property": date_col, "date": {"on_or_after": first}},
               {"property": date_col, "date": {"on_or_before": last}}]
    filters += [{"property": c, "checkbox": {"equals": False}} for c in checks]     # finished tasks stay in Notion
    body = {
        "filter": {"and": filters},
        "sorts": [{"property": date_col, "direction": "ascending"}],
        "page_size": 100,
    }
    oldest = now.date() - datetime.timedelta(days=LATE_DAYS)
    newest = now.date() + datetime.timedelta(days=DAYS_AHEAD)
    events, cursor = [], None
    for _ in range(3):
        if cursor:
            body["start_cursor"] = cursor
        page = call(token, "POST", f"/data_sources/{source_id}/query", body)
        for row in page.get("results", []):
            props = row.get("properties", {})
            if any((props.get(c) or {}).get("checkbox") for c in checks):
                continue
            if any((((props.get(s) or {}).get("status") or {}).get("name") or "").lower() in DONE_NAMES for s in statuses):
                continue
            date = (props.get(date_col) or {}).get("date")
            if not date or not date.get("start"):
                continue
            title = "".join(t.get("plain_text", "") for t in (props.get(title_col) or {}).get("title", [])).strip()
            if not title:
                continue
            try:
                start, all_day = _parse_when(date["start"])
                end = _parse_when(date["end"])[0] if date.get("end") else None
            except ValueError:
                continue
            task = is_task(props, sync_id, sync_source, late_calendars)
            if all_day:
                due = end if isinstance(end, datetime.date) and not isinstance(end, datetime.datetime) else start
                if start > newest or (start < now.date() and not (task and oldest <= due < now.date())):
                    continue
                events.append({"date": start, "start": None, "end": None, "title": title, "task": task, "due": due})
            else:
                finish = end if isinstance(end, datetime.datetime) else start + datetime.timedelta(hours=1)
                due = end if isinstance(end, datetime.datetime) else start
                if start.date() > newest:
                    continue
                if finish < now and not (task and due.date() >= oldest):
                    continue
                events.append({"date": start.date(), "start": start, "end": finish, "title": title, "task": task, "due": due})
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    events.sort(key=lambda e: (e["date"], e["start"] is not None, e["start"] or datetime.datetime.min, e["title"]))
    return events


def is_late(e, now: datetime.datetime) -> bool:
    """A task, not Done, whose due date or time has passed, within the last LATE_DAYS days."""
    if not e.get("task"):
        return False
    due = e.get("due") or (e["start"] if e["start"] is not None else e["date"])
    due_day = due.date() if isinstance(due, datetime.datetime) else due
    if due_day < now.date() - datetime.timedelta(days=LATE_DAYS):
        return False
    return due < now if isinstance(due, datetime.datetime) else due < now.date()


def day_label(day: datetime.date, today: datetime.date) -> str:
    if day == today:
        return "TODAY"
    if day == today + datetime.timedelta(days=1):
        return "TOMORROW"
    return f"{day:%a}".upper() + f" {day.day}"


def events_payload(events, h24: bool, fmt_clock, to_ascii, now: Optional[datetime.datetime] = None) -> bytes:
    """"OK", then one "day|time|title" line per item. Overdue tasks come first, oldest first, as
    "LATE|<day it was due>|title"; then what's coming, soonest first. At most MAX_SENT lines."""
    now = now or datetime.datetime.now()
    title = lambda e: to_ascii(e["title"], 64).replace(b"|", b"/")
    late, upcoming = [], []
    for e in events:
        if is_late(e, now):
            late.append(e)
            continue
        start = e["start"]
        if start is not None and (e.get("end") or start + datetime.timedelta(hours=1)) < now:
            continue                                   # it has ended since the calendar was last read
        if e["date"] < now.date():
            continue
        if e["date"] > now.date() + datetime.timedelta(days=DAYS_AHEAD):
            continue
        upcoming.append(e)
    def due_of(e):
        due = e.get("due") or (e["start"] if e["start"] is not None else e["date"])
        return due if isinstance(due, datetime.datetime) else datetime.datetime.combine(due, datetime.time())
    late.sort(key=lambda e: (due_of(e), e["title"]))
    late = late[:MAX_LATE]
    lines = [b"OK"]
    for e in late:
        due = e.get("due") or e["date"]
        due_day = due.date() if isinstance(due, datetime.datetime) else due
        lines.append(b"LATE|" + day_label(due_day, now.date()).encode() + b"|" + title(e))
    for e in upcoming[:MAX_SENT - len(late)]:
        start = e["start"]
        when = fmt_clock(start.hour, start.minute, h24) if start is not None else "ALL DAY"
        lines.append(day_label(e["date"], now.date()).encode() + b"|" + when.encode() + b"|" + title(e))
    return b"\n".join(lines) + b"\n"


def error_payload(message: str) -> bytes:
    return b"ERR\n" + message.encode("ascii", "replace")[:60] + b"\n"


def explain(error: Exception) -> str:
    """Turns a failure into a line short enough for the display."""
    if isinstance(error, CalendarError):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        if error.code == 401:
            return "Notion did not accept the token"
        if error.code in (400, 403, 404):
            return "Notion can't see that database yet"
        if error.code == 429:
            return "Notion is busy. Trying again soon."
        return f"Notion answered with error {error.code}"
    return "Could not reach Notion"


def demo_events(now: Optional[datetime.datetime] = None):
    now = now or datetime.datetime.now()
    today = now.date()
    def at(days, hour, minute):
        return datetime.datetime.combine(today + datetime.timedelta(days=days), datetime.time(hour, minute))
    soon = (now + datetime.timedelta(minutes=8)).replace(second=0, microsecond=0)
    return [
        {"date": today - datetime.timedelta(days=2), "start": None, "title": "Demo: late homework",
         "task": True, "due": today - datetime.timedelta(days=2)},
        {"date": today, "start": None, "title": "Demo: all-day item"},
        {"date": soon.date(), "start": soon, "title": "Demo: meeting that starts soon"},
        {"date": today + datetime.timedelta(days=1), "start": at(1, 14, 0), "title": "Demo: afternoon appointment"},
        {"date": today + datetime.timedelta(days=2), "start": None, "title": "Demo: deadline"},
        {"date": today + datetime.timedelta(days=2), "start": at(2, 11, 15), "title": "Demo: coffee"},
        {"date": today + datetime.timedelta(days=4), "start": at(4, 18, 0), "title": "Demo: dinner with a long name that will not fit on one line"},
    ]
