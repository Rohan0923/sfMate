"""The Today page in the iPhone app (GET /today): the day type, today's lunch, one short line per section of the Daily
Announcements, and what's coming up on the school schedule.

Everything is read from what sfMate already has loaded (the calendars, the cafe menu, the inbox), so opening the page
doesn't wake the GPU. The one exception is the announcement lines: the model writes them once per email, the first time
a school account opens Today after the email arrives, and they're saved in the database for everyone after that. Each
student is shown the lines for the topics in their Announcement Preferences. (The student's own reminders on that page
come from /my/reminders.)"""
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import sqlalchemy as sa

from . import announcements, calendars, config, db, llm, menu, prompts
from .calendars import _clock, _day

log = logging.getLogger("sfmate.today")


# ---------- the day ----------
DAY_CODE = re.compile(r"^([ABGL][1-4])\b[\s\-–—:]*(.*)$", re.I)   # "B1", "L1 - Mass of St. Francis"
NO_SCHOOL = re.compile(r"\bno school\b", re.I)
FINALS = re.compile(r"\bfinals?\b", re.I)
SEPARATE_ENTRY = re.compile(r"collaboration", re.I)   # "Collaboration" has its own entry next to the day's schedule
TIME_LINE = re.compile(r"^\d{1,2}:\d{2}\s*[-–]")       # "8:20 - 10:20 Math" in an entry's description
DAY_KINDS = {"B": ("brown", "Brown day"), "G": ("gold", "Gold day"),
             "L": ("special", "Liturgy day"), "A": ("special", "Activity day")}


def _schedule_entries(d):
    entries = [ev for ev in calendars.events_between(d, d) if calendars.is_day_schedule(ev)]
    return [ev for ev in entries if not SEPARATE_ENTRY.search(ev["title"])] or entries   # collaboration only: show that


def _hours(ev):
    if ev["all_day"] or not isinstance(ev["end"], datetime):
        return ""
    return f"{_clock(ev['start'])} – {_clock(ev['end'])}"


def _off_name(title):
    """"Christmas Break - NO SCHOOL" -> "Christmas Break"; plain "NO SCHOOL" -> ""."""
    return NO_SCHOOL.sub(" ", title).strip(" -–—:")


def day(now):
    """What kind of day it is. `kind`: brown, gold, special (liturgy or activity schedule), off, or other.
    `badge` is the day code ("B1") when there is one."""
    d = now.date()
    out = {"date": d.isoformat(), "label": f"{d:%A, %B} {d.day}", "badge": None, "kind": "other",
           "title": "", "detail": "", "note": ""}
    entries = _schedule_entries(d)
    coded = next(((ev, m) for ev in entries if (m := DAY_CODE.match(ev["title"]))), None)
    off = next((ev for ev in entries if NO_SCHOOL.search(ev["title"])), None)
    if coded:
        ev, m = coded
        kind, title = DAY_KINDS[m[1][0].upper()]
        out.update(badge=m[1].upper(), kind=kind, title=title, detail=_hours(ev), note=m[2].strip())
    elif off:
        out.update(kind="off", title="No school", detail=_off_name(off["title"]))
    elif entries:   # something else on the schedule calendar: finals, a special collaboration morning
        ev = entries[0]
        times = [line.strip() for line in ev["description"].split("\n") if TIME_LINE.match(line.strip())]
        out.update(title=ev["title"], detail=_hours(ev) or (times[0] if times else ""),
                   note=times[1] if len(times) > 1 and not _hours(ev) else "")
    elif not calendars.events:
        out.update(title="Calendar unavailable", detail="The school calendar couldn't be read right now")
    elif d.weekday() >= 5:
        out.update(kind="off", title="Weekend", detail="No school")
    else:
        out.update(title="No schedule posted", detail="Nothing on the school calendar for today")
    return out


