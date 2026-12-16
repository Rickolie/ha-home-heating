"""The scenarios of the Node-RED feedforward flow, plus cooling."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from logic.feedforward import FeedforwardInput, FeedforwardState, calculate, heating_day
from settings import defaults

TZ = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 11, 22, 10, 30, tzinfo=TZ)
HOUR = 3600
HISTORY = {"water_target_temp": {"slope": -0.8, "intercept": 45}, "power": {"slope": -40, "intercept": 900},
           "cop": {"slope": 0.05, "intercept": 3.25}}


def falling_forecast(start=10):
    """10 °C at the current hour, 1 °C less every hour."""
    t0 = NOW.replace(minute=0).timestamp()
    return [(t0 + i * HOUR, start - i) for i in range(48)]


def run(settings=None, state=None, **inp):
    s = defaults()
    s["simple_outside_temp"] = 30  # out of the way, unless a test sets it
    s.update(settings or {})
    values = {"now": NOW, "outside": 10.0, "outside_avg_24h": 8.0, "inside": 20.0}
    values.update(inp)
    state = state if state is not None else FeedforwardState()
    return calculate(FeedforwardInput(**values), s, state), state


def test_outside_unavailable():
    r, _ = run(outside=None)
    assert not r.available and r.reason == "outside temperature unavailable"


def test_manual_table():
    r, _ = run(outside=5.0)
    assert (r.mode, r.demand, r.curve_source, r.water_temp) == ("Curve", "heat", "Manual", 32.5)


def test_limits():
    assert run({"max_water_temp": 45}, outside=-15.0)[0].water_temp == 45
    assert run({"min_water_temp": 20}, outside=25.0)[0].water_temp == 20
    assert run({"min_water_temp": 15}, outside=25.0)[0].water_temp == 18


def test_history_curve_and_fallback():
    r, _ = run({"curve_source": "History"}, history_fit=HISTORY)
    assert (r.curve_source, r.water_temp, r.expected_power, r.expected_cop) == ("History (straight line)", 37, 500, 3.75)
    r, _ = run({"curve_source": "History"})
    assert (r.curve_source, r.water_temp) == ("Manual (history unavailable)", 27)


def test_forecast_lead_and_window():
    # average of 3 .. 5 hours ahead, 30 minutes past the hour: 10 - 4.5 = 5.5
    r, _ = run({"outside_source": "Forecast"}, forecast=falling_forecast(), forecast_fetched=NOW.timestamp())
    assert (r.outside_source, r.forecast_temp, r.outside_temp_used) == ("Forecast", 5.5, 5.5)
    assert r.outside_temp_avg_used == pytest.approx(-2.5, abs=0.1)  # next 24 hours


def test_forecast_weight_and_bias():
    fc = {"forecast": falling_forecast(), "forecast_fetched": NOW.timestamp()}
    r, _ = run({"outside_source": "Forecast", "forecast_weight": 50}, **fc)
    assert r.outside_temp_used == 7.8  # halfway 10 and 5.5
    r, _ = run({"outside_source": "Forecast", "forecast_bias_correction": True}, outside=12.0, **fc)
    assert (r.forecast_bias, r.forecast_temp) == (2.5, 8)  # measured 12, forecast now 9.5


def test_old_forecast_falls_back_to_current():
    old = NOW.timestamp() - 4 * HOUR
    r, _ = run({"outside_source": "Forecast"}, forecast=falling_forecast(), forecast_fetched=old)
    assert (r.outside_source, r.outside_temp_used) == ("Current (forecast unavailable)", 10)


def test_simple_schedule_stop_and_stay_off():
    s = {"simple_outside_temp": 5, "simple_stop_inside_temp": 21.5}
    r, state = run(s)
    assert (r.mode, r.demand, r.water_temp) == ("Simple", "heat", 24)
    r, state = run(s, state, inside=21.6)
    assert r.demand == "off" and state.stopped_day == heating_day(NOW, "00:00")
    assert run(s, state, inside=20.0)[0].demand == "off"  # still off today
    assert run(s, state, inside=None)[0].demand == "off"
    tomorrow = NOW + timedelta(days=1)
    assert run(s, state, now=tomorrow)[0].demand == "heat"  # a new heating day


def test_simple_schedule_inside_unavailable_keeps_heating():
    assert run({"simple_outside_temp": 5}, inside=None)[0].demand == "heat"


def test_simple_schedule_below_threshold_uses_curve():
    assert run({"simple_outside_temp": 9}, outside_avg_24h=8.0)[0].mode == "Curve"
    assert run({"simple_outside_temp": 9}, outside_avg_24h=None)[0].mode == "Curve"


def test_heating_day_before_start_time_is_previous_day():
    assert heating_day(NOW, "11:00") == (NOW - timedelta(days=1)).replace(hour=11, minute=0).isoformat()
    assert heating_day(NOW, "10:00") == NOW.replace(hour=10, minute=0).isoformat()


def test_cooling_from_forecast_with_hysteresis():
    hot = [(t, v + 20) for t, v in falling_forecast(start=10)]  # 30 °C now, falling
    s = {"cooling_enabled": True, "outside_source": "Forecast", "forecast_lead_time": 0, "forecast_window": 0}
    r, state = run(s, outside=30.0, forecast=hot, forecast_fetched=NOW.timestamp())
    # 30 - 0.5 = 29.5 °C: cooling table 22 °C -> 19, 40 °C -> 22
    assert (r.mode, r.demand, r.water_temp) == ("Cooling", "cool", pytest.approx(20.2, abs=0.05))
    warm = [(t, 23.0) for t, _ in hot]
    assert run(s, state, outside=23.0, forecast=warm, forecast_fetched=NOW.timestamp())[0].mode == "Cooling"  # hysteresis
    assert run(s, state, outside=21.0, forecast=[(t, 21.0) for t, _ in hot],
               forecast_fetched=NOW.timestamp())[0].mode != "Cooling"


def test_cooling_min_water_and_current_temperature():
    r, _ = run({"cooling_enabled": True}, outside=24.0)
    assert (r.mode, r.water_temp) == ("Cooling", pytest.approx(19.3, abs=0.05))
    assert run({"cooling_enabled": True, "cooling_min_water": 21}, outside=24.0)[0].water_temp == 21
    assert run({"cooling_enabled": False}, outside=30.0)[0].mode != "Cooling"


def test_simple_schedule_heats_at_least_the_minimum_time():
    s = {"simple_outside_temp": 5, "simple_stop_inside_temp": 21, "simple_min_hours": 2}
    start = NOW.replace(hour=9, minute=30)
    s["simple_start_time"] = "09:30"
    # one hour after the start: warm enough inside, but it heats at least 2 hours
    r, state = run(s, inside=21.5)
    assert (r.mode, r.demand, r.details["simple_heated_hours"]) == ("Simple", "heat", 1.0)
    assert state.stopped_day is None
    # after 2 hours: stops for the day
    r, state = run(s, state, now=start + timedelta(hours=2, minutes=1), inside=21.5)
    assert r.demand == "off" and state.stopped_day == heating_day(NOW, "09:30")
    # 0: stops at once
    assert run({**s, "simple_min_hours": 0}, inside=21.5)[0].demand == "off"


def test_history_curve_per_inside_temperature():
    from logic.model import build

    days = [{"outside_temp_avg": x, "water_target_temp_avg": 38 - 0.6 * x, "cop_avg": 3.5 + 0.05 * x,
             "power_avg": 900 - 30 * x, "inside_temp_avg": None} for x in range(-8, 16)]
    m = build(days)
    r20, _ = run({"curve_source": "History", "history_inside_setpoint": 20.0}, outside=5.0, history_model=m)
    r22, _ = run({"curve_source": "History", "history_inside_setpoint": 22.0}, outside=5.0, history_model=m)
    assert r20.curve_source == "History (20 °C inside)" and r20.water_temp == 35.0
    assert r22.water_temp == pytest.approx(35.0 + 2 * 1.6, abs=0.15)  # estimated: (1 - slope) per °C inside
    assert r20.expected_power == 750 and r20.expected_cop == pytest.approx(3.75, abs=0.01)
    assert r22.expected_cop < r20.expected_cop
    # without a model: the straight line, without anything: the lookup table
    r, _ = run({"curve_source": "History"}, history_fit=HISTORY)
    assert r.curve_source == "History (straight line)"
    assert run({"curve_source": "History"})[0].curve_source == "Manual (history unavailable)"


def test_smart_target_shifts_the_lookup_table():
    # table slope between 0 and +10 °C outside: -1.1 °C per °C -> (1 + 1.1) °C water per °C inside
    r20, _ = run({"target_inside": 20.0}, outside=5.0)
    r22, _ = run({"target_inside": 22.0}, outside=5.0)
    r16, _ = run({"target_inside": 16.0}, outside=5.0)
    assert r20.water_temp == 32.5 and r22.water_temp == pytest.approx(32.5 + 2 * 2.1, abs=0.05)
    assert r16.water_temp == pytest.approx(32.5 - 4 * 2.1, abs=0.05)
    assert r22.details["table_shift"] == pytest.approx(4.2, abs=0.05)


def test_smart_target_selects_the_history_curve_and_the_stop_temperature():
    from logic.model import build

    days = [{"outside_temp_avg": x, "water_target_temp_avg": 38 - 0.6 * x, "cop_avg": 3.5, "power_avg": 800,
             "inside_temp_avg": None} for x in range(-8, 16)]
    m = build(days)
    r, _ = run({"curve_source": "History", "history_inside_setpoint": 20.0, "target_inside": 22.0}, outside=5.0,
               history_model=m)
    assert r.curve_source == "History (22 °C inside)"
    # simple day schedule: boosting to 22 °C, it does not stop at 21 °C inside
    s = {"simple_outside_temp": 5, "target_inside": 22.0, "simple_min_hours": 0}
    assert run(s, inside=21.5)[0].demand == "heat"
    assert run(s, inside=22.0)[0].demand == "off"
    # at the normal temperature the own stop temperature counts (21 °C)
    assert run({**s, "target_inside": 20.0}, inside=21.0)[0].demand == "off"


def test_rate_limit_makes_a_forecast_jump_a_ramp():
    settings = {"inside_correction_enabled": False}
    first, state = run(settings, outside=10.0)
    later = NOW + timedelta(minutes=6)
    jumped, state = run(settings, state, now=later, outside=5.0)  # the table: 5 °C colder is 5.5 °C warmer water
    assert jumped.water_temp == pytest.approx(first.water_temp + 0.1)  # 1 °C per hour, 6 minutes
    assert jumped.details["water_unlimited"] == pytest.approx(first.water_temp + 5.5)
    free, _ = run({**settings, "water_max_change": 0}, FeedforwardState(**state.__dict__), now=later + timedelta(minutes=1),
                  outside=5.0)
    assert free.water_temp == pytest.approx(first.water_temp + 5.5)


def test_rate_limit_not_after_a_gap_or_from_another_mode():
    settings = {"inside_correction_enabled": False}
    first, state = run(settings, outside=10.0)
    after_gap, _ = run(settings, FeedforwardState(**state.__dict__), now=NOW + timedelta(hours=2), outside=5.0)
    assert after_gap.water_temp == pytest.approx(first.water_temp + 5.5)
    state.last_mode = "Simple"
    from_simple, _ = run(settings, state, now=NOW + timedelta(minutes=1), outside=5.0)
    assert from_simple.water_temp == pytest.approx(first.water_temp + 5.5)


def test_inside_correction_lowers_the_water_when_too_warm():
    settings = {"water_max_change": 0, "smart_enabled": True, "target_inside": 19.0, "table_inside_temp": 19}
    base, state = run(settings, inside=22.0)
    assert base.details["inside_correction"] == 0
    r = base
    for minute in range(1, 121):  # two hours, 3 °C too warm: (3 - 0.3 dead band) x 0.25 per hour
        r, state = run(settings, state, now=NOW + timedelta(minutes=minute), inside=22.0)
    assert r.details["inside_correction"] == pytest.approx(-2 * 2.7 * 0.25, abs=0.01)
    assert r.water_temp == pytest.approx(base.water_temp - 1.35, abs=0.06)
    # while the target changes the correction stays as it is
    held, state = run(settings, state, now=NOW + timedelta(minutes=180), inside=22.0, target_steady=False)
    assert held.details["inside_correction"] == r.details["inside_correction"]
    # at most the set maximum
    for hour in range(1, 40):
        r, state = run(settings, state, now=NOW + timedelta(minutes=180 + 15 * hour), inside=22.0)
    assert r.details["inside_correction"] == -3


def test_inside_correction_off_or_simple_schedule():
    _, state = run()
    r, state = run({"inside_correction_enabled": False}, state, now=NOW + timedelta(minutes=10), inside=25.0)
    assert "inside_correction" not in r.details and state.inside_correction == 0
    s = {"simple_outside_temp": 5}
    _, state = run(s)
    r, state = run(s, state, now=NOW + timedelta(minutes=10), inside=25.0)
    assert r.mode == "Simple" and state.inside_correction == 0


def test_no_rate_limit_while_the_target_changes():
    settings = {"inside_correction_enabled": False}
    first, state = run(settings, outside=10.0)
    r, _ = run(settings, state, now=NOW + timedelta(minutes=1), outside=5.0, target_changing=True)
    assert r.water_temp == pytest.approx(first.water_temp + 5.5)
