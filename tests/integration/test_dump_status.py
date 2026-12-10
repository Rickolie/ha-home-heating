"""Write the settings schema and a realistic status to a file, for testing the sidebar page in a browser.

Only runs with HOME_HEATING_DUMP=<directory>.
"""

import json
import os

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.home_heating import settings
from custom_components.home_heating.const import DOMAIN

DUMP = os.environ.get("HOME_HEATING_DUMP")


@pytest.mark.skipif(not DUMP, reason="only for the browser test")
async def test_dump(hass: HomeAssistant) -> None:
    await async_setup_component(hass, "http", {})
    for entity_id, state in {
        "sensor.sparrow_p60_heat_pump_outside_temperature": "6.5", "sensor.outside_backup": "6.9",
        "sensor.living_room": "20.4", "sensor.thermostat_heatexchanger_w_offset": "47",
        "sensor.diyless_thermostat_1_ch_return_temperature": "unavailable", "sensor.cv_backup": "31",
        "sensor.power_production_next_hour": "800", "input_boolean.onholiday": "off",
        "switch.sonoff_10023c6bdb": "on", "switch.sonoff_1002736ed7": "off",
        "sensor.zonneplan_current_return_price": "-0.032", "sensor.p1_meter_power": "-1850",
        "sensor.marstek_m1_battery_state_of_charge": "100", "number.inverter_limit": "100",
    }.items():
        hass.states.async_set(entity_id, state)
    hass.states.async_set("climate.heatexchanger_valve_thermostat", "heat", {"temperature": 7})
    options = {**settings.defaults(), "in_outside_temp": ["sensor.sparrow_p60_heat_pump_outside_temperature", "sensor.outside_backup"],
               "in_inside_temp": ["sensor.living_room"],
               "in_cv_temp": ["sensor.diyless_thermostat_1_ch_return_temperature", "sensor.cv_backup"],
               "hp_enabled": True, "boiler_enabled": True, "use_instant": True,
               "solar_enabled": True, "solar_limit_entity": "number.inverter_limit", "solar_rated_power": 5000,
               "solar_boiler_temp": 45}
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    c = entry.runtime_data
    # three weeks of logged days with a learning experiment, for the Learning tab
    from datetime import date, timedelta  # noqa: PLC0415

    from custom_components.home_heating.logic import learning  # noqa: PLC0415

    s = {**c.s, "learn_enabled": True, "learn_level": False, "learn_boost": False, "learn_curve": False, "learn_days": 3}
    cost = {"2 h": 0.09, "3 h (as set)": 0.10, "4 h": 0.11}
    state, days = {}, []
    for i in range(22):
        today = (date.today() - timedelta(days=22 - i)).isoformat()
        state, exp, finished = learning.plan_day(state, days, s, today)
        if finished:
            c.learning.setdefault("results", {})[finished["param"]] = {**finished, "finished": today, "applied": False}
        exp["whole_day"] = True
        outside = 3 + (i % 5)
        days.append({"date": today, "total_s": 86400, "normal_s": 57600, "lowered_s": 28800, "boost_s": 0,
                     "kwh": cost[exp["label"]] * (17 - outside) / 0.3, "cost": cost[exp["label"]] * (17 - outside),
                     "starts": 4 + i % 3, "outside_sum": outside * 86400, "outside_s": 86400,
                     "inside_sum": 20.3 * 86400, "inside_s": 86400, "inside_normal_sum": 20.3 * 86400,
                     "inside_normal_s": 86400, "returns": [20.1], "experiment": exp,
                     "settings": {**{k: c.s.get(k) for k in learning.SNAPSHOT}, **exp["set"]}})
    c.day_log = {d["date"]: d for d in days}
    c.learning.update(state)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "learn_enabled": True, "learn_days": 3,
                                                          "learn_level": False, "learn_boost": False, "learn_curve": False})
    await hass.async_block_till_done()
    await c.async_tick()
    with open(os.path.join(DUMP, "panel-data.json"), "w") as f:
        json.dump({"sections": settings.SECTIONS, "tabs": settings.TABS, "settings": settings.merged(entry.options),
                   "log": c.export(),
                   "status": entry.runtime_data.status(),
                   "states": {s.entity_id: {"state": s.state, "attributes": dict(s.attributes)} for s in hass.states.async_all()}},
                  f, default=str)