# ---------- lunch ----------
PRICE = re.compile(r"\s*[—–-]+\s*\$?(\d{1,2}\.\d{2})\s*$")   # "— $8.25", and "fries-8.25" as the cafe sometimes types it
STATION = re.compile(r"^(main entr[ée]e|[a-z ]*station|vegetarian|vegan|wrap|special|soup|grill|deli)\s*[–—-]\s*", re.I)
SIDES = re.compile(r"\s+(?:with|served|w/)\s|\s*[(,;]", re.I)   # where the dish's name ends and what comes with it starts
MAX_DISHES = 8


def dish(item):
    """One line of the cafe's menu as a short name for a phone: "Main Entrée – grilled teriyaki chicken with egg
    fried rice and sautee bok choy — $8.25" -> Grilled teriyaki chicken, $8.25. `full` keeps the cafe's own wording."""
    price = PRICE.search(item)
    text = item[:price.start()] if price else item
    station = STATION.match(text)
    name = SIDES.split(text[station.end():] if station else text, maxsplit=1)[0]
    name = re.sub(r"\s+individual$", "", name.strip(), flags=re.I).strip(" -–—")
    return {"name": name[:1].upper() + name[1:] if name else text.strip(),
            "price": f"${price[1]}" if price else "",
            "note": "Vegetarian" if station and station[1].lower().startswith("veg") else "",
            "full": item}


def lunch(now):
    items = next((s.days[now.date()][1] for s in menu.sections
                  if s.name.lower().startswith("lunch") and now.date() in s.days), [])
    return {"items": [dish(i) for i in items[:MAX_DISHES]], "url": config.MENU_URL}


# ---------- coming up ----------
MERGE_GAP_DAYS = 3   # a break is entered a week at a time: Friday's entry and Monday's are the same break


def _stretches(today):
    """Days off, finals, and liturgy/activity days still ahead (or under way) on the schedule calendar, earliest first.
    A break or finals week entered as several calendar entries comes back as one stretch."""
    out, last = [], {}
    recent = today - timedelta(days=MERGE_GAP_DAYS)   # so the weekend inside a break still counts as inside it
    ahead = sorted((ev for ev in calendars.events
                    if calendars.is_day_schedule(ev) and _day(ev["end"] or ev["start"]) >= recent),
                   key=lambda ev: _day(ev["start"]))
    for ev in ahead:
        start, end = _day(ev["start"]), _day(ev["end"] or ev["start"])
        code = DAY_CODE.match(ev["title"])
        if NO_SCHOOL.search(ev["title"]):
            key = ("off", _off_name(ev["title"]))
        elif FINALS.search(ev["title"]) and not code:
            key = ("finals", "Final Exams")
        elif code and code[1][0].upper() in "LA":
            out.append({"kind": "special", "start": start, "end": start, "code": code[1].upper(), "name": code[2].strip()})
            continue
        else:
            continue
        same = last.get(key)
        if same and (start - same["end"]).days <= MERGE_GAP_DAYS:
            same["end"] = max(same["end"], end)
        else:
            last[key] = {"kind": key[0], "start": start, "end": end, "name": key[1]}
            out.append(last[key])
    return sorted((s for s in out if s["end"] >= today), key=lambda s: s["start"])


def _short(d):
    return f"{d:%a, %b} {d.day}"


def _cap(text):
    return text[:1].upper() + text[1:]   # not str.capitalize(): that would lowercase "Tue, Mar 9"


def _back_to_school(after):
    """The first school day after a day off: the next entry with a day code (or finals)."""
    for ev in sorted((ev for ev in calendars.events if calendars.is_day_schedule(ev) and _day(ev["start"]) > after),
                     key=lambda ev: _day(ev["start"])):
        code = DAY_CODE.match(ev["title"])
        if code or FINALS.search(ev["title"]):
            what = f"{code[1].upper()} day" if code else ev["title"]
            starts = "" if ev["all_day"] else f" · starts {_clock(ev['start'])}"
            return {"date": _day(ev["start"]), "title": "Back to school", "detail": what + starts}
    return None


