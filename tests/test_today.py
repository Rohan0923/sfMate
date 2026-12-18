"""The iPhone app's Today page: GET /today and app/today.py."""
from datetime import datetime

import pytest

from app import announcements, calendars, db, llm, menu, prompts, today
from tests.conftest import rows
from tests.test_announcements import SAMPLE
from tests.test_calendars import NOW, TZ, feeds, ics   # noqa: F401  (feeds is a fixture; NOW is Mon Oct 5, 2026, a B2 day)
from tests.test_schedule import cal   # noqa: F401  (adds the rest of the school year)

YEAR = ics(   # how the school really enters things: a break a week at a time, collaboration as its own entry
    "SFHS School Schedule",
    "DTSTART:20261214T170000Z\r\nDTEND:20261214T190000Z\r\nSUMMARY:Special Collaboration",
    "DTSTART;VALUE=DATE:20261215\r\nDTEND;VALUE=DATE:20261216\r\nSUMMARY:Final Exams\r\n"
    "DESCRIPTION:Final Exam Schedule<br>8:20 - 10:20 Science I<br>10:45 - 12:45 Science II / Design<br><br>Get Full Finals Schedule",
    "DTSTART;VALUE=DATE:20261216\r\nDTEND;VALUE=DATE:20261217\r\nSUMMARY:Final Exams",
    "DTSTART;VALUE=DATE:20261217\r\nDTEND;VALUE=DATE:20261218\r\nSUMMARY:Final Exams",
    "DTSTART;VALUE=DATE:20261218\r\nDTEND;VALUE=DATE:20261219\r\nSUMMARY:Christmas Break - NO SCHOOL",
    "DTSTART;VALUE=DATE:20261221\r\nDTEND;VALUE=DATE:20261226\r\nSUMMARY:Christmas Break - NO SCHOOL",
    "DTSTART;VALUE=DATE:20261228\r\nDTEND;VALUE=DATE:20270102\r\nSUMMARY:Christmas Break - NO SCHOOL",
    "DTSTART;VALUE=DATE:20270104\r\nDTEND;VALUE=DATE:20270107\r\nSUMMARY:Christmas Break - NO SCHOOL",
    "DTSTART:20270107T155500Z\r\nDTEND:20270107T165500Z\r\nSUMMARY:Collaboration",
    "DTSTART:20270107T170000Z\r\nDTEND:20270107T223000Z\r\nSUMMARY:G1",
    "DTSTART:20270108T160500Z\r\nDTEND:20270108T223000Z\r\nSUMMARY:B1",
    "DTSTART:20270113T162000Z\r\nDTEND:20270113T223000Z\r\nSUMMARY:A1 - Emergency Drill",
    "DTSTART;VALUE=DATE:20270118\r\nDTEND;VALUE=DATE:20270119\r\nSUMMARY:Martin Luther King Jr. Holiday - NO SCHOOL",
    "DTSTART:20270210T160500Z\r\nDTEND:20270210T223000Z\r\nSUMMARY:L2 - Ash Wednesday Liturgy",
    "DTSTART;VALUE=DATE:20270308\r\nDTEND;VALUE=DATE:20270310\r\nSUMMARY:NO SCHOOL",
)


def at(month, day, year=2026, hour=10):
    return datetime(year, month, day, hour, 42, tzinfo=TZ)


@pytest.fixture
def year(feeds, monkeypatch):   # noqa: F811
    feeds.clear()
    feeds["https://cal/year.ics"] = YEAR
    from app import config
    monkeypatch.setattr(config, "CALENDAR_ICS_URLS", ["https://cal/year.ics"])
    monkeypatch.setattr(calendars, "school_today", lambda: at(12, 14).date())
    calendars.refresh()


# ---------- the day ----------
def test_a_brown_day(cal):   # noqa: F811
    assert today.day(NOW) == {"date": "2026-10-05", "label": "Monday, October 5", "badge": "B2", "kind": "brown",
                              "title": "Brown day", "detail": "8:05 AM – 2:30 PM", "note": ""}


