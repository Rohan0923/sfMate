"""The student's own reminders, shown on their My page ("bring cleats, Tuesday 7 AM"). Set on the page or by asking
in the chat; the website shows the ones whose time has come at the top. Plain code and the database: no model.

(app/reminders.py is something else: the liturgy and activity day notifications the iPhone app schedules.)"""
import time
from datetime import datetime, timedelta
from datetime import time as clock
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from . import config, db

SCHOOL_TZ = ZoneInfo(config.SCHOOL_TIMEZONE)
MAX_TEXT = 200
MAX_ACTIVE = 50          # not-done reminders per account
MAX_AHEAD_DAYS = 366 * 2
DEFAULT_TIME = clock(7)  # a day with no time means 7 AM school time, before school
DONE_SHOWN_DAYS = 7      # how long a finished reminder stays on the page
DONE_KEPT_DAYS = 30      # ...and in the database
T = db.my_reminders


class ReminderError(ValueError):
    """Something the student can fix; the message is written for them."""


def parse_when(value):
    """An ISO date-time from the page or the app, as a moment in time. Without a UTC offset it means school time."""
    try:
        when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ReminderError("Pick a date and time for the reminder") from None
    return (when if when.tzinfo else when.replace(tzinfo=SCHOOL_TZ)).astimezone(SCHOOL_TZ)


def _clean(text):
    text = " ".join(str(text).split())
    if not text:
        raise ReminderError("Write what to remind you about")
    if len(text) > MAX_TEXT:
        raise ReminderError(f"That's a bit long, keep it under {MAX_TEXT} characters")
    return text


def _check_when(when, now):
    if when < now - timedelta(minutes=1):
        raise ReminderError("That time has already passed")
    if when > now + timedelta(days=MAX_AHEAD_DAYS):
        raise ReminderError("That's too far away, pick a time in the next two years")
    return when.timestamp()


def _shape(row, now):
    iso = lambda ts: datetime.fromtimestamp(ts, SCHOOL_TZ).isoformat(timespec="seconds")   # noqa: E731
    return {"id": row.id, "text": row.text, "due_at": iso(row.due_at), "due": row.done_at is None and row.due_at <= now.timestamp(),
            "done_at": iso(row.done_at) if row.done_at is not None else None}


def _get(conn, username, reminder_id):
    row = conn.execute(sa.select(T).where(T.c.id == reminder_id, T.c.username == username)).first()
    if not row:
        raise LookupError(reminder_id)   # not there, or somebody else's
    return row


def listing(username, now=None):
    """{"now": school time; "due": time has come, earliest first; "upcoming": earliest first; "done": finished lately,
    newest first}."""
    now = now or datetime.now(SCHOOL_TZ)
    with db.engine.connect() as conn:
        found = conn.execute(sa.select(T).where(T.c.username == username).order_by(T.c.due_at, T.c.id)).all()
    active = [_shape(r, now) for r in found if r.done_at is None]
    shown_since = (now - timedelta(days=DONE_SHOWN_DAYS)).timestamp()
    done = sorted((r for r in found if r.done_at is not None and r.done_at >= shown_since), key=lambda r: -r.done_at)
    return {"now": now.isoformat(timespec="seconds"), "due": [r for r in active if r["due"]],
            "upcoming": [r for r in active if not r["due"]], "done": [_shape(r, now) for r in done]}


def add(username, text, when, now=None):
    """`when`: a datetime with a time zone. Returns the saved reminder."""
    now = now or datetime.now(SCHOOL_TZ)
    text, due_at = _clean(text), _check_when(when, now)
    with db.engine.begin() as conn:
        conn.execute(T.delete().where(T.c.username == username, T.c.done_at < (now - timedelta(days=DONE_KEPT_DAYS)).timestamp()))
        active = conn.execute(sa.select(sa.func.count()).select_from(T).where(T.c.username == username, T.c.done_at.is_(None))).scalar()
        if active >= MAX_ACTIVE:
            raise ReminderError(f"You already have {MAX_ACTIVE} reminders. Finish or delete one first.")
        new_id = conn.execute(T.insert().values(username=username, text=text, due_at=due_at, created_at=time.time(),
                                                done_at=None)).inserted_primary_key[0]
        return _shape(_get(conn, username, new_id), now)


def snoozed_until(how, now):
    if how == "hour":
        return now + timedelta(hours=1)
    if how == "tomorrow":
        return datetime.combine(now.date() + timedelta(days=1), DEFAULT_TIME, SCHOOL_TZ)
    raise ReminderError("Snooze for an hour or until tomorrow")


def change(username, reminder_id, text=None, when=None, done=None, snooze=None, now=None):
    """Any of: new text, new time, done (True/False), snooze ("hour" or "tomorrow"). A new time makes it not done."""
    now = now or datetime.now(SCHOOL_TZ)
    values = {}
    if text is not None:
        values["text"] = _clean(text)
    if snooze is not None:
        when = snoozed_until(snooze, now)
    if when is not None:
        values.update(due_at=_check_when(when, now), done_at=None)
    elif done is not None:
        values["done_at"] = time.time() if done else None
    with db.engine.begin() as conn:
        _get(conn, username, reminder_id)
        if values:
            conn.execute(T.update().where(T.c.id == reminder_id, T.c.username == username).values(**values))
        return _shape(_get(conn, username, reminder_id), now)


def delete(username, reminder_id):
    with db.engine.begin() as conn:
        _get(conn, username, reminder_id)
        conn.execute(T.delete().where(T.c.id == reminder_id, T.c.username == username))
