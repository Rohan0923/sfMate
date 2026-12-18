"""The student's own reminders: /my/reminders and app/my.py."""
from datetime import datetime, timedelta

import pytest

from app import db, my
from tests.conftest import rows

TZ = my.SCHOOL_TZ


def soon(**delta):
    return (datetime.now(TZ) + timedelta(**delta)).isoformat(timespec="seconds")


def make_due(reminder_id):   # as if its time came a minute ago
    with db.engine.begin() as conn:
        conn.execute(db.my_reminders.update().where(db.my_reminders.c.id == reminder_id)
                     .values(due_at=(datetime.now(TZ) - timedelta(minutes=1)).timestamp()))


def test_reminders_need_login(client):
    assert client.get("/my/reminders").status_code == 401
    assert client.post("/my/reminders", json={"text": "x", "due_at": soon(hours=1)}).status_code == 401


def test_add_list_finish_and_delete(client, make_user):
    h = make_user()
    empty = client.get("/my/reminders", headers=h).json()
    assert datetime.now(TZ) - datetime.fromisoformat(empty.pop("now")) < timedelta(minutes=1)   # school time, for "Today" labels
    assert empty == {"due": [], "upcoming": [], "done": []}
    later = client.post("/my/reminders", json={"text": "  Bring   cleats ", "due_at": soon(days=2)}, headers=h).json()
    first = client.post("/my/reminders", json={"text": "Email Mr. K", "due_at": soon(hours=1)}, headers=h).json()
    assert later["text"] == "Bring cleats" and later["due"] is False and later["done_at"] is None
    listed = client.get("/my/reminders", headers=h).json()
    assert [r["text"] for r in listed["upcoming"]] == ["Email Mr. K", "Bring cleats"] and listed["due"] == []   # earliest first

    make_due(first["id"])
    listed = client.get("/my/reminders", headers=h).json()
    assert [r["text"] for r in listed["due"]] == ["Email Mr. K"] and [r["text"] for r in listed["upcoming"]] == ["Bring cleats"]

    done = client.patch(f"/my/reminders/{first['id']}", json={"done": True}, headers=h).json()
    assert done["done_at"] and done["due"] is False
    listed = client.get("/my/reminders", headers=h).json()
    assert listed["due"] == [] and [r["text"] for r in listed["done"]] == ["Email Mr. K"]
    assert client.patch(f"/my/reminders/{first['id']}", json={"done": False}, headers=h).json()["due"] is True   # un-ticked

    assert client.delete(f"/my/reminders/{later['id']}", headers=h).json() == {"ok": True}
    assert client.delete(f"/my/reminders/{later['id']}", headers=h).status_code == 404
    assert [r["text"] for r in rows(db.my_reminders)] == ["Email Mr. K"]


def test_edit_and_snooze(client, make_user):
    h = make_user()
    r = client.post("/my/reminders", json={"text": "Turn in the form", "due_at": soon(hours=1)}, headers=h).json()
    make_due(r["id"])
    edited = client.patch(f"/my/reminders/{r['id']}", json={"text": "Turn in the field trip form"}, headers=h).json()
    assert edited["text"] == "Turn in the field trip form" and edited["due"] is True   # only the text changed
    hour = client.patch(f"/my/reminders/{r['id']}", json={"snooze": "hour"}, headers=h).json()
    wait = datetime.fromisoformat(hour["due_at"]) - datetime.now(TZ)
    assert hour["due"] is False and timedelta(minutes=59) < wait <= timedelta(hours=1)
    tomorrow = datetime.fromisoformat(client.patch(f"/my/reminders/{r['id']}", json={"snooze": "tomorrow"}, headers=h).json()["due_at"])
    assert (tomorrow.date(), tomorrow.hour, tomorrow.minute) == (datetime.now(TZ).date() + timedelta(days=1), 7, 0)
    client.patch(f"/my/reminders/{r['id']}", json={"done": True}, headers=h)
    moved = client.patch(f"/my/reminders/{r['id']}", json={"due_at": soon(days=3)}, headers=h).json()
    assert moved["done_at"] is None   # a new time brings a finished reminder back
    assert client.patch(f"/my/reminders/{r['id']}", json={"snooze": "forever"}, headers=h).status_code == 400


def test_a_time_without_an_offset_is_school_time(client, make_user):
    h = make_user()
    day = datetime.now(TZ).date() + timedelta(days=3)
    r = client.post("/my/reminders", json={"text": "Bring cleats", "due_at": f"{day}T07:00"}, headers=h).json()   # the page's date-time field
    assert datetime.fromisoformat(r["due_at"]) == datetime(day.year, day.month, day.day, 7, tzinfo=TZ)
    utc = client.post("/my/reminders", json={"text": "Call home", "due_at": f"{day}T20:00:00Z"}, headers=h).json()
    assert datetime.fromisoformat(utc["due_at"]).utcoffset() == datetime(day.year, day.month, day.day, 12, tzinfo=TZ).utcoffset()