@pytest.mark.parametrize("now,expected", [
    (at(1, 7, 2027), ("G1", "gold", "Gold day", "9:00 AM – 2:30 PM", "")),            # not the collaboration before it
    (at(1, 13, 2027), ("A1", "special", "Activity day", "8:20 AM – 2:30 PM", "Emergency Drill")),
    (at(2, 10, 2027), ("L2", "special", "Liturgy day", "8:05 AM – 2:30 PM", "Ash Wednesday Liturgy")),
    (at(12, 18), (None, "off", "No school", "Christmas Break", "")),
    (at(3, 8, 2027), (None, "off", "No school", "", "")),
    (at(12, 19), (None, "off", "Weekend", "No school", "")),
    (at(12, 15), (None, "other", "Final Exams", "8:20 - 10:20 Science I", "10:45 - 12:45 Science II / Design")),
    (at(12, 14), (None, "other", "Special Collaboration", "9:00 AM – 11:00 AM", "")),   # nothing else that day
    (at(1, 12, 2027), (None, "other", "No schedule posted", "Nothing on the school calendar for today", "")),
])
def test_every_kind_of_day(year, now, expected):
    day = today.day(now)
    assert (day["badge"], day["kind"], day["title"], day["detail"], day["note"]) == expected


def test_no_calendar_loaded_says_so():
    assert today.day(NOW)["title"] == "Calendar unavailable"
    assert today.coming_up(NOW) == [] and today.calendar_url() == ""


# ---------- lunch ----------
@pytest.mark.parametrize("item,name,price,note", [
    ("BBQ Chicken Pizza Individual — $5.50", "BBQ Chicken Pizza", "$5.50", ""),
    ("Main Entrée – grilled teriyaki chicken with egg fried rice and sautee bok choy — $8.25", "Grilled teriyaki chicken", "$8.25", ""),
    ("Main Entrée – tostadas de tinga (pulled chipotle braised chicken) with lettuce — $8.25", "Tostadas de tinga", "$8.25", ""),
    ("Global International Station - Mexican Birria (barbacoa) served with Spanish rice — $8.25", "Mexican Birria", "$8.25", ""),
    ("Global International Station - beef gyro on pita bread with tzatziki sauce and fries-8.25", "Beef gyro on pita bread", "$8.25", ""),
    ("Special Station-soft taco with Spanish rice — $8.25", "Soft taco", "$8.25", ""),
    ("Vegetarian - high protein buddha bowl — $8.25", "High protein buddha bowl", "$8.25", "Vegetarian"),
    ("Wrap-chicken caesar wrap — $5.75", "Chicken caesar wrap", "$5.75", ""),
    ("Stir-fry noodles", "Stir-fry noodles", "", ""),   # a hyphen inside a name isn't a station
])
def test_a_menu_line_becomes_a_short_dish(item, name, price, note):
    assert today.dish(item) == {"name": name, "price": price, "note": note, "full": item}


def test_lunch_is_todays_lunch_section_only():
    menu.sections = [menu.Section("Breakfast", days={NOW.date(): ("Chef’s Table Features", ["French Toast"])}),
                     menu.Section("Lunch", days={NOW.date(): ("", ["Main Entrée – tri tip with rice — $8.25", "Wrap-BLT wrap — $5.75"]),
                                                 at(10, 6).date(): ("", ["Pizza — $5.50"])})]
    assert [d["name"] for d in today.lunch(NOW)["items"]] == ["Tri tip", "BLT wrap"]
    assert today.lunch(at(10, 7))["items"] == []   # no menu posted for that day


# ---------- coming up ----------
def test_coming_up_is_the_next_special_days_and_days_off(cal):   # noqa: F811
    assert today.coming_up(NOW) == [
        {"date": "2026-10-12", "title": "No school", "detail": "Monday", "days_away": 7},
        {"date": "2026-10-30", "title": "A1 activity day", "detail": "Interfaith Prayer Service", "days_away": 25},
        {"date": "2026-11-04", "title": "L1 liturgy day", "detail": "Mass of All Saints", "days_away": 30}]


