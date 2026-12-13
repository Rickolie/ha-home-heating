"""Learning mode, the day log and the upload in a real Home Assistant core."""

import base64
import json
from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from tests.integration.test_controller import setup, tick
from tests.integration.test_smart import OUTSIDE

POWER, INSIDE = "sensor.sparrow_p60_heat_pump", "sensor.inside"
API = "https://api.github.com/repos/me/heating-data"


async def test_learning_uses_and_logs_a_variant(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5", POWER: "800", INSIDE: "20.2"}, stub_devices=False,
                        in_inside_temp=[INSIDE], smart_enabled=True, learn_enabled=True,
                        learn_level=False, learn_boost=False, learn_curve=False, change_hours=3)
    c = entry.runtime_data
    today = c.day_log[dt_util.now().date().isoformat()]
    exp = today["experiment"]
    assert exp["param"] == "change" and exp["label"] == "2 h" and exp["set"] == {"change_hours": 2}
    assert today["settings"]["change_hours"] == 2  # the setting that was used, logged
    assert c.s["change_hours"] == 3  # the saved setting is not changed
    learning = c.status()["learning"]
    assert learning["today"]["label"] == "2 h" and learning["running"]["variants_planned"] == ["2 h", "3 h (as set)", "4 h"]

    # switched off during the day: the setting is back, the day does not count
    hass.config_entries.async_update_entry(entry, options={**entry.options, "learn_enabled": False})
    await hass.async_block_till_done()
    await tick(hass, entry)
    assert exp["stopped"] and today["settings"]["change_hours"] == 3


async def test_day_log_download(hass: HomeAssistant, hass_ws_client) -> None:
    entry = await setup(hass, {OUTSIDE: "5", POWER: "800", INSIDE: "20.2"}, stub_devices=False,
                        in_inside_temp=[INSIDE])
    await tick(hass, entry)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "home_heating/log"})
    log = (await client.receive_json())["result"]
    assert log["days"][0]["date"] == dt_util.now().date().isoformat()
    assert log["days"][0]["settings"]["change_hours"] == 3
    assert log["csv"].startswith("date,hours,outside_avg")


async def test_token_is_never_sent_to_the_page(hass: HomeAssistant, hass_ws_client) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "home_heating/save", "settings": {"github_token": "secret-1"}})
    assert (await client.receive_json())["result"]["settings"]["github_token"] == "********"
    await client.send_json({"id": 2, "type": "home_heating/config"})
    assert (await client.receive_json())["result"]["settings"]["github_token"] == "********"
    # the mask coming back keeps the token
    await client.send_json({"id": 3, "type": "home_heating/save", "settings": {"github_token": "********", "github_repo": "me/x"}})
    await client.receive_json()
    await hass.async_block_till_done()
    assert entry.runtime_data.s["github_token"] == "secret-1"


async def test_upload_to_a_private_repository(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await setup(hass, {OUTSIDE: "5", POWER: "800"}, stub_devices=False,
                        upload_enabled=True, github_repo="me/heating-data", github_token="tok-x7q")
    aioclient_mock.get(API, json={"private": True})
    aioclient_mock.get(f"{API}/contents/home-heating/days.csv", json={"sha": "abc"})
    aioclient_mock.get(f"{API}/contents/home-heating/log.json", status=404, json={})
    aioclient_mock.put(f"{API}/contents/home-heating/days.csv", status=200, json={})
    aioclient_mock.put(f"{API}/contents/home-heating/log.json", status=201, json={})
    aioclient_mock.get(f"{API}/contents/home-heating/status.json", status=404, json={})
    aioclient_mock.put(f"{API}/contents/home-heating/status.json", status=201, json={})
    message = await entry.runtime_data.async_upload()
    assert message.startswith("uploaded 1 days to me/heating-data")
    puts = [(str(url), body) for method, url, body, _headers in aioclient_mock.mock_calls if method.lower() == "put"]
    assert puts[0][1]["sha"] == "abc" and "sha" not in puts[1][1]
    assert base64.b64decode(puts[0][1]["content"]).decode().startswith("date,")
    assert json.loads(base64.b64decode(puts[1][1]["content"]))["days"][0]["kwh"] >= 0
    status = json.loads(base64.b64decode(puts[2][1]["content"]))
    assert status["settings"]["github_token"] == "********" and "feedforward" in status["status"]
    assert "tok-x7q" not in base64.b64decode(puts[2][1]["content"]).decode()
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["Authorization"] == "Bearer tok-x7q"


async def test_public_repository_is_refused(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, github_repo="me/heating-data", github_token="tok")
    aioclient_mock.get(API, json={"private": False})
    message = await entry.runtime_data.async_upload()
    assert "is public: not uploaded" in message
    assert not any(method.lower() == "put" for method, *_ in aioclient_mock.mock_calls)
    assert entry.runtime_data.status()["learning"]["upload"]["ok"] is False


async def test_day_log_shows_who_sets_the_water_temperature(hass: HomeAssistant) -> None:
    water = "sensor.sparrow_p60_heat_pump_water_target_temperature"
    entry = await setup(hass, {OUTSIDE: "5", POWER: "800", water: "32.1"}, stub_devices=False, hp_enabled=True,
                        outputs_enabled=True, out_water_temp_entity="", simple_enabled=False)
    c = entry.runtime_data
    await tick(hass, entry)
    later = dt_util.utcnow() + timedelta(minutes=1)
    with patch("homeassistant.util.dt.utcnow", return_value=later), \
         patch("homeassistant.util.dt.now", return_value=dt_util.as_local(later)):
        await tick(hass, entry)
    day = c.export()["days"][-1]
    assert day["settings"]["writes_water_temp"] is False
    assert day["water_calc_avg"] == 32.5 and day["water_hp_avg"] == 32.1  # lookup table at 5 °C vs the heat pump
    assert day["priced_share"] == 0  # no price sensor: the fixed price
    assert "only calculated" in c.status()["watchdog"]["checks"]["hp_output"]["message"]
    assert c.status()["price_now"] == {"price": 0.3, "from_sensor": False}


async def test_short_cycles_are_detected(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5", POWER: "0"}, stub_devices=False, short_cycle_alert=2)
    c = entry.runtime_data
    start = dt_util.utcnow()
    # three runs of 10 minutes, then one of 40 minutes
    for minutes, power in [(1, 800), (11, 0), (20, 800), (30, 0), (40, 800), (50, 0), (60, 800), (100, 0)]:
        hass.states.async_set(POWER, str(power))
        when = start + timedelta(minutes=minutes)
        with patch("homeassistant.util.dt.utcnow", return_value=when), \
             patch("homeassistant.util.dt.now", return_value=dt_util.as_local(when)):
            await tick(hass, entry)
    cycling = c.status()["cycling"]
    assert (cycling["starts"], cycling["short_cycles"]) == (4, 3)
    check = c.status()["watchdog"]["checks"]["cycling"]
    assert check["state"] == "warning" and "3 runs shorter than 30 min" in check["message"]


async def test_watchdog_warns_when_nothing_is_written(hass: HomeAssistant) -> None:
    entry = await setup(hass, {OUTSIDE: "5"}, stub_devices=False, hp_enabled=False, outputs_enabled=False)
    checks = entry.runtime_data.status()["watchdog"]["checks"]
    assert checks["outputs"]["state"] == "warning" and "nothing is written" in checks["outputs"]["message"]
    assert checks["hp_output"]["state"] == "warning" and "'Control the heat pump' is off" in checks["hp_output"]["message"]