def coming_up(now, limit=3):
    """The next few things worth knowing about on the school schedule: [{date, title, detail, days_away}]."""
    today, rows = now.date(), []
    for s in _stretches(today):
        through = f"through {_short(s['end'])}" if s["end"] > s["start"] else ""
        if s["start"] <= today:   # already under way: the day card says so. For a day off, say when school is back.
            back = _back_to_school(s["end"]) if s["kind"] == "off" else None
            if back:
                rows.append(back)
            continue
        if s["kind"] == "special":
            kind = "liturgy" if s["code"][0] == "L" else "activity"
            rows.append({"date": s["start"], "title": f"{s['code']} {kind} day", "detail": s["name"] or "Special schedule"})
        elif s["kind"] == "off":
            detail = f"No school {through}".strip() if s["name"] else _cap(through) or f"{s['start']:%A}"
            rows.append({"date": s["start"], "title": s["name"] or "No school", "detail": detail})
        else:
            rows.append({"date": s["start"], "title": s["name"], "detail": _cap(through) or f"{s['start']:%A}"})
    rows.sort(key=lambda r: r["date"])
    return [{"date": r["date"].isoformat(), "title": r["title"], "detail": r["detail"],
             "days_away": (r["date"] - today).days} for r in rows[:limit]]


def calendar_url():
    """The school's public Google calendars as a page to open (the same ones sfMate reads as .ics feeds)."""
    ids = [m[1] for url in config.CALENDAR_ICS_URLS if (m := re.search(r"/calendar/ical/([^/]+)/public/", url))]
    if not ids:
        return ""
    return ("https://calendar.google.com/calendar/embed?" + "&".join(f"src={i}" for i in ids)
            + f"&ctz={quote(config.SCHOOL_TIMEZONE, safe='')}&mode=AGENDA")


# ---------- the announcement lines ----------
LABELS = {"daytype_birthdays": "Birthdays", "highlights": "Highlights", "happening_today": "Happening today",
          "activities": "Activities", "clubs_events": "Clubs & events", "affinity": "Affinity groups",
          "mission_ministry": "Mission & ministry", "athletics": "Athletics", "counseling": "Counseling",
          "library": "Library"}
WHOLE_EMAIL = "all"      # the email's sections weren't recognized: one line for all of it, shown to everyone
VERSION = "v1"           # bump to rewrite the lines already saved (after changing the instructions below)
RETRY_AFTER = 600        # seconds before trying again after the model didn't answer
SECTION_CHARS = 6000
MAX_LINE_CHARS = 220

LINE_INSTRUCTIONS = (
    "You write the one-line version of one section of the Saint Francis High School Daily Announcements, for the Today "
    "screen of the students' app. Answer with one plain sentence of at most 28 words: no markdown, no emoji, no "
    "quotation marks, no greeting, no \"this section\". Use only what the section says and never add a fact. "
    "If the section only points to a link or a page without saying what's there, or has nothing a student needs to "
    "know, answer with exactly: NONE")
BIRTHDAY_TASK = ("Wish today's birthdays by name, like: Happy birthday to Isla Jordan and Taegan Miller! Leave out the "
                 "date and the day type. If no names are listed, answer NONE.")
SECTION_TASK = ("Say what a student most needs to know from it today. Name the club, team, or event, with the day, "
                "time, and place if given. If it has several items, fit in the two or three that are soonest or matter "
                "most, and leave the rest out.")

_lock = threading.Lock()
_writing = set()    # email ids being written right now
_failed = {}        # email id -> when the model last failed on it


def _line_messages(key, heading, body):
    task = BIRTHDAY_TASK if key == "daytype_birthdays" else SECTION_TASK
    name = "the whole email" if key is None else f"the \"{heading or LABELS.get(key, key)}\" section"
    return [{"role": "system", "content": LINE_INSTRUCTIONS},
            {"role": "user", "content": f"Here is {name}:\n\n{body[:SECTION_CHARS]}\n\n{task}"}]


