"""Smart heating in a real Home Assistant core: slow water increase, calendar, presence question."""

import json
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.calendar import (
    DATA_COMPONENT,
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.setup import async_setup_component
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
        start = call.data.get("start_date") or call.data["start_date_time"]
        end = call.data.get("end_date") or call.data["end_date_time"]
        events.append({"summary": call.data["summary"], "start": str(start), "end": str(end),
                       "description": call.data.get("description")})

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("calendar", "create_event", create_event)
    return events


async def at(hass: HomeAssistant, entry, when) -> dict:
    """One run at another time. Returns the smart heating status."""
    with patch("homeassistant.util.dt.utcnow", return_value=when), \
         patch("homeassistant.util.dt.now", return_value=dt_util.as_local(when)):
        await tick(hass, entry)
    return entry.runtime_data.status()["smart"]


async def test_lowering_and_warming_up_take_the_change_time(hass: HomeAssistant) -> None:
    start = dt_util.now().replace(microsecond=0) + timedelta(minutes=1)
    events = fake_calendar(hass, [])
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        boost_price_enabled=False, boost_solar_enabled=False, boost_cop_enabled=False,
                        change_hours=2, simple_outside_temp=30)
    assert (await at(hass, entry, start))["used_target"] == 20
    events.append({"summary": "Work", "start": start.isoformat(), "end": (start + timedelta(hours=6)).isoformat()})
    await entry.runtime_data.async_refresh_calendar()
    smart = await at(hass, entry, start + timedelta(minutes=1))
    assert smart["result"]["target"] == 18 and smart["used_target"] > 19.9  # just started
    assert (await at(hass, entry, start + timedelta(hours=1, minutes=1)))["used_target"] == 19  # halfway
    assert (await at(hass, entry, start + timedelta(hours=3)))["used_target"] == 18
    # two hours before the end: warming up, back at 20 °C when you come home
    assert (await at(hass, entry, start + timedelta(hours=4)))["result"]["strategy"] == "warming up"
    smart = await at(hass, entry, start + timedelta(hours=5))
    assert smart["result"]["strategy"] == "warming up" and smart["used_target"] == 19
    assert (await at(hass, entry, start + timedelta(hours=6)))["used_target"] == 20


async def test_away_from_the_calendar_lowers_the_target(hass: HomeAssistant) -> None:
    today = dt_util.now().date()
    events = fake_calendar(hass, [{"summary": "Away skiing", "start": today.isoformat(),
                                   "end": (today + timedelta(days=7)).isoformat()}])
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        leave_min_enabled=False, simple_outside_temp=30, change_hours=0)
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
                        simple_outside_temp=30, change_hours=0)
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
    assert response == {"result": f"Anna: away 4 day(s) on {tomorrow.isoformat()}"}
    assert len(events) == 1
    response = await hass.services.async_call("home_heating", "presence_answer", {"person": "Bob", "answer": "no"},
                                              blocking=True, return_response=True)
    assert response["result"].startswith("unknown person 'Bob'")


async def test_presence_watchdog(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, presence_enabled=True, presence_people="")
    checks = entry.runtime_data.status()["watchdog"]["checks"]
    assert checks["presence"]["state"] == "warning"


async def test_work_answers_add_a_work_period(hass: HomeAssistant, mqtt_mock) -> None:
    events = fake_calendar(hass, [])
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna")
    c = entry.runtime_data
    await c.async_ask_presence()
    assert (await c.async_presence_answer("Rick", "werk")).startswith("Rick: at work")
    await c.async_presence_answer("Anna", "no")  # away and at work: the house is empty during working hours
    assert len(events) == 1 and events[0]["summary"] == "Work (from the answers)"
    tomorrow = (dt_util.now() + timedelta(days=1)).date().isoformat()
    assert events[0]["start"].startswith(f"{tomorrow}T08:00") and events[0]["end"].startswith(f"{tomorrow}T17:00")


