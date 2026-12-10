"""Solar limit: the order boiler, battery, heat pump, limit; the limit per cycle; back to 100 %."""

from logic.solar import SolarInput, decide
from settings import defaults

S = {**defaults(), "solar_enabled": True, "solar_rated_power": 5000, "solar_price_below": 0.01}


def run(settings=None, **inp):
    values = {"price": -0.05, "grid_import": -2000.0, "solar_power": 4000.0, "current_limit": 100.0,
              "boiler_temp": 65.0, "boiler_controlled": True, "soc": 98.0, "due": True}
    values.update(inp)
    return decide(SolarInput(**values), {**S, **(settings or {})})


def test_limit_to_about_zero_export():
    r = run()
    # 4000 W solar, 2000 W export, aim for 100 W export: 2100 W = 42 % of 5000 W
    assert (r.stage, r.limit, r.limit_w, r.boost, r.boiler) == ("limit", 42, 2100, True, True)
    # importing 300 W while limited to 1000 W: up to 1000 + 300 + 100 = 1400 W
    assert run(grid_import=300.0, solar_power=1000.0, current_limit=20.0).limit == 28
    # without a solar power sensor: the inverter delivers its limit
    assert run(solar_power=None, current_limit=50.0).limit == 12  # 2500 - 2000 + 100 = 600 W
    assert run({"solar_min_limit": 20}, grid_import=-9000.0).limit == 20


def test_only_once_per_cycle():
    r = run(due=False)
    assert r.stage == "limit" and r.limit is None


def test_boiler_then_battery_first():
    r = run(boiler_temp=50.0)
    assert (r.stage, r.limit, r.boiler, r.boost) == ("boiler", 100, True, False)
    r = run(soc=80.0)
    assert (r.stage, r.limit, r.boiler, r.boost) == ("battery", 100, True, False)
    assert run(boiler_controlled=False, boiler_temp=20.0).stage == "limit"  # the boiler is not controlled
    assert run({"solar_battery": False}, soc=10.0).stage == "limit"
    assert run(soc=None).stage == "battery"  # unknown: do not limit


def test_back_to_full_power():
    r = run(price=0.02)
    assert (r.stage, r.limit, r.low_price) == ("normal", 100, False)
    assert run({"solar_restore_now": False}, price=0.02, due=False).limit is None  # at the next cycle
    assert run(price=None).limit == 100
    assert run({"solar_enabled": False}).limit is None
