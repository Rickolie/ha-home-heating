"""The learned model: third degree curves, per inside temperature, learned or estimated."""

import random

import pytest
from logic.model import SETPOINTS, build, fit_curve, slope, table, value


def heating_curve(x):
    """A realistic curve with some bend: 50 °C at -20, 38 at 0, 18 at +20."""
    return 38 - 0.55 * x - 0.004 * x**2 - 0.00015 * x**3


def days(n=60, inside=None, water_per_inside=0.0, cop_per_water=0.0, seed=1):
    rnd = random.Random(seed)
    result = []
    for i in range(n):
        x = -10 + 25 * i / (n - 1)
        t_in = inside(rnd) if inside else None
        water = heating_curve(x) + (water_per_inside * (t_in - 20) if t_in is not None else 0)
        cop = 3.5 + 0.06 * x + cop_per_water * (water - heating_curve(x))
        result.append({"outside_temp_avg": x, "water_target_temp_avg": water, "cop_avg": cop,
                       "power_avg": 900 - 30 * x, "inside_temp_avg": t_in})
    return result


def test_cubic_recovers_the_curve():
    c = fit_curve([(d["outside_temp_avg"], d["water_target_temp_avg"]) for d in days()])
    assert c["degree"] == 3
    for x in (-10, -3, 0, 7.5, 15):
        assert value(c, x) == pytest.approx(heating_curve(x), abs=0.01)


def test_straight_line_with_little_data():
    c = fit_curve([(0, 38), (5, 33), (10, 28)])
    assert c["degree"] == 1 and value(c, 2) == pytest.approx(36)
    assert fit_curve([(5, 30), (5, 31)]) is None  # no spread in outside temperature


def test_straight_line_beyond_the_data():
    c = fit_curve([(d["outside_temp_avg"], d["water_target_temp_avg"]) for d in days()])
    edge = value(c, -10)
    assert value(c, -20) == pytest.approx(edge + 10 * -c["edge_slope"])
    assert slope(c, -20) == c["edge_slope"] < 0


def test_inside_temperature_estimated_without_inside_data():
    m = build(days())
    assert not m["inside"]["learned"] and not m["inside_measured"] and m["reference_inside"] == 20.0
    w20, w22 = dict(table(m, "water", 20)), dict(table(m, "water", 22))
    c = fit_curve([(d["outside_temp_avg"], d["water_target_temp_avg"]) for d in days()])
    # one °C warmer inside needs (1 - slope) °C warmer water: about 1.55 °C at 0 °C outside
    assert w22[0] - w20[0] == pytest.approx(2 * (1 - slope(c, 0)), abs=0.11)
    assert w22[0] > w20[0] > dict(table(m, "water", 18))[0]


def test_inside_temperature_learned_from_data():
    m = build(days(n=80, inside=lambda r: r.uniform(19, 22), water_per_inside=1.2))
    assert m["inside"]["learned"] and m["inside"]["per_degree"] == pytest.approx(1.2, abs=0.05)
    w = {s: dict(table(m, "water", s))[5] for s in (19, 21)}
    assert w[21] - w[19] == pytest.approx(2.4, abs=0.15)


def test_cop_drop_learned_and_estimated():
    learned = build(days(n=80, inside=lambda r: r.uniform(18, 23), water_per_inside=1.5, cop_per_water=-0.08))
    assert learned["cop_drop"]["learned"] and learned["cop_drop"]["per_degree"] == pytest.approx(-0.08, abs=0.01)
    estimated = build(days())
    assert not estimated["cop_drop"]["learned"]
    cop = {s: dict(table(estimated, "cop", s))[0] for s in (20, 22)}
    assert cop[22] < cop[20]  # warmer inside: warmer water, lower COP


def test_tables_for_all_setpoints():
    m = build(days())
    assert SETPOINTS[0] == 14 and SETPOINTS[-1] == 22 and len(SETPOINTS) == 17
    assert set(m["water"]) == {f"{s:.1f}" for s in SETPOINTS}
    assert len(m["water"]["20.0"]) == len(m["outside"]) == 46
    assert table(m, "water", 20.3) == table(m, "water", 20.5)  # nearest setpoint
    assert dict(table(m, "power", 20))[0] == 900


def test_no_water_data_no_model():
    assert build([{"outside_temp_avg": 1, "water_target_temp_avg": None}]) is None