@pytest.mark.parametrize("body,says", [
    ({"text": "   ", "due_at": soon(days=1)}, "Write what to remind you about"),
    ({"text": "x" * 201, "due_at": soon(days=1)}, "under 200 characters"),
    ({"text": "x", "due_at": "next tuesday"}, "Pick a date and time"),
    ({"text": "x", "due_at": "2020-01-01T07:00"}, "already passed"),
    ({"text": "x", "due_at": "2099-01-01T07:00"}, "too far away"),
])
def test_what_gets_turned_away(client, make_user, body, says):
    r = client.post("/my/reminders", json=body, headers=make_user())
    assert r.status_code == 400 and says in r.json()["detail"]
    assert rows(db.my_reminders) == []


def test_at_most_50_at_a_time(client, make_user, monkeypatch):
    monkeypatch.setattr(my, "MAX_ACTIVE", 2)
    h = make_user()
    ids = [client.post("/my/reminders", json={"text": f"r{i}", "due_at": soon(hours=1)}, headers=h).json()["id"] for i in range(2)]
    full = client.post("/my/reminders", json={"text": "one more", "due_at": soon(hours=1)}, headers=h)
    assert full.status_code == 400 and "already have 2 reminders" in full.json()["detail"]
    client.patch(f"/my/reminders/{ids[0]}", json={"done": True}, headers=h)   # finishing one makes room
    assert client.post("/my/reminders", json={"text": "one more", "due_at": soon(hours=1)}, headers=h).status_code == 200


def test_reminders_are_private(client, make_user):
    rohan, maya = make_user(), make_user("maya", "maya@sfhs.com")
    r = client.post("/my/reminders", json={"text": "Rohan's", "due_at": soon(hours=1)}, headers=rohan).json()
    assert client.get("/my/reminders", headers=maya).json()["upcoming"] == []
    assert client.patch(f"/my/reminders/{r['id']}", json={"text": "Maya's now"}, headers=maya).status_code == 404
    assert client.delete(f"/my/reminders/{r['id']}", headers=maya).status_code == 404
    assert [x["text"] for x in rows(db.my_reminders)] == ["Rohan's"]


def test_old_finished_reminders_are_cleared_out_and_deleting_the_account_takes_the_rest(client, make_user):
    h = make_user()
    old = client.post("/my/reminders", json={"text": "long done", "due_at": soon(hours=1)}, headers=h).json()
    recent = client.post("/my/reminders", json={"text": "done last week", "due_at": soon(hours=1)}, headers=h).json()
    with db.engine.begin() as conn:
        for rid, days in ((old["id"], 31), (recent["id"], 8)):
            conn.execute(db.my_reminders.update().where(db.my_reminders.c.id == rid)
                         .values(done_at=(datetime.now(TZ) - timedelta(days=days)).timestamp()))
    assert client.get("/my/reminders", headers=h).json()["done"] == []   # shown for a week
    client.post("/my/reminders", json={"text": "new", "due_at": soon(hours=1)}, headers=h)
    assert sorted(r["text"] for r in rows(db.my_reminders)) == ["done last week", "new"]   # kept for a month
    assert client.delete("/account", headers=h).status_code == 200
    assert rows(db.my_reminders) == []


# ---------- from the chat ----------
NOW = datetime(2026, 11, 30, 14, 0, tzinfo=TZ)   # Monday, 2 PM


