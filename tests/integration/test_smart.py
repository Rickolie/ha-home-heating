"""Smart heating in a real Home Assistant core: slow water increase, calendar, presence question."""

import json
from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_mqtt_message

from tests.integration.test_controller import SERVICE_LOG, calls, setup, tick  # noqa: F401

OUTSIDE = "sensor.sparrow_p60_heat_pump_outside_temperature"
CALENDAR = "calendar.home_heating"


def fake_calendar(hass: HomeAssistant, events: list[dict]) -> list[dict]:
    """A calendar: get_events returns `events`, create_event adds to it."""
    hass.states.async_set(CALENDAR, "off")

    async def get_events(call):
        return {CALENDAR: {"events": list(events)}}

    async def create_event(call):
        events.append({"summary": call.data["summary"], "start": call.data["start_date"], "end": call.data["end_date"],
                       "description": call.data.get("description")})

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("calendar", "create_event", create_event)
    return events


async def test_water_temperature_rises_slowly(hass: HomeAssistant, calls) -> None:  # noqa: F811
    states = {OUTSIDE: "10", "number.hp_water": ("27", {"min": 20, "max": 55})}
    entry = await setup(hass, states, outputs_enabled=True, hp_enabled=True, out_water_temp_entity="number.hp_water",
                        simple_outside_temp=30, water_ramp_per_hour=2)
    c = entry.runtime_data
    assert c.status()["feedforward"]["water_temp"] == 27  # lookup table at 10 °C
    hass.states.async_set(OUTSIDE, "0")  # colder: the curve asks 38 °C
    later = dt_util.utcnow() + timedelta(minutes=30)
    with patch("homeassistant.util.dt.utcnow", return_value=later), \
         patch("homeassistant.util.dt.now", return_value=dt_util.as_local(later)):
        await tick(hass, entry)
    ff = c.status()["feedforward"]
    assert ff["water_temp"] == 28.0 and ff["details"]["ramp_target"] == 38  # +2 °C per hour, half an hour
    # lowering is immediate
    hass.states.async_set(OUTSIDE, "20")
    await tick(hass, entry)
    assert c.status()["feedforward"]["water_temp"] == 18


async def test_away_from_the_calendar_lowers_the_target(hass: HomeAssistant) -> None:
    today = dt_util.now().date()
    events = fake_calendar(hass, [{"summary": "Away skiing", "start": today.isoformat(),
                                   "end": (today + timedelta(days=7)).isoformat()}])
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        leave_min_enabled=False, simple_outside_temp=30, water_ramp_per_hour=0)
    smart = entry.runtime_data.status()["smart"]
    assert smart["result"]["strategy"] == "away" and smart["result"]["target"] == 16  # 7 days: from 3 days 16 °C
    assert smart["away_events"][0]["title"] == "Away skiing"
    # 16 °C instead of 20 °C: the lookup table shifted down by 4 x (1 + 1.1)
    assert entry.runtime_data.status()["feedforward"]["water_temp"] == 24.1
    events.clear()
    await entry.runtime_data.async_refresh_calendar()
    await tick(hass, entry)
    assert entry.runtime_data.status()["smart"]["result"]["strategy"] == "normal"


async def test_boost_in_the_cheapest_hour(hass: HomeAssistant) -> None:
    start = dt_util.start_of_local_day()
    now_hour = dt_util.now().hour
    forecast = [{"start_date": (start + timedelta(hours=h)).isoformat(),
                 "price_tax_included": {"amount": 1_000_000 if h == now_hour else 3_000_000}} for h in range(24)]
    states = {OUTSIDE: "5", "sensor.zonneplan_current_quarter_hourly_electricity_tariff": ("0.3", {"forecast": forecast})}
    entry = await setup(hass, states, stub_devices=False, smart_enabled=True, boost_price_hours=1,
                        simple_outside_temp=30, water_ramp_per_hour=0)
    smart = entry.runtime_data.status()["smart"]
    assert (smart["result"]["strategy"], smart["result"]["target"]) == ("boost cheap", 22)
    assert len(smart["plan"]) == 1


async def test_presence_question_and_answers(hass: HomeAssistant, mqtt_mock) -> None:
    events = fake_calendar(hass, [])
    notified = []
    hass.services.async_register("notify", "signal", lambda call: notified.append(call.data["message"]))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna", presence_notify_service="notify.signal")
    c = entry.runtime_data
    await c.async_ask_presence()
    await hass.async_block_till_done()
    questions = [json.loads(call.args[1]) for call in mqtt_mock.async_publish.call_args_list
                 if call.args[0] == "home_heating/presence/question"]
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    assert [(q["person"], q["date"]) for q in questions] == [("Rick", tomorrow.isoformat()), ("Anna", tomorrow.isoformat())]
    assert notified[0].startswith("Rick, will you be at home tomorrow?")

    # Rick answers on MQTT as JSON, Anna on her own topic: both away, the shortest period counts
    async_fire_mqtt_message(hass, "home_heating/presence/answer", json.dumps({"person": "rick", "answer": "no 3"}))
    await hass.async_block_till_done()
    assert events == [] and c.presence["answers"] == {"Rick": 3}
    async_fire_mqtt_message(hass, "home_heating/presence/answer/Anna", "nee 5 dagen")
    await hass.async_block_till_done()
    assert len(events) == 1
    assert (events[0]["start"], events[0]["end"]) == (tomorrow.isoformat(), (tomorrow + timedelta(days=3)).isoformat())
    assert events[0]["summary"] == "Away (from the answers)"

    # the action, with what was understood as response; the event is added only once
    response = await hass.services.async_call("home_heating", "presence_answer", {"person": "Anna", "answer": "no 4"},
                                              blocking=True, return_response=True)
    assert response == {"result": f"Anna: away 4 day(s) from {tomorrow.isoformat()}"}
    assert len(events) == 1
    response = await hass.services.async_call("home_heating", "presence_answer", {"person": "Bob", "answer": "no"},
                                              blocking=True, return_response=True)
    assert response["result"].startswith("unknown person 'Bob'")


async def test_presence_watchdog(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, presence_enabled=True, presence_people="")
    checks = entry.runtime_data.status()["watchdog"]["checks"]
    assert checks["presence"]["state"] == "warning"
