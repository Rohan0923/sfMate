"""The student's own reminders, shown on their My page ("bring cleats, Tuesday 7 AM"). Set on the page or by asking
in the chat; the website shows the ones whose time has come at the top. Plain code and the database: no model.

(app/reminders.py is something else: the liturgy and activity day notifications the iPhone app schedules.)"""
import logging
import re
import time
from datetime import datetime, timedelta
from datetime import time as clock
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from . import config, dates, db

log = logging.getLogger("sfmate.my")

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


# ---------- from the chat: "remind me to bring cleats tomorrow at 7am" ----------
# Worked out here in code, like the dates in app/dates.py: the model isn't asked, so it's instant even when the GPU is asleep.
TRIGGER = re.compile(r"\bremind me\b|\b(?:set|add|create|make|put)\s+(?:up\s+)?(?:me\s+)?(?:a|an|another)\s+reminder\b|"
                     r"\breminder\s+(?:to|for|that)\b|^\W*reminder\b", re.I)
RECALL = re.compile(r"\bremind me\s+(?:again\s+)?(?:what|when|where|who|whom|how|which|why|whether|if)\b", re.I)   # "remind me what the dress code is": a question
LOOSE = re.compile(r"\bremind me\s+(?:about|of)\b", re.I)   # a reminder only if it says when; otherwise also a question
LIST = re.compile(r"\b(?:what|which|show|list|see|view|check|tell me)\b.*\breminders\b|\bdo i have (?:any )?reminders\b|^\W*(?:my )?reminders\W*$", re.I)
MANAGE = re.compile(r"\b(?:delete|cancel|remove|change|edit|clear|move|reschedule)\b.*\breminders?\b", re.I)
REPEATING = re.compile(rf"\b(?:every|each)\s+(?:other\s+)?(?:day|week|month|morning|afternoon|evening|night|weekday|school day|{dates.WD})s?\b|\b(?:daily|weekly|monthly)\b", re.I)

IN_A_WHILE = re.compile(rf"\bin\s+(?P<n>half an?|an|{dates.NUM})\s*(?P<unit>minutes?|mins?|hours?|hrs?)\b", re.I)
AM_PM = re.compile(r"(?:\b(?:at|by|around)\s+|@\s*)?\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap])\.?m\b\.?", re.I)   # "3pm", "at 7:30 a.m."
COLON = re.compile(r"(?:\b(?:at|by|around)\s+|@\s*)?\b(?P<h>\d{1,2}):(?P<m>\d{2})\b(?!\s*[ap]\.?m\b)", re.I)             # "7:30", "at 15:00"
BARE = re.compile(r"(?:\b(?:at|by|around)\s+|@\s*)(?P<h>\d{1,2})\b(?![:/.\d]|\s*(?:st|nd|rd|th|%|minutes?|mins?|hours?|hrs?|days?|weeks?|months?)\b)", re.I)   # "at 3"
PART_OF_DAY = re.compile(rf"\b(?:(?:this|tomorrow|tmrw|tmr|in the|{dates.WD})\s+(?P<part>morning|afternoon|evening|night)|(?P<tonight>tonight))\b", re.I)
NAMED_TIMES = [(re.compile(r"\b(?:at|by|around)\s+(?:noon|midday)\b|\b(?:at|during)\s+lunch(?:time)?\b", re.I), clock(12)),
               (re.compile(r"\bbefore school\b", re.I), clock(7)), (re.compile(r"\bafter school\b", re.I), clock(15))]
PART_TIMES = {"morning": clock(7), "afternoon": clock(15), "evening": clock(18), "night": clock(20), "tonight": clock(19)}
POSSESSIVE = re.compile(r"\b[a-z]+'s\b", re.I)   # a day inside the task ("Friday's test") isn't when to remind
BEFORE_A_DAY = r"(?:\b(?:on|at|by|for|until|before|around)\s+)?"
LEADING = re.compile(r"^(?:[\s,:;.\-–—]+|(?:to|that|about|of|for|on|at|by|me|please|pls|hey|hi|sfmate|how (?:do|can|would) i|"
                     r"(?:can|could|would|will) you|i (?:want|need|would like)(?: you)? to|i'd like(?: you)? to)\b)+", re.I)