async def test_presence_buttons_in_the_home_assistant_app(hass: HomeAssistant) -> None:
    events = fake_calendar(hass, [])
    sent = []
    hass.services.async_register("notify", "mobile_app_pixel", lambda call: sent.append(dict(call.data)))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick", presence_phones="Rick: pixel")  # short for notify.mobile_app_pixel
    c = entry.runtime_data
    await c.async_ask_presence()
    await hass.async_block_till_done()
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    question = sent[-1]
    assert question["message"].startswith("Rick, will you be at home tomorrow?")
    assert [b["title"] for b in question["data"]["actions"]] == ["Yes", "Work", "No"]
    assert question["data"]["tag"] == "home_heating_presence_rick"

    # tap No: away tomorrow, the confirmation replaces the question and offers longer
    hass.bus.async_fire("mobile_app_notification_action", {"action": question["data"]["actions"][2]["action"]})
    await hass.async_block_till_done()
    assert c.presence["answers"] == {"Rick": 1}
    assert (events[0]["start"], events[0]["end"]) == (tomorrow.isoformat(), (tomorrow + timedelta(days=1)).isoformat())
    confirm = sent[-1]
    assert confirm["message"].startswith("Away tomorrow ✓") and confirm["data"]["tag"] == question["data"]["tag"]
    assert [b["title"] for b in confirm["data"]["actions"]] == ["2 days", "3 days", "Home today"]

    # tap 3 days: the away period is made longer with the extra days
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm["data"]["actions"][1]["action"]})
    await hass.async_block_till_done()
    assert c.presence["answers"] == {"Rick": 3}
    assert (events[1]["start"], events[1]["end"]) == ((tomorrow + timedelta(days=1)).isoformat(),
                                                      (tomorrow + timedelta(days=3)).isoformat())
    assert sent[-1]["message"].startswith("Away 3 days from tomorrow ✓")

    # a button of an old question, and other apps' buttons, are ignored
    hass.bus.async_fire("mobile_app_notification_action", {"action": "HOME_HEATING_PRESENCE|2020-01-01|Rick|yes"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SOMETHING_ELSE"})
    await hass.async_block_till_done()
    assert c.presence["answers"] == {"Rick": 3} and len(events) == 2
    assert "not used" in sent[-1]["message"]


async def test_presence_phone_that_does_not_exist(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, presence_enabled=True, presence_people="Rick",
                        presence_phones="Rick: notify.mobile_app_gone")
    await entry.runtime_data.async_ask_presence()
    assert "notify.mobile_app_gone failed: this notify action does not exist" in entry.runtime_data.presence["error"]


async def test_presence_phone_name_and_old_warning(hass: HomeAssistant) -> None:
    sent = []
    hass.services.async_register("notify", "mobile_app_pixel_10", lambda call: sent.append(dict(call.data)))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, presence_enabled=True, presence_people="Rick",
                        presence_phones="Rick: notify.pixel_10")
    c = entry.runtime_data
    c.presence["error"] = "notify.pixel_10 failed: this notify action does not exist"  # from an older version
    hass.config_entries.async_update_entry(entry, options={**entry.options, "presence_phones": "rick: mobile_app_pixel_10"})
    await hass.async_block_till_done()
    assert c.status()["watchdog"]["checks"]["presence"]["state"] == "ok"  # new settings: the old error is gone
    await c.async_ask_presence()
    await hass.async_block_till_done()
    assert sent and sent[-1]["data"]["actions"][0]["title"] == "Yes"  # 'rick' matches 'Rick'

    hass.config_entries.async_update_entry(entry, options={**entry.options, "presence_phones": "Bob: mobile_app_pixel_10"})
    await hass.async_block_till_done()
    assert "Bob not in People" in c.status()["watchdog"]["checks"]["presence"]["message"]



class AnswerCalendar(CalendarEntity):
    """A calendar that can add, change and remove events, like the Local Calendar."""

    _attr_name = "Home Heating"
    _attr_supported_features = (CalendarEntityFeature.CREATE_EVENT | CalendarEntityFeature.DELETE_EVENT
                                | CalendarEntityFeature.UPDATE_EVENT)

    def __init__(self) -> None:
        self.entity_id = CALENDAR
        self.items: list[CalendarEvent] = []

    @property
    def event(self):
        return None

    async def async_get_events(self, hass, start_date, end_date):
        return list(self.items)

    async def async_create_event(self, **kwargs) -> None:
        self.items.append(CalendarEvent(start=kwargs["dtstart"], end=kwargs["dtend"], summary=kwargs["summary"],
                                        description=kwargs.get("description"), uid=str(len(self.items) + 1)))

    async def async_delete_event(self, uid, recurrence_id=None, recurrence_range=None) -> None:
        self.items = [e for e in self.items if e.uid != uid]

    async def async_update_event(self, uid, event, recurrence_id=None, recurrence_range=None) -> None:
        self.items = [CalendarEvent(start=event["dtstart"], end=event["dtend"], summary=event["summary"],
                                    description=event.get("description"), uid=uid) if e.uid == uid else e
                      for e in self.items]

    def periods(self) -> list[tuple[str, str]]:
        return [(str(e.start), str(e.end)) for e in self.items]


async def answer_calendar(hass: HomeAssistant) -> AnswerCalendar:
    await async_setup_component(hass, "calendar", {})
    cal = AnswerCalendar()
    await hass.data[DATA_COMPONENT].async_add_entities([cal])
    return cal


def day(offset: int) -> str:
    return (dt_util.now().date() + timedelta(days=offset)).isoformat()


async def test_away_person_is_not_asked_the_partner_is(hass: HomeAssistant) -> None:
    cal = await answer_calendar(hass)
    sent = []
    for phone in ("mobile_app_rick", "mobile_app_anna"):
        hass.services.async_register("notify", phone, lambda call, p=phone: sent.append((p, dict(call.data))))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna",
                        presence_phones="Rick: mobile_app_rick, Anna: mobile_app_anna")
    c = entry.runtime_data
    await c.async_ask_presence()
    await c.async_presence_answer("Rick", "no 21")  # three weeks away
    await c.async_presence_answer("Anna", "yes")
    assert cal.items == [] and c.presence["away_until"] == {"Rick": day(21)}

    # the next evening only Anna is asked; Rick counts as away
    sent.clear()
    with patch("homeassistant.util.dt.now", return_value=dt_util.now() + timedelta(days=1)):
        await c.async_ask_presence()
        assert [p for p, _ in sent] == ["mobile_app_anna"]
        assert c.presence["answers"] == {"Rick": 20} and c.presence["not_asked"] == ["Rick"]
        await c.async_presence_answer("Anna", "no 2")  # now the house is empty: 2 days
    assert cal.periods() == [(day(2), day(4))]


