"""Solar limit in a real Home Assistant core: boiler first, then the limit once per cycle."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.home_heating.logic.boiler import WEEKDAYS
from tests.integration.test_controller import ELEMENT, calls, setup, tick  # noqa: F401

PRICE, P1, SOC, LIMIT = "sensor.zonneplan_current_return_price", "sensor.p1_meter_power", "sensor.soc", "number.inverter_limit"
BOILER = "sensor.thermostat_heatexchanger_w_offset"


async def at(hass, entry, minutes):
    when = dt_util.utcnow() + timedelta(minutes=minutes)
    with patch("homeassistant.util.dt.utcnow", return_value=when), \
         patch("homeassistant.util.dt.now", return_value=dt_util.as_local(when)):
        return await tick(hass, entry)


async def test_boiler_first_then_limit_once_per_cycle(hass: HomeAssistant, calls) -> None:  # noqa: F811
    states = {PRICE: "-0.05", P1: "-2000", SOC: "98", BOILER: "50", ELEMENT: "off",
              "sensor.sparrow_p60_heat_pump_outside_temperature": "10",
              LIMIT: ("100", {"min": 0, "max": 100})}
    entry = await setup(hass, states, outputs_enabled=True, boiler_enabled=True, solar_enabled=True,
                        solar_limit_entity=LIMIT, solar_rated_power=5000, in_battery_soc=[SOC],
                        in_solar_power=[], solar_boiler_temp=60,
                        legionella_weekday=WEEKDAYS[(dt_util.now().weekday() + 1) % 7])  # no legionella run today
    c = entry.runtime_data
    solar = c.status()["solar"]
    assert solar["stage"] == "boiler"
    assert c.status()["boiler"]["element_reason"] == "low return price"
    log = await at(hass, entry, 1)
    assert f"switch.turn_on {ELEMENT} {{}}" in log

    hass.states.async_set(BOILER, "61")  # boiler warm: now limit. No solar sensor: 100 % = 5000 W
    log = await at(hass, entry, 2)
    assert f'number.set_value {LIMIT} {{"value": 62}}' in log  # 5000 - 2000 + 100 = 3100 W
    hass.states.async_set(LIMIT, "62", {"min": 0, "max": 100})
    hass.states.async_set(P1, "-500")
    log = await at(hass, entry, 10)  # within the cycle: no change
    assert not any(LIMIT in line for line in log)
    assert c.status()["solar"]["next_cycle"]
    log = await at(hass, entry, 18)  # next cycle: 3100 - 500 + 100 = 2700 W
    assert f'number.set_value {LIMIT} {{"value": 54}}' in log

    hass.states.async_set(LIMIT, "54", {"min": 0, "max": 100})
    hass.states.async_set(PRICE, "0.08")  # export pays again: back to 100 % at once
    log = await at(hass, entry, 19)
    assert f'number.set_value {LIMIT} {{"value": 100}}' in log