TRAILING = re.compile(r"(?:[\s,:;.!?\-–—]+|\b(?:on|at|by|for|in|this|next|around|until|before|and|please|pls|thanks|thank you))+$", re.I)

HOW = ('Tell me what and when, like "remind me to bring cleats tomorrow at 7am". '
       "You can also add one on your My page on the sfMate website.")
ASK_WHEN = "When should I remind you"   # the next message is read as the answer to this
MANAGE_REPLY = "You can change, finish, or delete reminders on your My page on the sfMate website."
REPEATING_REPLY = ("I can't do repeating reminders yet, only one-time ones. "
                   'Tell me one day and time, like "remind me to bring cleats tomorrow at 7am".')


def _clock_time(m, part):
    """(the time a match names, whether am/pm was a guess). "at 3" with no am/pm is the afternoon and 7-11 the morning,
    unless the message says which ("tomorrow morning at 8", "tonight at 8")."""
    groups = m.groupdict()
    hour, minute, ap = int(m["h"]), int(groups.get("m") or 0), (groups.get("ap") or "").lower()
    guessed = False
    if ap:
        if not 1 <= hour <= 12:
            return None, False
        hour = hour % 12 + (12 if ap == "p" else 0)
    elif 1 <= hour <= 12:
        guessed = not part
        if part == "morning":
            hour %= 12
        elif part or hour <= 6 or hour == 12:
            hour = hour % 12 + 12
    return (clock(hour, minute), guessed) if hour <= 23 and minute <= 59 else (None, False)


def read_request(message, now):
    """What a reminder request asks for: {"text", "when" (None if it doesn't say), "timed" (a time of day was given),
    "day" (the day, when there's a day but no usable time)}."""
    t = " ".join(message.replace("’", "'").split())
    drop, when, timed, day = [], None, False, None
    m = IN_A_WHILE.search(t)
    if m:
        n = m["n"].lower()
        amount = 0.5 if n.startswith("half") else 1 if n == "an" else dates._num(n)
        when = now + (timedelta(hours=amount) if m["unit"].lower().startswith("h") else timedelta(minutes=amount))
        drop, timed = [m.group(0)], True
    else:
        part_match = PART_OF_DAY.search(t)
        part = (part_match["part"] or part_match["tonight"]).lower() if part_match else None
        at, guessed = None, False
        for pattern in (AM_PM, COLON, BARE):
            m = pattern.search(t)
            at, guessed = _clock_time(m, part) if m else (None, False)
            if at is not None:
                drop.append(m.group(0))
                break
        if at is None:
            for pattern, named in NAMED_TIMES:
                m = pattern.search(t)
                if m:
                    at = named
                    drop.append(m.group(0))
                    break
        if at is None and part:
            at = PART_TIMES[part]
        if part_match:
            drop.append(part_match.group(0))
        tf = dates.resolve(POSSESSIVE.sub(" ", t), now.date())   # "study for Friday's test on Thursday": Thursday
        if tf:
            drop.append(tf.phrase)
            day = tf.start
        timed = at is not None
        if day and at:
            when, day = datetime.combine(day, at, SCHOOL_TZ), None
        elif day and day != now.date():
            when, day = datetime.combine(day, DEFAULT_TIME, SCHOOL_TZ), None
        elif at:   # a time and no day: the next time it's that time ("at 9" asked at 2 PM is 9 tonight)
            hours = [at.hour % 12, at.hour % 12 + 12] if guessed else [at.hour]
            when = min(w for d in (0, 1) for h in hours
                       if (w := datetime.combine(now.date() + timedelta(days=d), at.replace(hour=h), SCHOOL_TZ)) > now)
    trigger = TRIGGER.search(t)
    text = t[trigger.end():] if trigger and t[trigger.end():].strip(" ?.!") else t[:trigger.start()] if trigger else t
    for phrase in sorted(drop, key=len, reverse=True):
        text = re.sub(BEFORE_A_DAY + re.escape(phrase) + r"(?!'s)", " ", text, count=1, flags=re.I)
    text = " ".join(text.split())
    for _ in range(3):
        text = TRAILING.sub("", LEADING.sub("", text))
    return {"text": text[:1].upper() + text[1:MAX_TEXT], "when": when, "timed": timed, "day": day}


