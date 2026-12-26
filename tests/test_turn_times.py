import sqlite3

import agent.call as call_module
from agent.desk import Desk
from agent.owner import owner_page
from fake_model import FakeModel
from test_call import Line, run


def test_turn_times_are_stored(desk):
    async def go():
        line = Line(desk, FakeModel(["Hi."], ["Again."]))
        await line.setup()
        await line.say("hello")
        await line.say("hello again")
        await line.hang_up()
    run(go())
    rows = desk.db.execute("SELECT first_sound_ms, first_words_ms FROM turn_times ORDER BY rowid").fetchall()
    assert len(rows) == 2
    for row in rows:
        assert row["first_sound_ms"] >= 0 and row["first_words_ms"] >= 0
        assert row["first_sound_ms"] == row["first_words_ms"]


def test_filler_is_first_sound_not_first_words(desk, monkeypatch):
    async def go():
        monkeypatch.setattr(call_module, "FILLER_AFTER", 0.02)
        line = Line(desk, FakeModel(["Hello there now."], delay=0.04))
        await line.setup()
        await line.say("hi")
        assert line.words == "One moment. Hello there now."
        await line.hang_up()
    run(go())
    row = desk.db.execute("SELECT * FROM turn_times").fetchone()
    assert row["first_sound_ms"] >= 10 and row["first_words_ms"] >= 80
    assert row["first_words_ms"] > row["first_sound_ms"]


def test_gas_turn_is_timed(desk):
    async def go():
        line = Line(desk, FakeModel())
        await line.setup()
        await line.say("I smell gas")
        await line.hang_up()
    run(go())
    row = desk.db.execute("SELECT * FROM turn_times").fetchone()
    assert row["first_sound_ms"] >= 0 and row["first_words_ms"] >= 0


def test_owner_shows_turn_times_for_the_last_week(desk):
    desk.db.execute("INSERT INTO turn_times(call_id,at,first_sound_ms,first_words_ms) VALUES(?,?,?,?)",
                    ("old", "2026-12-01T09:00:00", 99999, 99999))
    assert "turns in the last 7 days" not in owner_page(desk)
    for i in range(20):
        desk.turn_time("c", 1000 * (i + 1), 2000 * (i + 1))
    page = owner_page(desk)
    assert "20 turns in the last 7 days" in page
    assert "first sound median 10.5 s, 95th percentile 19.0 s" in page
    assert "first words median 21.0 s, 95th percentile 38.0 s" in page


def test_old_database_gets_the_new_table(business, clock, tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE lines(call_id TEXT NOT NULL, at TEXT NOT NULL, who TEXT NOT NULL,"
               " text TEXT NOT NULL, wait_ms INTEGER)")
    db.commit()
    db.close()
    desk = Desk(business, path, clock)
    desk.start_call("CA1", None)
    desk.turn_time("CA1", 10, 20)
    row = desk.db.execute("SELECT first_sound_ms, first_words_ms FROM turn_times").fetchone()
    assert tuple(row) == (10, 20)


def test_turn_cut_off_before_any_sound_is_not_counted(desk):
    async def go():
        line = Line(desk, FakeModel(["Too late."], ["Yes?"], delay=0.05))
        await line.setup()
        await line.say("wait", wait=False)
        await line.say("hello")
        await line.hang_up()
    run(go())
    assert desk.db.execute("SELECT COUNT(*) FROM turn_times").fetchone()[0] == 1