def test_a_break_entered_week_by_week_is_one_row(year):
    assert today.coming_up(at(12, 14)) == [
        {"date": "2026-12-15", "title": "Final Exams", "detail": "Through Thu, Dec 17", "days_away": 1},
        {"date": "2026-12-18", "title": "Christmas Break", "detail": "No school through Wed, Jan 6", "days_away": 4},
        {"date": "2027-01-13", "title": "A1 activity day", "detail": "Emergency Drill", "days_away": 30}]
    assert today.coming_up(at(2, 11, 2027))[0] == {"date": "2027-03-08", "title": "No school", "detail": "Through Tue, Mar 9",
                                                   "days_away": 25}


@pytest.mark.parametrize("now", [at(12, 18), at(12, 19), at(12, 27), at(1, 6, 2027)])   # a weekday, weekends, the last day
def test_during_a_break_the_first_row_is_when_school_is_back(year, now):
    first = today.coming_up(now)[0]
    assert (first["date"], first["title"], first["detail"]) == ("2027-01-07", "Back to school", "G1 day · starts 9:00 AM")
    assert first["days_away"] == (datetime(2027, 1, 7).date() - now.date()).days


def test_the_calendar_page_is_the_same_google_calendars(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "CALENDAR_ICS_URLS", ["https://calendar.google.com/calendar/ical/abc%40group.calendar.google.com/public/basic.ics",
                                                      "https://calendar.google.com/calendar/ical/def%40group.calendar.google.com/public/basic.ics"])
    assert today.calendar_url() == ("https://calendar.google.com/calendar/embed?src=abc%40group.calendar.google.com"
                                    "&src=def%40group.calendar.google.com&ctz=America%2FLos_Angeles&mode=AGENDA")


# ---------- the announcement lines ----------
@pytest.fixture
def email(monkeypatch):
    """Today's Daily Announcements are in, the model is "configured", and background work runs right away."""
    from app import config
    ann = {"id": "<today@sfhs.com>", "sent": prompts.school_now(), "label": "today", "text": SAMPLE}
    announcements.announcements = [ann]
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://model.test/v1")
    monkeypatch.setattr(today, "_in_background", lambda work: work())
    today._writing.clear()
    today._failed.clear()
    return ann


@pytest.mark.parametrize("answer,line", [
    ("Happy birthday to Isla Jordan and Taegan Miller!", "Happy birthday to Isla Jordan and Taegan Miller!"),
    ("- **Chess** meets at both lunches.\nAlso DECA.", "Chess meets at both lunches."),
    ('"DECA board applications are due today."', "DECA board applications are due today."),
    ("NONE", ""), ("None.", ""), ("", ""),
])
def test_the_models_answer_becomes_one_clean_line(answer, line):
    assert today.tidy_line(answer) == line


def test_a_line_that_runs_long_is_cut_at_a_word():
    line = today.tidy_line("word " * 80)
    assert line.endswith("word…") and len(line) <= today.MAX_LINE_CHARS + 1


def test_lines_are_written_once_and_shown_by_topic(client, make_user, fake_llm, email):
    sections = announcements.split_sections(SAMPLE)
    fake_llm.queue = [[f"Line about {key}."] if key != "library" else ["NONE"] for key, _, _ in sections]
    h = make_user()
    first = client.get("/today", headers=h).json()["announcements"]
    assert first == {"state": "writing", "lines": []} and len(fake_llm.calls) == len(sections)   # one request per section
    assert "Wish today's birthdays by name" in fake_llm.calls[0][1]["content"]
    assert sections[1][2][:200] in fake_llm.calls[1][1]["content"] and "Wish today's" not in fake_llm.calls[1][1]["content"]

    ready = client.get("/today", headers=h).json()["announcements"]
    assert ready["state"] == "ready"
    assert [line["topic"] for line in ready["lines"]] == [key for key, _, _ in sections if key != "library"]   # NONE: no line
    assert ready["lines"][0] == {"topic": "daytype_birthdays", "label": "Birthdays", "text": "Line about daytype_birthdays."}
    assert len(fake_llm.calls) == len(sections) and len(rows(db.announcement_lines)) == 1   # saved: the model isn't asked again

    r = client.post("/profile", json={"first_name": "Rohan", "grade": 11, "announcements": ["athletics", "happening_today"]}, headers=h)
    assert r.status_code == 200
    mine = client.get("/today", headers=h).json()["announcements"]["lines"]
    assert [line["label"] for line in mine] == ["Happening today", "Athletics"]   # only their topics, in email order
    assert len(fake_llm.calls) == len(sections)