def say_when(when, now):
    days = (when.date() - now.date()).days
    day = f"{when:%A, %B} {when.day}"
    day = {0: "today", 1: f"tomorrow ({day})"}.get(days, day) + (f", {when.year}" if when.year != now.year and days > 1 else "")
    return f"{day} at {when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"


def _said(history, role):
    return next((str(m.get("content", "")) for m in reversed(history) if m.get("role") == role), "")


def from_chat(username, message, history, now=None):
    """The whole reply if this chat message is about the student's reminders (setting one, or listing them); None if
    it's a question for sfMate. `history`: the conversation so far, to catch the answer to "When should I remind you?"."""
    now = now or datetime.now(SCHOOL_TZ)
    answering = False
    if not TRIGGER.search(message):
        asked = history and history[-1].get("role") == "assistant" and ASK_WHEN in str(history[-1].get("content", ""))
        if asked and TRIGGER.search(_said(history, "user")) and len(message.split()) <= 8:
            message, answering = f"{_said(history, 'user')} {message}", True   # "remind me to call home" + "tomorrow at 5"
        elif LIST.search(message):
            return _list_reply(username, now)
        elif MANAGE.search(message):
            return MANAGE_REPLY
        else:
            return None
    if RECALL.search(message):
        return None
    if REPEATING.search(message):
        return REPEATING_REPLY
    asked_for = read_request(message, now)
    text, when = asked_for["text"], asked_for["when"]
    if when is None and (answering or LOOSE.search(message)):
        return None   # "never mind", or "remind me about the dress code": not a reminder after all
    if not text:
        return HOW
    if when is None:
        if asked_for["day"]:
            return f'{ASK_WHEN} today? Give me a time, like "at 3pm".'
        return f'{ASK_WHEN}? Give me a day and a time, like "tomorrow at 7am" or "Friday at 3pm".'
    try:
        saved = add(username, text, when, now)
    except ReminderError as e:
        return f"{e}. {ASK_WHEN} instead?" if "passed" in str(e) else str(e)
    log.info("reminder set from the chat for %s (%s)", saved["due_at"], username)   # never what it says
    picked = "" if asked_for["timed"] else " You didn't say a time, so I picked 7:00 AM."
    return (f"Got it. I'll remind you {say_when(when, now)}: **{saved['text']}**.{picked}\n\n"
            "It will show at the top of the sfMate website when it's time (no phone notifications yet). "
            "You can change or delete it there, on your My page.")


def _list_reply(username, now):
    mine = listing(username, now)
    if not mine["due"] and not mine["upcoming"]:
        return "You don't have any reminders right now. " + HOW
    line = lambda r: f"- **{r['text']}**: {say_when(datetime.fromisoformat(r['due_at']), now)}"   # noqa: E731
    parts = []
    if mine["due"]:
        parts.append("**Time's up**\n\n" + "\n".join(line(r) for r in mine["due"]))
    if mine["upcoming"]:
        parts.append("**Coming up**\n\n" + "\n".join(line(r) for r in mine["upcoming"]))
    return "\n\n".join(parts) + "\n\nYou can change or finish them on your My page on the sfMate website."