async def test_home_today_shortens_the_away_period(hass: HomeAssistant) -> None:
    cal = await answer_calendar(hass)
    cal.items.append(CalendarEvent(start=dt_util.now().date() + timedelta(days=1),
                                   end=dt_util.now().date() + timedelta(days=9), summary="Away skiing", uid="own"))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna")
    c = entry.runtime_data
    await c.async_ask_presence()
    await c.async_presence_answer("Rick", "no 7")
    await c.async_presence_answer("Anna", "no 7")
    assert cal.periods()[1] == (day(1), day(8))

    # two days later Rick taps 'Home today': the away period from the answers ends today, the own event stays
    later = dt_util.now() + timedelta(days=3)
    with patch("homeassistant.util.dt.now", return_value=later):
        hass.bus.async_fire("mobile_app_notification_action", {"action": f"HOME_HEATING_PRESENCE|{day(1)}|Rick|home"})
        await hass.async_block_till_done()
    assert cal.periods() == [(day(1), day(9)), (day(1), day(3))]
    assert "Rick" not in c.presence["away_until"]


async def test_yes_after_all_removes_the_away_period(hass: HomeAssistant) -> None:
    cal = await answer_calendar(hass)
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna")
    c = entry.runtime_data
    await c.async_ask_presence()
    await c.async_presence_answer("Rick", "no 3")
    await c.async_presence_answer("Anna", "no 3")
    assert cal.periods() == [(day(1), day(4))]
    await c.async_presence_answer("Anna", "no 1")  # shorter
    assert cal.periods() == [(day(1), day(2))]
    await c.async_presence_answer("Anna", "yes")  # home after all
    assert cal.periods() == []
    await c.async_presence_answer("Anna", "no 2")  # away again: added again, not twice
    await c.async_presence_answer("Anna", "no 2")
    assert cal.periods() == [(day(1), day(3))]


async def test_home_tomorrow_switches(hass: HomeAssistant) -> None:
    """Each person's input_boolean shows their answer, and switching it corrects the answer."""
    cal = await answer_calendar(hass)
    for name in ("rick", "anna"):
        hass.states.async_set(f"input_boolean.tomorrow_home_{name}", "off")

    def turn(call, state):
        hass.states.async_set(call.data["entity_id"], state, context=call.context)

    hass.services.async_register("input_boolean", "turn_on", lambda call: turn(call, "on"))
    hass.services.async_register("input_boolean", "turn_off", lambda call: turn(call, "off"))
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, smart_enabled=True, away_calendar=CALENDAR,
                        presence_enabled=True, presence_people="Rick, Anna",
                        presence_switches="rick: input_boolean.tomorrow_home_rick, Anna: input_boolean.tomorrow_home_anna")
    c = entry.runtime_data
    state = lambda n: hass.states.get(f"input_boolean.tomorrow_home_{n}").state

    await c.async_ask_presence()  # no answer counts as home: both switches on
    await hass.async_block_till_done()
    assert (state("rick"), state("anna")) == ("on", "on") and c.presence["answers"] == {}

    await c.async_presence_answer("Rick", "no")
    await c.async_presence_answer("Anna", "no")
    await hass.async_block_till_done()
    assert (state("rick"), state("anna")) == ("off", "off") and len(cal.items) == 1

    # Rick answered wrongly: switching his switch on makes it yes, the away period from the answers goes
    hass.states.async_set("input_boolean.tomorrow_home_rick", "on")
    await hass.async_block_till_done()
    assert c.presence["answers"] == {"Rick": 0, "Anna": 1} and cal.items == []

    # and off again: no, one day
    hass.states.async_set("input_boolean.tomorrow_home_rick", "off")
    await hass.async_block_till_done()
    assert c.presence["answers"] == {"Rick": 1, "Anna": 1}
    assert c._checks({}, 0)["presence"] == ("ok", "")