def test_only_school_accounts_get_announcement_lines(client, make_user, fake_llm, email):
    page = client.get("/today", headers=make_user("guest", "guest@gmail.com")).json()
    assert page["announcements"] is None and fake_llm.calls == []


def test_no_email_today_means_no_model(client, make_user, fake_llm, email):
    announcements.announcements = []
    assert client.get("/today", headers=make_user()).json()["announcements"] == {"state": "none", "lines": []}
    assert fake_llm.calls == []


def test_a_model_failure_is_retried_later_not_on_every_open(client, make_user, fake_llm, email, monkeypatch):
    h = make_user()
    fake_llm.fail = True
    assert client.get("/today", headers=h).json()["announcements"]["state"] == "writing"
    tried = len(fake_llm.calls)
    assert tried == 1 and rows(db.announcement_lines) == []   # stopped at the first section that failed; nothing half-saved
    assert client.get("/today", headers=h).json()["announcements"] == {"state": "unavailable", "lines": []}
    assert len(fake_llm.calls) == tried   # waiting out RETRY_AFTER

    fake_llm.fail = False
    monkeypatch.setattr(today, "RETRY_AFTER", 0)
    assert client.get("/today", headers=h).json()["announcements"]["state"] == "writing"
    assert client.get("/today", headers=h).json()["announcements"]["state"] == "ready"


def test_an_email_with_no_recognized_sections_gets_one_line_for_everyone(client, make_user, fake_llm, email):
    email["text"] = "Rally schedule tomorrow. Wear your class colors."
    fake_llm.queue = [["Rally schedule tomorrow, so wear your class colors."]]
    h = make_user()
    client.post("/profile", json={"first_name": "Rohan", "announcements": ["library"]}, headers=h)
    client.get("/today", headers=h)
    assert client.get("/today", headers=h).json()["announcements"]["lines"] == [
        {"topic": "all", "label": "Today", "text": "Rally schedule tomorrow, so wear your class colors."}]


# ---------- the page ----------
def test_today_needs_login(client):
    assert client.get("/today").status_code == 401


def test_the_page_puts_it_all_together_without_the_model(client, make_user, fake_llm, cal, monkeypatch):   # noqa: F811
    monkeypatch.setattr(prompts, "school_now", lambda: NOW)
    menu.sections = [menu.Section("Lunch", days={NOW.date(): ("", ["Main Entrée – tri tip with rice — $8.25"])})]
    page = client.get("/today", headers=make_user()).json()
    assert page["now"] == "2026-10-05T09:30:00-07:00"
    assert page["day"]["badge"] == "B2" and page["day"]["title"] == "Brown day"
    assert page["lunch"]["items"] == [{"name": "Tri tip", "price": "$8.25", "note": "", "full": "Main Entrée – tri tip with rice — $8.25"}]
    assert page["announcements"] == {"state": "none", "lines": []}
    assert [row["title"] for row in page["coming_up"]] == ["No school", "A1 activity day", "L1 liturgy day"]
    assert fake_llm.calls == []


def test_deleting_nothing_else_breaks(client, make_user, email, fake_llm):
    """The saved lines belong to the email, not to a student: deleting an account leaves them for everyone else."""
    h = make_user()
    client.get("/today", headers=h)
    assert client.delete("/account", headers=h).status_code == 200
    assert len(rows(db.announcement_lines)) == 1
