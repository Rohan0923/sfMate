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
