"""Smart heating: away levels, the day you leave, boosts, and the presence answers."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from logic.model import build
from logic.presence import WORK_DAY, all_away, describe, parse, people, summary
from logic.smart import SmartInput, changing, decide, follow, steady
from settings import defaults

TZ = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=TZ)
S = defaults()


def day(d: int, hour: int = 0) -> datetime:
    return datetime(2026, 12, d, hour, tzinfo=TZ)


def run(settings=None, **inp):
    values = {"now": NOW, "outside": 5.0, "forecast": None, "model": None, "in_cheap_slot": False,
              "solar_next_hour": 0.0, "events": []}
    values.update(inp)
    return decide(SmartInput(**values), {**S, **(settings or {})})


def test_normal():
    r = run()
    assert (r.target, r.strategy) == (20, "normal")


@pytest.mark.parametrize(("days", "level"), [(1, 18), (2, 18), (3, 16), (13, 16), (14, 14), (30, 14)])
def test_away_level_by_length(days, level):
    r = run(events=[(day(4), day(4) + timedelta(days=days), "Away")])
    assert (r.target, r.strategy, r.away["level"]) == (level, "away", level)


def test_away_word_and_running_only():
    assert run(events=[(day(4), day(6), "Holiday")]).strategy == "normal"
    assert run(events=[(day(4), day(6), "Holiday"), (day(4), day(6), "away (from answers)")]).strategy == "away"
    assert run(events=[(day(5), day(8), "Away")]).strategy == "normal"  # starts tomorrow
    assert run(events=[(day(1), day(3), "Away")]).strategy == "normal"  # over


def test_leaving_day_stays_warm_until_the_leave_time():
    events = [(day(4), day(4) + timedelta(days=14), "Away")]
    r = run(now=day(4, 7), events=events)
    assert (r.target, r.strategy) == (19, "leaving")
    assert run(now=day(4, 9), events=events).target == 14  # from the leave time
    assert run(now=day(5, 7), events=events).target == 14  # only the first day
    assert run({"leave_min_enabled": False}, now=day(4, 7), events=events).target == 14
    # a short away level above the minimum stays
    assert run(now=day(4, 7), events=[(day(4), day(5), "Away")]).target == 19


def test_boost_cheap_and_solar():
    assert (run(in_cheap_slot=True).target, run(in_cheap_slot=True).strategy) == (22, "boost cheap")
    assert run({"boost_price_enabled": False}, in_cheap_slot=True).strategy == "normal"
    r = run(solar_next_hour=3000.0)
    assert (r.target, r.strategy) == (22, "boost solar")
    assert run(solar_next_hour=2000.0).strategy == "normal"


def test_away_wins_over_boost():
    r = run(in_cheap_slot=True, events=[(day(4), day(6), "Away")])
    assert r.strategy == "away"


def test_boost_before_the_cop_drops():
    days = [{"outside_temp_avg": x, "water_target_temp_avg": 38 - 0.6 * x, "cop_avg": 3.5 + 0.06 * x,
             "power_avg": 900 - 30 * x, "inside_temp_avg": None} for x in range(-10, 16)]
    model = build(days)
    t0 = NOW.timestamp()
    cold_front = [(t0 + h * 3600, 8 - 2 * h) for h in range(24)]  # 8 °C now, -4 °C in 6 hours
    r = run(outside=8.0, forecast=cold_front, model=model)
    assert r.strategy == "boost COP" and r.target == 22
    assert r.details["cop_now"] - r.details["cop_later"] == pytest.approx(0.72, abs=0.05)
    steady = [(t0 + h * 3600, 8.0) for h in range(24)]
    assert run(outside=8.0, forecast=steady, model=model).strategy == "normal"
    assert run(outside=8.0, forecast=cold_front, model=None).strategy == "normal"  # no curves yet


def test_presence_answers():
    assert [parse(a) for a in ("yes", "Ja!", "no", "nee", "no 3", "No for 14 days", "nee 5 dagen", "3", "maybe")] == [
        0, 0, 1, 1, 3, 14, 5, 3, None]
    assert parse(2) == 2 and parse(True) == 0
    assert people(" Rick, Anna ,, ") == ["Rick", "Anna"]
    names = ["Rick", "Anna"]
    assert all_away({"Rick": 3, "Anna": 5}, names) == 3  # the shortest
    assert all_away({"Rick": 3}, names) is None  # Anna did not answer
    assert all_away({"Rick": 3, "Anna": 0}, names) is None  # Anna is home
    assert all_away({}, []) is None


def test_work_answers():
    assert parse("work") == parse("Werk") == WORK_DAY
    names = ["Rick", "Anna"]
    assert summary({"Rick": WORK_DAY, "Anna": 3}, names) == ("work", 0)  # the house is empty during work
    assert summary({"Rick": 2, "Anna": 3}, names) == ("away", 2)
    assert summary({"Rick": WORK_DAY, "Anna": 0}, names) is None
    assert summary({"Rick": WORK_DAY}, names) is None  # Anna did not answer
    assert all_away({"Rick": WORK_DAY, "Anna": 3}, names) is None
    assert [describe(d) for d in (0, WORK_DAY, 2)] == ["home", "at work", "away 2 day(s)"]


def test_work_period_and_warming_up():
    events = [(day(4, 8), day(4, 17), "Work")]
    r = run(now=day(4, 10), events=events)
    assert (r.target, r.strategy) == (18, "work")
    # change time 3 hours: from 14:00 the target is normal again, the follower reaches it at 17:00
    assert run(now=day(4, 13), events=events).strategy == "work"
    r = run(now=day(4, 14), events=events)
    assert (r.target, r.strategy) == (20, "warming up")
    assert run(now=day(4, 18), events=events).strategy == "normal"
    # change time 0: back to normal only at the end
    assert run({"change_hours": 0}, now=day(4, 16), events=events).target == 18


def test_away_warms_up_before_coming_home():
    events = [(day(1), day(8, 18), "Away")]  # 7.75 days: 16 °C
    assert run(now=day(8, 9), events=events).target == 16
    r = run(now=day(8, 15), events=events)
    assert (r.target, r.strategy) == (20, "warming up")


def test_follow_changes_in_the_change_time():
    t0 = 1_000_000.0
    value, state = follow(None, 20, t0, 2)
    assert value == 20
    value, state = follow(state, 18, t0 + 60, 2)  # new target: starts here
    assert value == 20
    value, state = follow(state, 18, t0 + 60 + 3600, 2)
    assert value == 19
    # changed again halfway: a new line from 19 to 22, again 2 hours
    value, state = follow(state, 22, t0 + 60 + 3600, 2)
    assert value == 19
    value, state = follow(state, 22, t0 + 60 + 2 * 3600, 2)
    assert value == 20.5
    assert follow(state, 22, t0 + 10 * 3600, 2)[0] == 22
    assert follow(state, 18, t0, 0)[0] == 18  # change time 0: immediately


def test_no_boost_when_warm_outside():
    assert run(in_cheap_slot=True, outside=19.5).strategy == "boost cheap"
    r = run(in_cheap_slot=True, surplus=True, outside=21.0)
    assert (r.target, r.strategy) == (20, "normal") and "no boost" in r.reason
    assert run({"boost_max_outside": 25}, surplus=True, outside=21.0).strategy == "boost surplus"
    # away still lowers
    assert run(outside=21.0, events=[(day(1), day(8), "Away")]).strategy == "away"


def test_no_boost_when_already_warm_inside():
    r = run(in_cheap_slot=True, inside=22.2)
    assert (r.target, r.strategy) == (20, "normal") and "already 22.2" in r.reason
    assert run(in_cheap_slot=True, inside=21.5).strategy == "boost cheap"


def test_target_steady_after_the_change_has_settled():
    t0 = NOW.timestamp()
    assert steady(None, t0, 3) and steady([20, 20, t0], t0, 3)
    state = [22, 19, t0]  # lowering, 3 h change time
    assert not steady(state, t0 + 3 * 3600, 3)  # just reached: the house still lags behind
    assert steady(state, t0 + 6 * 3600, 3)
    assert changing(state, t0 + 3600, 3) and not changing(state, t0 + 3 * 3600, 3) and not changing(None, t0, 3)