def at(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


@pytest.mark.parametrize("message,text,when,timed", [
    ("remind me to bring cleats tomorrow at 7am", "Bring cleats", at(12, 1, 7), True),
    ("Remind me to email Mr. K about the lab on Friday at 3", "Email Mr. K about the lab", at(12, 4, 15), True),
    ("can you remind me tomorrow to turn in the field trip form?", "Turn in the field trip form", at(12, 1, 7), False),   # no time: 7 AM
    ("set a reminder for dec 4 at 7:30 to pack lunch", "Pack lunch", at(12, 4, 7, 30), True),
    ("remind me in 20 minutes to check the oven", "Check the oven", at(11, 30, 14, 20), True),
    ("remind me in an hour to call mom", "Call mom", at(11, 30, 15), True),
    ("remind me in half an hour to call mom", "Call mom", at(11, 30, 14, 30), True),
    ("remind me to call mom at 5", "Call mom", at(11, 30, 17), True),                      # the next 5 o'clock
    ("remind me at 9 to start homework", "Start homework", at(11, 30, 21), True),          # ...and the next 9
    ("remind me at 1 to eat", "Eat", at(12, 1, 1), True),                                  # literally the next one; the reply says the time
    ("remind me at 1pm to eat", "Eat", at(12, 1, 13), True),                               # 1 PM has passed today
    ("remind me tonight to study for chem", "Study for chem", at(11, 30, 19), True),
    ("remind me tomorrow morning to bring my PE clothes", "Bring my PE clothes", at(12, 1, 7), True),
    ("remind me tomorrow morning at 8 to stretch", "Stretch", at(12, 1, 8), True),
    ("remind me friday night at 8 to pack", "Pack", at(12, 4, 20), True),
    ("tomorrow remind me to bring $5 at lunch", "Bring $5", at(12, 1, 12), True),
    ("Reminder: dentist at 4pm tomorrow", "Dentist", at(12, 1, 16), True),
    ("remind me that I have a quiz next tuesday", "I have a quiz", at(12, 8, 7), False),
    ("remind me to read chapter 5 by 9 tomorrow", "Read chapter 5", at(12, 1, 9), True),
    ("remind me to study for Friday's test on thursday at 6pm", "Study for Friday's test", at(12, 3, 18), True),
    ("remind me to turn in the form after school", "Turn in the form", at(11, 30, 15), True),
    ("remind me on 12/15 at 15:00 to register", "Register", at(12, 15, 15), True),
    ("please remind me to submit my essay by 11:59pm tonight, thanks", "Submit my essay", at(11, 30, 23, 59), True),
    ("remind me to bring 3 pencils friday", "Bring 3 pencils", at(12, 4, 7), False),      # a number that isn't a time
    ("remind me about the dance friday", "The dance", at(12, 4, 7), False),
    ("remind me to bring cleats", "Bring cleats", None, False),
    ("remind me to study for tomorrow's quiz", "Study for tomorrow's quiz", None, False),  # the quiz is tomorrow; when to remind isn't said
    ("remind me tomorrow at 3", "", at(12, 1, 15), True),
])
def test_reading_a_reminder_request(message, text, when, timed):
    got = my.read_request(message, NOW)
    assert (got["text"], got["when"], got["timed"]) == (text, when, timed)


def ask(client, h, message, history=()):
    from tests.test_app import sse_events
    events = sse_events(client.post("/chat", json={"message": message, "history": list(history)}, headers=h).text)
    assert events[0] == {"sources": []} and events[-1] == {"done": True}
    return "".join(e.get("delta", "") for e in events)


def test_chat_sets_a_reminder_without_the_model(client, make_user, fake_llm):
    h = make_user()
    reply = ask(client, h, "remind me to bring cleats tomorrow")
    assert "**Bring cleats**" in reply and "at 7:00 AM" in reply and "You didn't say a time, so I picked 7:00 AM." in reply
    assert "My page" in reply and "no phone notifications yet" in reply
    (saved,) = client.get("/my/reminders", headers=h).json()["upcoming"]
    due = datetime.fromisoformat(saved["due_at"])
    assert saved["text"] == "Bring cleats" and (due.date(), due.hour) == (datetime.now(TZ).date() + timedelta(days=1), 7)
    assert fake_llm.calls == [] and rows(db.usage) == []   # no model, and it didn't use up a message
    listed = ask(client, h, "what are my reminders?")
    assert "- **Bring cleats**: tomorrow (" in listed and fake_llm.calls == []
    assert "My page" in ask(client, h, "delete my reminder") and fake_llm.calls == []


def test_chat_asks_when_and_reads_the_answer(client, make_user, fake_llm):
    h = make_user()
    question = ask(client, h, "remind me to call home")
    assert question.startswith("When should I remind you?") and rows(db.my_reminders) == []
    history = [{"role": "user", "content": "remind me to call home"}, {"role": "assistant", "content": question}]
    reply = ask(client, h, "tomorrow at 5pm", history)
    assert "**Call home**" in reply and "at 5:00 PM" in reply and "picked" not in reply
    assert [r["text"] for r in rows(db.my_reminders)] == ["Call home"] and fake_llm.calls == []
    client.post("/chat", json={"message": "never mind", "history": history}, headers=h)   # not an answer to "when": a message for the model
    assert len(fake_llm.calls) > 0 and len(rows(db.my_reminders)) == 1


def test_chat_explains_what_it_cant_do(client, make_user, fake_llm):
    h = make_user()
    assert "repeating reminders" in ask(client, h, "remind me every monday to bring cleats")
    assert 'like "remind me to bring cleats tomorrow at 7am"' in ask(client, h, "how do I set a reminder?")
    assert "already passed" in ask(client, h, "remind me yesterday at 3pm to call home")
    assert ask(client, h, "what are my reminders").startswith("You don't have any reminders right now.")
    assert rows(db.my_reminders) == [] and fake_llm.calls == []


@pytest.mark.parametrize("question", ["remind me what the dress code is", "remind me when the dance is",
                                      "remind me about the dress code", "can you remind me how many credits I need?"])
def test_questions_that_say_remind_still_go_to_the_model(client, make_user, fake_llm, question):
    h = make_user()
    client.post("/chat", json={"message": question}, headers=h)
    assert len(fake_llm.calls) > 0 and rows(db.my_reminders) == [] and rows(db.usage)[0]["count"] == 1