def tidy_line(text):
    """The model's answer as one clean line, or "" if it said there's nothing to say."""
    line = next((part.strip() for part in text.split("\n") if part.strip()), "")
    line = re.sub(r"^[\s•*\-–—\d.)]+(?=[A-Za-z\"“'])", "", line)   # a leading bullet or "1."
    line = " ".join(line.replace("**", "").replace("__", "").strip("\"“”' ").split())
    if not line or re.match(r"^none\b", line, re.I):
        return ""
    if len(line) > MAX_LINE_CHARS:
        line = line[:MAX_LINE_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return line


def write_lines(ann):
    """Asks the model for one line per section. Raises llm.LLMError if it didn't answer for any section."""
    lines = []
    for key, heading, body in announcements.split_sections(ann["text"]):
        text = tidy_line(llm.complete(_line_messages(key, heading, body), max_tokens=90, temperature=0.2, allow_empty=True))
        if text:
            lines.append({"topic": key or WHOLE_EMAIL, "text": text})
    return lines


def _row_id(ann):
    return f"{ann['id']}#{VERSION}"[:512]


def saved_lines(ann):
    with db.engine.connect() as conn:
        found = conn.execute(sa.select(db.announcement_lines.c.lines)
                             .where(db.announcement_lines.c.id == _row_id(ann))).scalar()
    return json.loads(found) if found is not None else None


def _write_and_save(ann):
    try:
        lines = write_lines(ann)
        try:
            with db.engine.begin() as conn:
                conn.execute(db.announcement_lines.insert().values(id=_row_id(ann), lines=json.dumps(lines),
                                                                   created_at=time.time()))
        except sa.exc.IntegrityError:
            pass   # written twice at the same moment; the first one saved wins
        log.info("announcement lines for %s: %d written", ann["label"], len(lines))
    except Exception as e:
        log.error("couldn't write the announcement lines for %s: %s: %s", ann["label"], type(e).__name__, e)
        with _lock:
            _failed[ann["id"]] = time.monotonic()
    finally:
        with _lock:
            _writing.discard(ann["id"])


def _in_background(work):
    threading.Thread(target=work, daemon=True, name="announcement-lines").start()


def _start_writing(ann):
    """True if the lines are being written (now, or already). False while waiting to retry after a failure."""
    with _lock:
        if ann["id"] in _writing:
            return True
        if not config.LLM_BASE_URL or time.monotonic() - _failed.get(ann["id"], float("-inf")) < RETRY_AFTER:
            return False
        _writing.add(ann["id"])
    _in_background(lambda: _write_and_save(ann))
    return True


def announcement_lines(profile, now):
    """{"state": "none" (no email today) | "writing" | "unavailable" | "ready", "lines": [{topic, label, text}]}."""
    ann = announcements.for_date(now.date(), exact=True)[0]
    if not ann:
        return {"state": "none", "lines": []}
    saved = saved_lines(ann)
    if saved is None:
        return {"state": "writing" if _start_writing(ann) else "unavailable", "lines": []}
    wanted = set(prompts.announcement_prefs(profile)) | {WHOLE_EMAIL}
    return {"state": "ready", "lines": [{"topic": line["topic"], "label": LABELS.get(line["topic"], "Today"),
                                         "text": line["text"]} for line in saved if line["topic"] in wanted]}


# ---------- the page ----------
def page(profile, school_member, now):
    """Everything the Today screen shows, except the student's own reminders. The Daily Announcements are for school
    accounts only, so everyone else gets None there."""
    return {"now": now.isoformat(timespec="seconds"),
            "day": day(now),
            "lunch": lunch(now),
            "announcements": announcement_lines(profile, now) if school_member else None,
            "coming_up": coming_up(now),
            "calendar_url": calendar_url()}
