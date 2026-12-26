import threading
from datetime import timedelta

import pytest

from agent.business import Business, clock as say_clock
from agent.desk import MAX_WRONG_CODES, Caller, Desk, tidy_phone

WHO = dict(name="Ann Reed", street="12 Oak Street", zip="43201")


def book(desk, caller, service="leak", n=0, **change):
    times = desk.find_times(caller, service, "43201")["times"]
    return desk.book_visit(caller, service, times[n]["time"], **{**WHO, **change})


def test_first_time_respects_notice_and_shows_a_choice(desk, caller):
    r = desk.find_times(caller, "leak", "43201")
    # 9:30 plus 2 hours of notice: 10:00 is too soon, 13:00 is the first
    assert [t["time"] for t in r["times"]] == ["2027-01-04 13:00", "2027-01-04 15:00", "2027-01-05 08:00"]
    assert r["times"][0]["say"] == "Monday, January 4, between 1 PM and 3 PM"
    assert r["price"].startswith("$89")


def test_booking_blocks_both_windows_of_a_long_job(desk, caller):
    assert book(desk, caller, "water_heater")["ok"]
    rows = desk.db.execute("SELECT tech, start FROM taken ORDER BY start").fetchall()
    assert [r["start"] for r in rows] == ["13:00", "15:00"] and len({r["tech"] for r in rows}) == 1


def test_a_window_goes_to_every_technician_once_then_is_gone(desk):
    names = [book(desk, Caller(f"c{i}", f"+1614555010{i}"))["technician"] for i in range(2)]
    assert sorted(names) == ["Dana", "Luis"]
    late = Caller("late", "+16145550109")
    assert desk.find_times(late, "leak", "43201")["times"][0]["time"] == "2027-01-04 15:00"


def test_time_taken_between_offer_and_booking(desk):
    callers = [Caller(f"c{i}", f"+1614555010{i}") for i in range(3)]
    for c in callers:
        desk.find_times(c, "leak", "43201")
    answers = [desk.book_visit(c, "leak", "2027-01-04 13:00", **WHO) for c in callers]
    assert [a["ok"] for a in answers] == [True, True, False]
    assert "just took" in answers[2]["why"] and answers[2]["times"][0]["time"] == "2027-01-04 15:00"


def test_two_programs_at_the_same_moment_never_share_a_window(business, clock, tmp_path):
    path, answers, gate = str(tmp_path / "d.db"), [], threading.Barrier(6)
    Desk(business, path, clock)

    def one(i):
        desk = Desk(business, path, clock)
        caller = Caller(f"c{i}", f"+1614555010{i}")
        desk.find_times(caller, "leak", "43201")
        gate.wait()
        answers.append(desk.book_visit(caller, "leak", "2027-01-04 13:00", **WHO)["ok"])

    threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(answers) == [False] * 4 + [True] * 2  # two plumbers work on Monday


@pytest.mark.parametrize("change, word", [
    ({"street": "Oak Street"}, "house number"), ({"name": " "}, "name"), ({"zip": "90210"}, "drive"),
    ({"phone": "555"}, "10-digit"), ({"time": "2027-01-04 10:00"}, "not offered"), ({"time": "tomorrow"}, "not offered")])
def test_booking_refuses(desk, caller, change, word):
    desk.find_times(caller, "leak", "43201")
    r = desk.book_visit(caller, **{**dict(service="leak", time="2027-01-04 13:00"), **WHO, **change})
    assert not r["ok"] and word in r["why"]
    assert desk.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0


def test_offer_of_one_service_is_not_valid_for_another(desk, caller):
    desk.find_times(caller, "leak", "43201")
    assert not desk.book_visit(caller, "no_heat", "2027-01-04 13:00", **WHO)["ok"]


def test_same_visit_twice_and_too_many(desk, caller):
    assert book(desk, caller)["ok"]
    assert "already in the diary" in desk.book_visit(caller, "leak", "2027-01-04 13:00", **WHO)["why"]
    assert book(desk, caller, n=1)["ok"] and book(desk, caller, n=2)["ok"]
    assert "most visits" in book(desk, caller, "no_heat")["why"]


def test_area_and_day(desk, caller):
    assert "don't drive" in desk.find_times(caller, "leak", "90210")["why"]
    assert not desk.find_times(caller, "leak", "432")["ok"]
    assert "past" in desk.find_times(caller, "leak", "43201", "2027-01-01")["why"]
    sunday = desk.find_times(caller, "leak", "43201", "2027-01-10")
    assert sunday["times"][0]["time"] == "2027-01-11 08:00" and "2027-01-10" in sunday["note"]
    assert not desk.find_times(caller, "leak", "43201", "2027-03-01")["ok"]


def test_cancel_needs_number_and_zip_and_frees_the_window(desk, caller):
    code = book(desk, caller, "water_heater")["code"]
    stranger, answers = Caller("x", "+16145550199"), []
    answers.append(desk.cancel_visit(stranger, code, "43201"))  # wrong phone
    answers.append(desk.cancel_visit(caller, code, "43202"))    # wrong ZIP
    answers.append(desk.cancel_visit(caller, "222222", "43201"))  # wrong code
    answers.append(desk.my_visits(stranger, "43201"))
    assert len({str(a) for a in answers}) == 1  # nobody can find out which part was wrong
    assert desk.my_visits(caller, "43201")["visits"][0]["code"] == code
    assert desk.cancel_visit(caller, " ".join(code), "43201")["ok"]
    assert desk.db.execute("SELECT COUNT(*) FROM taken").fetchone()[0] == 0


def test_hidden_number(desk):
    hidden = Caller("h", None)
    assert not desk.my_visits(hidden, "43201")["ok"]
    assert "10-digit" in book(desk, hidden)["why"]
    assert book(desk, hidden, phone="614 555 0150")["ok"]


def test_old_calls_are_forgotten(desk, clock):
    desk.start_call("a", None); desk.line("a", "caller", "hello")
    clock.t += timedelta(days=91)
    desk.forget_old()
    for table in ("lines", "calls"):
        assert desk.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_business_file_mistakes_stop_the_start(business):
    import tomllib
    from conftest import ROOT
    data = tomllib.loads((ROOT / "business.toml").read_text("utf-8"))
    data["services"]["leak"]["skill"] = "roofing"
    with pytest.raises(ValueError, match="roofing"):
        Business(data)


def test_small_things():
    assert tidy_phone("(614) 555-0142") == tidy_phone("+1 614 555 0142") == "+16145550142"
    assert tidy_phone("+44 20 7946 0000") is None
    assert [say_clock(t) for t in ("00:00", "08:30", "12:00", "13:00")] == ["12 AM", "8:30 AM", "12 PM", "1 PM"]


def test_a_website_visitor_needs_the_visit_code(desk, caller):
    code = book(desk, caller)["code"]
    visitor = Caller("web-1", None, web=True)
    assert not desk.my_visits(visitor, "43201")["ok"]
    assert not desk.cancel_visit(visitor, code, "43202")["ok"]
    assert desk.my_visits(visitor, "43201", code)["visits"][0]["code"] == code
    assert desk.cancel_visit(visitor, code, "43201")["ok"]


def test_guessing_visit_codes_stops(desk, caller):
    code = book(desk, caller)["code"]
    visitor = Caller("web-1", None, web=True)
    for _ in range(MAX_WRONG_CODES):
        assert not desk.my_visits(visitor, "43201", "0")["ok"]
    assert not desk.my_visits(visitor, "43201", code)["ok"]
