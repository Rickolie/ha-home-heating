"""Boiler heat loss measured in a real Home Assistant core, and the leak warning."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from tests.integration.test_controller import setup, tick

OUTSIDE = "sensor.sparrow_p60_heat_pump_outside_temperature"
BOILER, CV, INSIDE = "sensor.boiler", "sensor.cv", "sensor.inside"
VALVE, ELEMENT, HP_WATER = "climate.valve", "switch.element", "sensor.hp_water"


async def at(hass, entry, when) -> None:
    with patch("homeassistant.util.dt.utcnow", return_value=when), \
         patch("homeassistant.util.dt.now", return_value=dt_util.as_local(when)):
        await tick(hass, entry)


async def test_boiler_loss_is_measured_while_it_cools_down(hass: HomeAssistant) -> None:
    """120 L, 1.5 W/°C to the room and 2 W/°C into the CV: the fit finds them back."""
    states = {OUTSIDE: "5", BOILER: "60", CV: "30", INSIDE: "20", ELEMENT: "off", VALVE: ("heat", {"temperature": 7})}
    entry = await setup(hass, states, stub_devices=False, in_boiler_temp=[BOILER], in_cv_temp=[CV],
                        in_inside_temp=[INSIDE], valve_entity=VALVE, element_switch=ELEMENT, boiler_volume=120)
    c = entry.runtime_data
    start = dt_util.utcnow()
    boiler = 60.0
    cv_per_period = (30, 20, 35, 10, 25, 15, 32)  # one 2 h period per CV temperature
    for step in range(12 * len(cv_per_period) + 1):  # every 10 min
        cv = cv_per_period[min(step // 12, len(cv_per_period) - 1)]
        hass.states.async_set(BOILER, f"{boiler:.3f}")
        hass.states.async_set(CV, str(cv))
        await at(hass, entry, start + timedelta(minutes=10 * step))
        loss_w = 1.5 * (boiler - 20) + 2.0 * (boiler - cv)
        boiler -= loss_w / (120 * 1.163) / 6  # cooling in 10 minutes
    loss = c.status()["boiler_loss"]
    assert loss["periods"] >= 6 and loss["measuring"]
    assert abs(loss["to_room"] - 1.5) < 0.3 and abs(loss["to_cv"] - 2.0) < 0.3
    assert loss["cv_w"] > 0 and loss["room_w"] > 0
    assert "boiler_cv_kwh" in c.export()["days"][-1]


async def test_tapping_hot_water_is_left_out(hass: HomeAssistant) -> None:
    states = {OUTSIDE: "5", BOILER: "60", CV: "30", INSIDE: "20", ELEMENT: "off", VALVE: ("heat", {"temperature": 7})}
    entry = await setup(hass, states, stub_devices=False, in_boiler_temp=[BOILER], in_cv_temp=[CV],
                        in_inside_temp=[INSIDE], valve_entity=VALVE, element_switch=ELEMENT)
    start = dt_util.utcnow()
    for i, temp in enumerate(("60", "59.9", "52", "51.9", "51.8")):  # a shower: 8 °C in half an hour
        hass.states.async_set(BOILER, temp)
        await at(hass, entry, start + timedelta(minutes=30 * i))
    assert entry.runtime_data.boiler_loss["periods"] == []


async def test_not_measured_with_the_valve_open(hass: HomeAssistant) -> None:
    states = {OUTSIDE: "5", BOILER: "60", CV: "30", INSIDE: "20", ELEMENT: "off", VALVE: ("heat", {"temperature": 35})}
    entry = await setup(hass, states, stub_devices=False, in_boiler_temp=[BOILER], in_cv_temp=[CV],
                        in_inside_temp=[INSIDE], valve_entity=VALVE, element_switch=ELEMENT)
    loss = entry.runtime_data.status()["boiler_loss"]
    assert not loss["measuring"] and loss["not_measuring"] == "valve open or unknown"


async def test_leak_warning_when_the_cv_is_warmer_than_the_set_point(hass: HomeAssistant) -> None:
    states = {OUTSIDE: "5", BOILER: "60", CV: "36", INSIDE: "20", ELEMENT: "off", HP_WATER: "32",
              VALVE: ("heat", {"temperature": 7})}
    entry = await setup(hass, states, stub_devices=False, in_boiler_temp=[BOILER], in_cv_temp=[CV],
                        in_inside_temp=[INSIDE], valve_entity=VALVE, element_switch=ELEMENT,
                        in_water_target_temp=[HP_WATER], boiler_leak_check_minutes=15)
    c = entry.runtime_data
    start = dt_util.utcnow()
    await at(hass, entry, start)
    assert c.status()["watchdog"]["checks"]["boiler_leak"]["state"] == "ok"  # not yet 15 min
    await at(hass, entry, start + timedelta(minutes=16))
    check = c.status()["watchdog"]["checks"]["boiler_leak"]
    assert check["state"] == "warning"
    assert "boiler 60.0 °C, CV water 36.0 °C is above the heat pump set point 32.0 °C" in check["message"]
    hass.states.async_set(CV, "30")  # below the set point again
    await at(hass, entry, start + timedelta(minutes=17))
    assert c.status()["watchdog"]["checks"]["boiler_leak"]["state"] == "ok"
