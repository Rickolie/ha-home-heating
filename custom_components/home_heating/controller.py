"""The controller: reads Home Assistant, runs the algorithms, writes to the devices.

Every `update_interval` seconds:
1. read all inputs (master + backups)
2. heat pump feedforward, ventilation boost and boiler decisions (logic/)
3. write to the devices, only what has to change, switches off first and on one second later
4. watchdog checks, alerts to MQTT and as a Home Assistant event

The weather forecast is fetched every 30 minutes, the history is recalculated daily.
State that must survive a restart (simple schedule stop, legionella, plans, watchdog) is stored.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections import deque
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import settings as settings_mod
from .const import (
    EVENT_ALERT,
    FORECAST_INTERVAL_MIN,
    HISTORY_INPUTS,
    INPUTS,
    SIGNAL_UPDATE,
    STORE_KEY,
    STORE_VERSION,
    VERSION,
)
from .logic import boiler as boiler_logic
from .logic import boiler_loss as loss_logic
from .logic import feedforward as ff_logic
from .logic import history as history_logic
from .logic import learning as learning_logic
from .logic import presence as presence_logic
from .logic import prices as price_logic
from .logic import smart as smart_logic
from .logic import solar as solar_logic
from .logic import ventilation as vent_logic
from .logic.inputs import Reading, Source, rolling_average, select
from .logic.watchdog import Watchdog

_LOGGER = logging.getLogger(__name__)

ON, OFF = "on", "off"


@dataclass
class Action:
    """One service call to a device."""

    entity_id: str
    domain: str
    service: str
    data: dict
    description: str
    want: tuple[str, Any]  # ("state", "on") or ("value", 35.0): what the device must show afterwards
    first: bool = False  # switched off: before the others


LEAK_MIN_DIFF = 10.0  # °C boiler warmer than the CV water before a leak can matter
CHANGED_OUTSIDE_WARN_S = 3600  # warn this long after a device was last changed by someone else


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _iso(ts: float | None) -> str | None:
    return None if ts is None else dt_util.as_local(datetime.fromtimestamp(ts, UTC)).isoformat()


class Controller:
    """Runs Home Heating for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.s = settings_mod.merged(entry.options)
        self._store: Store = Store(hass, STORE_VERSION, STORE_KEY)
        self._lock = asyncio.Lock()
        self._unsubs: list = []
        self._schedule_unsubs: list = []

        self.ff_state = ff_logic.FeedforwardState()
        self.boiler_state = boiler_logic.BoilerState()
        self.vent_active = False
        self.vent_previous: Any = None  # fan percentage before the boost
        self.price_plan: dict | None = None
        self.watchdog = Watchdog()
        self.history: dict | None = None
        self.history_error: str | None = None
        self.history_running = False
        self.forecast: list[tuple[float, float]] | None = None
        self.forecast_fetched: float | None = None
        self.forecast_error: str | None = None
        self.outside_samples: deque[tuple[float, float]] = deque()
        self.commands: dict[str, dict] = {}  # entity -> command that has to be followed
        self.command_failures: dict[str, str] = {}
        self.rounds: dict[str, bool] = {}  # entity -> the device rounds a written value to its step
        self.followed: dict[str, dict] = {}  # entity -> last command the device took
        self.changed_outside: dict[str, dict] = {}  # entity -> {at, message}: changed by someone else
        # boiler heat loss: measured periods, the fit, the period being measured, the leak warning
        self.boiler_loss: dict = {"periods": [], "fit": loss_logic.fit([])}
        self._loss_window: dict | None = None
        self._loss_last: float | None = None
        self._leak_since: float | None = None
        self.element_check: tuple[float, float] | None = None  # (since, boiler temp) while the element heats
        self.boiler_heating_problem: str | None = None
        self.actions_log: deque[dict] = deque(maxlen=30)
        self.dry_run_last: dict[str, str] = {}  # entity -> last logged dry-run action, logged once
        self.run_error: str | None = None
        self.data: dict = {}
        # smart heating
        self.events: list[tuple[datetime, datetime, str]] = []  # calendar events
        self.events_error: str | None = None
        self.smart_plan: dict | None = None  # cheapest hours of the day for the boost
        self.target_state: list | None = None  # the change of the target in progress: [from, to, start]
        self.day_log: dict[str, dict] = {}  # date -> sums of that day (learning.day_values)
        self._last_tick: float | None = None
        self._running: bool | None = None  # compressor running at the previous run
        self._run_start: float | None = None  # when the compressor started
        self._lowered: bool | None = None  # in a work or away period at the previous run
        self._prices: tuple[float, list] | None = None  # (fetched, price slots)
        # learning mode
        self.learning: dict = {"param": None, "run": None, "results": {}}
        self.upload: dict = {}
        self.solar_cycle: float | None = None  # when the solar limit last changed (start of the cycle)
        # away_until: per person the last day away by their answer; away_end: away from the answers is in the
        # calendar until this date (exclusive); work_created: dates with a work period from the answers
        self.presence: dict = {"date": None, "answers": {}, "asked": None, "away_until": {}, "away_end": None,
                               "work_created": [], "error": None}
        self._mqtt_unsub = None
        self._switch_unsub = None
        self._own_contexts: deque[str] = deque(maxlen=20)  # switch changes made by Home Heating itself

    # ----------------------------------------------------------------------------- life cycle

    async def async_start(self) -> None:
        await self._async_restore()
        self._schedule()
        self._unsubs.append(self.hass.bus.async_listen("mobile_app_notification_action", self._async_button))

    async def async_started(self) -> None:
        """Home Assistant is running: fill the 24 h average and get forecast and history."""
        await self._async_prefill_outside()
        await self.async_refresh_forecast()
        await self.async_refresh_calendar()
        await self._async_subscribe_answers()
        self._subscribe_switches()
        await self.async_tick()
        # always at start-up: the stored result has no list of days (graphs) and may be from long ago
        self.hass.async_create_background_task(self.async_recalculate_history(), "home_heating history")

    async def async_stop(self) -> None:
        if self._switch_unsub:
            self._switch_unsub()
            self._switch_unsub = None
        if self._mqtt_unsub:
            self._mqtt_unsub()
            self._mqtt_unsub = None
        for unsub in self._unsubs + self._schedule_unsubs:
            unsub()
        self._unsubs.clear()
        self._schedule_unsubs.clear()
        await self._store.async_save(self._store_data())

    def _schedule(self) -> None:
        for unsub in self._schedule_unsubs:
            unsub()
        hour, minute = (int(p) for p in self.s["history_time"].split(":"))
        self._schedule_unsubs = [
            async_track_time_interval(self.hass, self._async_interval, timedelta(seconds=self.s["update_interval"])),
            async_track_time_interval(self.hass, self._async_forecast_interval, timedelta(minutes=FORECAST_INTERVAL_MIN)),
            async_track_time_change(self.hass, self._async_history_time, hour=hour, minute=minute, second=0),
            async_track_time_interval(self.hass, self._async_calendar_interval, timedelta(minutes=15)),
        ]
        ask_hour, ask_minute = (int(p) for p in self.s["presence_time"].split(":"))
        self._schedule_unsubs.append(
            async_track_time_change(self.hass, self._async_presence_time, hour=ask_hour, minute=ask_minute, second=0))

    async def async_apply_settings(self) -> None:
        """Settings changed on the sidebar page or with a switch."""
        self.s = settings_mod.merged(self.entry.options)
        self._schedule()
        self.smart_plan = None  # the cheapest hours may have changed
        self.presence["error"] = None  # perhaps solved by the new settings; the next question tells
        await self.async_refresh_calendar()
        await self._async_subscribe_answers()
        self._subscribe_switches()
        await self.async_tick()

    async def _async_calendar_interval(self, _now=None) -> None:
        await self.async_refresh_calendar()

    async def _async_presence_time(self, _now=None) -> None:
        await self.async_ask_presence()

    async def _async_interval(self, _now=None) -> None:
        await self.async_tick()

    async def _async_forecast_interval(self, _now=None) -> None:
        await self.async_refresh_forecast()

    async def _async_history_time(self, _now=None) -> None:
        await self.async_recalculate_history()
        if self.s["upload_enabled"]:
            await self.async_upload()

    # ----------------------------------------------------------------------------- store

    async def _async_restore(self) -> None:
        data = await self._store.async_load() or {}
        self.ff_state = ff_logic.FeedforwardState(**data.get("feedforward", {}))
        self.boiler_state = boiler_logic.BoilerState(**data.get("boiler", {}))
        self.vent_active = data.get("vent_active", False)
        self.vent_previous = data.get("vent_previous")
        self.price_plan = data.get("price_plan")
        self.watchdog = Watchdog.from_dict(data.get("watchdog"))
        self.history = data.get("history")
        self.presence = {**self.presence, **(data.get("presence") or {})}
        self.day_log = data.get("day_log") or {}
        self.target_state = data.get("target_state")
        self.learning = {**self.learning, **(data.get("learning") or {})}
        self.upload = data.get("upload") or {}
        self.solar_cycle = data.get("solar_cycle")
        self.boiler_loss = {**self.boiler_loss, **(data.get("boiler_loss") or {})}
        forecast = data.get("forecast") or {}
        if forecast.get("points"):
            self.forecast = [tuple(p) for p in forecast["points"]]
            self.forecast_fetched = forecast.get("fetched")

    def _store_data(self) -> dict:
        history = {k: v for k, v in (self.history or {}).items() if k != "days"} if self.history else None
        return {
            "feedforward": asdict(self.ff_state),
            "boiler": asdict(self.boiler_state),
            "vent_active": self.vent_active,
            "vent_previous": self.vent_previous,
            "price_plan": self.price_plan,
            "watchdog": self.watchdog.to_store(),
            "history": history,
            "forecast": {"points": self.forecast, "fetched": self.forecast_fetched} if self.forecast else None,
            "presence": self.presence,
            "target_state": self.target_state,
            "day_log": dict(sorted(self.day_log.items())[-400:]),
            "learning": self.learning,
            "upload": self.upload,
            "solar_cycle": self.solar_cycle,
            "boiler_loss": self.boiler_loss,
        }

    # ----------------------------------------------------------------------------- reading

    def _read(self, key: str, now: float) -> Reading:
        numeric = INPUTS[key][2]
        sources = []
        for entity_id in self.s.get(key) or []:
            st = self.hass.states.get(entity_id)
            if st is None:
                sources.append(Source(entity_id, None))
                continue
            reported = getattr(st, "last_reported", None) or st.last_updated
            sources.append(Source(entity_id, st.state, now - reported.timestamp()))
        deviation = self.s["input_max_deviation"] if INPUTS[key][1] == "°C" else 0
        return select(sources, numeric, self.s["input_max_age_minutes"] * 60, deviation)

    async def _async_prefill_outside(self) -> None:
        """The 24 h average from the recorder, so it is right directly after a restart."""
        entity_ids = (self.s["in_outside_temp"] or [])[:1]
        if not entity_ids:
            return
        start = dt_util.utcnow() - timedelta(hours=25)
        try:
            states = await self._async_recorder(
                lambda: self._recorder_states(start, entity_ids).get(entity_ids[0], [])
            )
        except Exception as err:  # noqa: BLE001 - the average fills itself in 24 h
            _LOGGER.warning("Could not read the outside temperature history: %s", err)
            return
        for t, value in states:
            value = _float(value)
            if value is not None:
                self.outside_samples.append((t, value))

    # ----------------------------------------------------------------------------- recorder

    async def _async_recorder(self, job):
        if "recorder" not in self.hass.config.components:
            raise RuntimeError("the recorder is not running")
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415

        return await get_instance(self.hass).async_add_executor_job(job)

    def _recorder_states(self, start: datetime, entity_ids: list[str]) -> dict[str, list[tuple[float, str]]]:
        """State changes since start: {entity: [(timestamp, state)]}. Runs in the recorder thread."""
        from homeassistant.components.recorder import history as rec_history  # noqa: PLC0415

        raw = rec_history.get_significant_states(
            self.hass, start, None, entity_ids, None,
            include_start_time_state=True, significant_changes_only=False,
            minimal_response=True, no_attributes=True,
        )
        result = {}
        for entity_id, rows in raw.items():
            points = []
            for row in rows:
                if isinstance(row, State):
                    points.append((row.last_changed.timestamp(), row.state))
                else:
                    changed = row.get("last_changed")
                    ts = dt_util.parse_datetime(changed).timestamp() if isinstance(changed, str) else float(changed)
                    points.append((ts, row.get("state")))
            result[entity_id] = points
        return result

    def _recorder_statistics(self, start: datetime, entity_ids: list[str]) -> dict:
        from homeassistant.components.recorder import statistics as rec_stats  # noqa: PLC0415

        rows = rec_stats.statistics_during_period(
            self.hass, start, None, set(entity_ids), "hour", None, {"mean", "min", "max"}
        )
        return {
            entity_id: [
                {"start": r["start"] if isinstance(r["start"], (int, float)) else r["start"].timestamp(),
                 "mean": r.get("mean"), "min": r.get("min"), "max": r.get("max")}
                for r in data
            ]
            for entity_id, data in rows.items()
        }

    async def async_recalculate_history(self) -> None:
        """Daily averages from all history (state history + long-term statistics)."""
        if self.history_running:
            return
        self.history_running = True
        try:
            keys = {key: (self.s[setting] or [None])[0] for key, setting in HISTORY_INPUTS.items()}
            entity_ids = [e for e in keys.values() if e]
            if not keys["outside"] or not keys["power"]:
                self.history_error = "outside temperature or heat pump power not configured"
                return
            start = datetime(2000, 1, 1, tzinfo=UTC)
            states, statistics = await self._async_recorder(
                lambda: (self._recorder_states(start, entity_ids), self._recorder_statistics(start, entity_ids))
            )
            history = {key: states.get(e, []) for key, e in keys.items() if e}
            stats = {key: statistics.get(e, []) for key, e in keys.items() if e}
            tz = dt_util.get_time_zone(self.hass.config.time_zone)
            result = await self.hass.async_add_executor_job(
                history_logic.calculate, history, stats, dt_util.utcnow().timestamp(), tz, self.s, self.mixed_days()
            )
            if result is None:
                self.history_error = "no days found on which the heat pump has been used"
            else:
                self.history, self.history_error = result, None
        except RuntimeError as err:
            self.history_error = str(err)
        except Exception as err:  # noqa: BLE001 - reported by the watchdog
            _LOGGER.exception("History calculation failed")
            self.history_error = f"calculation failed: {err}"
        finally:
            self.history_running = False
        await self.async_tick()

    # ----------------------------------------------------------------------------- forecast

    async def async_refresh_forecast(self) -> None:
        entity_id = self.s["weather_entity"]
        if not entity_id:
            self.forecast_error = "no weather entity"
            return
        try:
            response = await self.hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
                blocking=True, return_response=True,
            )
            items = (response or {}).get(entity_id, {}).get("forecast") or []
            points = []
            for item in items:
                t = dt_util.parse_datetime(str(item.get("datetime")))
                temp = _float(item.get("temperature"))
                if t is not None and temp is not None:
                    points.append((t.timestamp(), temp))
            if not points:
                raise ValueError("empty forecast")
            self.forecast = sorted(points)
            self.forecast_fetched = dt_util.utcnow().timestamp()
            self.forecast_error = None
        except Exception as err:  # noqa: BLE001 - reported by the watchdog, current temperature is used
            self.forecast_error = str(err) or type(err).__name__
            _LOGGER.debug("Forecast not available: %s", err)

    # ----------------------------------------------------------------------------- run

    async def async_tick(self) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            try:
                await self._async_run()
                self.run_error = None
            except Exception as err:  # noqa: BLE001 - keep running, reported by the watchdog
                _LOGGER.exception("Home Heating run failed")
                self.run_error = f"{type(err).__name__}: {err}"
                await self._async_watchdog({}, dt_util.utcnow().timestamp())
            async_dispatcher_send(self.hass, SIGNAL_UPDATE)
            self._store.async_delay_save(self._store_data, 30)

    async def _async_run(self) -> None:
        now = dt_util.now()
        ts = now.timestamp()
        # learning mode: today's variant changes a few settings
        s = {**self.s, **self._learning_today(now)}

        self._detect_changes_outside(ts)  # before writing: Home Heating would write its value back

        # 1. Inputs
        readings = {key: self._read(key, ts) for key in INPUTS}
        outside = readings["in_outside_temp"].value
        inside = readings["in_inside_temp"].value
        if outside is not None:
            self.outside_samples.append((ts, outside))
        while self.outside_samples and self.outside_samples[0][0] < ts - 25 * 3600:
            self.outside_samples.popleft()
        outside_avg = rolling_average(list(self.outside_samples), ts, 24)

        # 2. Solar limit: what to do with the solar surplus while exporting costs money
        solar = self._solar(readings, ts, s)

        # 2a. Smart heating: the target inside temperature, changing gradually in the change time
        smart = None
        used = None
        s_ff = s
        target_steady, target_changing = True, False
        if s["smart_enabled"]:
            self._plan_smart(now)
            forecast_ok = bool(self.forecast and self.forecast_fetched
                               and ts - self.forecast_fetched < s["forecast_max_age_hours"] * 3600)
            smart = smart_logic.decide(
                smart_logic.SmartInput(
                    now=now, outside=outside, forecast=self.forecast if forecast_ok else None,
                    model=(self.history or {}).get("model"),
                    in_cheap_slot=s["boost_price_enabled"] and price_logic.in_plan(self.smart_plan, ts),
                    solar_next_hour=readings["in_solar_next_hour"].value, events=self.events,
                    surplus=solar.boost, inside=inside,
                ),
                s,
            )
            used, self.target_state = smart_logic.follow(self.target_state, smart.target, ts, s["change_hours"])
            s_ff = {**s, "target_inside": used}
            target_steady = smart.strategy == "normal" and smart_logic.steady(self.target_state, ts, s["change_hours"])
            target_changing = smart_logic.changing(self.target_state, ts, s["change_hours"])
        else:
            self.target_state = None

        # 2b. Heat pump feedforward (also calculated when control is off, to compare)
        ff = ff_logic.calculate(
            ff_logic.FeedforwardInput(
                now=now, outside=outside, outside_avg_24h=outside_avg, inside=inside,
                forecast=self.forecast, forecast_fetched=self.forecast_fetched,
                history_fit=(self.history or {}).get("fit"),
                history_model=(self.history or {}).get("model"), target_steady=target_steady,
                target_changing=target_changing,
            ),
            s_ff, self.ff_state,
        )
        self._log_day(now, ts, smart, used, readings, s, ff)

        # 2c. Ventilation boost
        if s["vent_enabled"]:
            vent_active, vent_reason = vent_logic.boost(outside, inside, s, self.vent_active)
        else:
            vent_active, vent_reason = False, "disabled"
        vent_changed = vent_active != self.vent_active

        # 2d. Boiler
        holiday = readings["in_holiday"].value in ("on", "true", "home_away", "True")
        if s["price_enabled"]:
            self._plan_prices(now, readings)
        boiler_logic.legionella_due(now, s, self.boiler_state)
        element_state = self._state(s["element_switch"])
        boiler = boiler_logic.decide(
            boiler_logic.BoilerInput(
                temp=readings["in_boiler_temp"].value, cv_temp=readings["in_cv_temp"].value,
                solar_next_hour=readings["in_solar_next_hour"].value, holiday=holiday,
                element_on=None if element_state is None else element_state == ON,
                in_price_slot=s["price_enabled"] and price_logic.in_plan(self.price_plan, ts),
                low_return_price=solar.boiler,
            ),
            s, self.boiler_state,
        )

        loss_view = self._boiler_loss(now, ts, readings, ff)

        # 3. Outputs
        actions: list[Action] = []
        if s["hp_enabled"] and ff.available:
            actions += self._heat_pump_actions(ff)
        if s["vent_entity"] and vent_changed:
            actions += self._vent_actions(vent_active)  # also back to normal when the boost is disabled
        if s["boiler_enabled"] and boiler.available:
            actions += self._boiler_actions(boiler)
        if s["solar_enabled"] and s["solar_limit_entity"] and solar.limit is not None:
            # back to 100 % always; a smaller change only when it is worth a write
            min_change = 0.5 if solar.limit >= 100 else s["solar_min_change"]
            actions += self._set_number(s["solar_limit_entity"], solar.limit, "Solar limit", min_change)
        await self._async_execute(actions, ts)
        self.vent_active = vent_active

        # 4. Watchdog
        self.data = {
            "updated": now.isoformat(),
            "version": VERSION,
            "outputs_enabled": s["outputs_enabled"],
            "inputs": {key: {**asdict(r), "unit": INPUTS[key][1]} for key, r in readings.items()},
            "outside_avg_24h": None if outside_avg is None else round(outside_avg, 1),
            "feedforward": asdict(ff),
            "ventilation": {"active": vent_active, "reason": vent_reason},
            "boiler": {**asdict(boiler), "legionella": self.boiler_state.legionella, "holiday": holiday,
                       "price_plan": self._plan_view()},
            "cycling": self._cycling_view(now),
            "boiler_loss": loss_view,
            "price_now": dict(zip(("price", "from_sensor"), self._price_now(ts), strict=True)),
            "water_written_to": s["out_water_temp_entity"] if s["outputs_enabled"] and s["hp_enabled"] else None,
            "smart": self._smart_view(smart, used, now),
            "solar": self._solar_view(solar, readings, s),
            "learning": self._learning_view(now),
            "presence": {**self.presence, "people": presence_logic.people(s["presence_people"])},
            "history": {k: v for k, v in (self.history or {}).items() if k != "days"} or None,
            # the days as dots for the graphs: [outside, water, COP, inside, power]
            "history_points": [
                [d.get("outside_temp_avg"), d.get("water_target_temp_avg"), d.get("cop_avg"), d.get("inside_temp_avg"),
                 d.get("power_avg")]
                for d in (self.history or {}).get("days") or []
            ],
            "history_error": self.history_error,
            "forecast": {"points": len(self.forecast or []), "fetched": _iso(self.forecast_fetched),
                         "error": self.forecast_error},
            "actions": list(self.actions_log),
        }
        await self._async_watchdog(readings, ts)
        await self._async_publish_status()

    # ----------------------------------------------------------------------------- price plan

    def _plan_prices(self, now: datetime, readings: dict[str, Reading], force: bool = False) -> None:
        s = self.s
        hour, minute = (int(p) for p in s["price_plan_time"].split(":"))
        today = now.date().isoformat()
        due = (now.hour, now.minute) >= (hour, minute)
        if not force and (not due or (self.price_plan or {}).get("date") == today):
            return
        slots = self._price_slots()
        remaining = readings["in_solar_remaining_today"].value
        self.price_plan = price_logic.plan_day(now, s, slots, remaining)
        self.price_plan["prices"] = len(slots)

    def _day(self, now: datetime) -> dict:
        today = now.date().isoformat()
        day = self.day_log.setdefault(today, {})
        day["date"] = today
        for key in ("total_s", "normal_s", "lowered_s", "boost_s", "kwh", "cost", "outside_sum", "outside_s",
                    "inside_sum", "inside_s", "inside_normal_sum", "inside_normal_s", "solar_limited_s",
                    "export_kwh", "export_cost", "priced_s", "water_calc_sum", "water_calc_s",
                    "water_hp_sum", "water_hp_s", "run_s", "boiler_room_kwh", "boiler_cv_kwh"):
            day.setdefault(key, 0.0)
        day.setdefault("starts", 0)
        day.setdefault("short_cycles", 0)
        day.setdefault("returns", [])
        return day

    def _log_day(self, now: datetime, ts: float, smart, used: float | None, readings: dict[str, Reading],
                 s: dict, ff: ff_logic.FeedforwardResult) -> None:
        """Sums per day, for the learning mode and the history: energy, cost, temperatures, compressor
        starts, how long the target was normal / lowered / boosted, and the settings that were used.
        Days where smart heating changed the target for a large part are left out of the history curves
        (their averages mix two situations)."""
        day = self._day(now)
        day["settings"] = {k: s.get(k) for k in learning_logic.SNAPSHOT}
        # who sets the water temperature: only Home Heating when all three are set
        day["settings"]["writes_water_temp"] = bool(s["outputs_enabled"] and s["hp_enabled"] and s["out_water_temp_entity"])
        inside, outside = readings["in_inside_temp"].value, readings["in_outside_temp"].value
        power = readings["in_heat_pump_power"].value
        running = power is not None and power > s["min_run_power"]
        if running and self._running is False:
            day["starts"] += 1
            self._run_start = ts
        elif not running and self._running and self._run_start is not None:
            # a run ended: short cycle?
            if ts - self._run_start < s["short_cycle_minutes"] * 60:
                day["short_cycles"] += 1
            self._run_start = None
        self._running = running
        strategy = smart.strategy if smart else "normal"
        lowered = strategy in ("away", "work", "warming up", "leaving")
        if self._lowered and not lowered and inside is not None:
            day["returns"].append(round(inside, 2))  # back home: how warm is it?
        self._lowered = lowered

        last, self._last_tick = self._last_tick, ts
        if last is None or ts <= last:
            return
        seconds = min(ts - last, 3 * s["update_interval"])
        normal = used is None or used == s["smart_normal_temp"]
        day["total_s"] += seconds
        if normal:
            day["normal_s"] += seconds
        if lowered:
            day["lowered_s"] += seconds
        elif strategy.startswith("boost"):
            day["boost_s"] += seconds
        if running:
            day["run_s"] += seconds
        if power is not None:
            kwh = max(power, 0) / 1000 * seconds / 3600
            price, from_sensor = self._price_now(ts)
            day["kwh"] += kwh
            day["cost"] += kwh * price
            if from_sensor:
                day["priced_s"] += seconds
        # the water temperature Home Heating calculates, and what the heat pump actually has
        if ff.water_temp is not None and ff.demand == "heat":
            day["water_calc_sum"] += ff.water_temp * seconds
            day["water_calc_s"] += seconds
        water_hp = readings["in_water_target_temp"].value
        if water_hp is not None and running:
            day["water_hp_sum"] += water_hp * seconds
            day["water_hp_s"] += seconds
        grid, price = self._grid_import(readings, s), readings["in_return_price"].value
        if grid is not None and grid < 0:
            day["export_kwh"] += -grid / 1000 * seconds / 3600
            if price is not None:
                day["export_cost"] -= -grid / 1000 * seconds / 3600 * price  # negative price: export costs
        limit = _float(self._state(s["solar_limit_entity"])) if s["solar_enabled"] and s["solar_limit_entity"] else None
        if limit is not None and limit < 100:
            day["solar_limited_s"] += seconds
        if outside is not None:
            day["outside_sum"] += outside * seconds
            day["outside_s"] += seconds
        if inside is not None:
            day["inside_sum"] += inside * seconds
            day["inside_s"] += seconds
            if normal:
                day["inside_normal_sum"] += inside * seconds
                day["inside_normal_s"] += seconds

    def _valve_closed(self) -> bool | None:
        """The heat exchanger valve is closed (its set point near 'Valve set point closed'); None: unknown."""
        st = self.hass.states.get(self.s["valve_entity"]) if self.s["valve_entity"] else None
        setpoint = _float(st.attributes.get("temperature")) if st is not None else None
        if setpoint is None:
            return None
        return setpoint <= (self.s["valve_closed"] + self.s["valve_open"]) / 2

    def _boiler_loss(self, now: datetime, ts: float, readings: dict[str, Reading],
                     ff: ff_logic.FeedforwardResult) -> dict:
        """Measure the boiler heat loss while it only cools down; the loss and leak now; the day sums;
        and whether heat leaking into the CV keeps the heat pump from heating."""
        s = self.s
        boiler, cv = readings["in_boiler_temp"].value, readings["in_cv_temp"].value
        room = readings["in_inside_temp"].value
        valve_closed = self._valve_closed()
        element = self._state(s["element_switch"])
        element_off = not s["element_switch"] or element == "off"
        reason = None
        if boiler is None or cv is None or room is None:
            reason = "needs the boiler, CV water and inside temperature"
        elif not valve_closed:
            reason = "valve open or unknown"
        elif not element_off:
            reason = "element on or unknown"

        # 1. measure: one period of WINDOW_H hours while the boiler only cools down
        if reason:
            self._loss_window = None
        elif self._loss_window is None:
            self._loss_window = loss_logic.window_start(ts, boiler, room, cv)
        else:
            loss_logic.add_sample(self._loss_window, boiler, room, cv)
            if ts - self._loss_window["start"] >= loss_logic.WINDOW_H * 3600:
                period = loss_logic.finish(self._loss_window, ts, boiler, s["boiler_volume"])
                if period:
                    self.boiler_loss["periods"] = [*self.boiler_loss["periods"], period][-loss_logic.MAX_PERIODS:]
                    self.boiler_loss["fit"] = loss_logic.fit(self.boiler_loss["periods"])
                self._loss_window = loss_logic.window_start(ts, boiler, room, cv)

        # 2. the loss now, and per day
        fit = self.boiler_loss["fit"]
        current = loss_logic.now(fit, boiler, room, cv, bool(valve_closed))
        last, self._loss_last = self._loss_last, ts
        if last is not None and ts > last:
            hours = min(ts - last, 3 * s["update_interval"]) / 3600
            day = self._day(now)
            if current["room_w"] is not None:
                day["boiler_room_kwh"] += current["room_w"] / 1000 * hours
            if current["cv_w"] is not None:
                day["boiler_cv_kwh"] += current["cv_w"] / 1000 * hours

        # 3. leak warning: valve closed, boiler clearly warmer, CV water already above the heat pump's set point
        setpoint = readings["in_water_target_temp"].value
        setpoint = ff.water_temp if setpoint is None else setpoint
        leaking = (s["boiler_leak_check_minutes"] > 0 and valve_closed and ff.demand == "heat"
                   and None not in (boiler, cv, setpoint) and boiler - cv >= LEAK_MIN_DIFF and cv > setpoint + 0.5)
        self._leak_since = (self._leak_since or ts) if leaking else None
        warning = None
        if leaking and ts - self._leak_since >= s["boiler_leak_check_minutes"] * 60:
            watts = f", about {current['cv_w']} W" if current["cv_w"] is not None else ""
            warning = (f"Heat leaks from the boiler into the CV{watts}: boiler {boiler:.1f} °C, CV water {cv:.1f} °C "
                       f"is above the heat pump set point {setpoint:.1f} °C with the valve closed. The heat pump "
                       "stops because the water is already warm enough.")
        today = self.day_log.get(now.date().isoformat(), {})
        return {**fit, "room_w": current["room_w"], "cv_w": current["cv_w"], "measuring": reason is None,
                "not_measuring": reason, "warning": warning, "volume": s["boiler_volume"],
                "today_room_kwh": round(today.get("boiler_room_kwh", 0.0), 2),
                "today_cv_kwh": round(today.get("boiler_cv_kwh", 0.0), 2)}

    def _cycling_view(self, now: datetime) -> dict:
        today = self.day_log.get(now.date().isoformat(), {})
        values = learning_logic.day_values(today) if "date" in today else {}
        return {"starts": values.get("starts", 0), "short_cycles": values.get("short_cycles", 0),
                "avg_run_min": values.get("avg_run_min"), "run_h": values.get("run_h", 0),
                "running": bool(self._running)}

    def _grid_import(self, readings: dict[str, Reading], s: dict) -> float | None:
        """Grid power, positive = import."""
        grid = readings["in_grid_power"].value
        return grid if grid is None or s["grid_export_negative"] else -grid

    def _solar(self, readings: dict[str, Reading], ts: float, s: dict) -> solar_logic.SolarResult:
        """The solar limit decision. The limit only changes once per cycle."""
        st = self.hass.states.get(s["solar_limit_entity"]) if s["solar_limit_entity"] else None
        last = self.solar_cycle
        due = last is None or ts - last >= s["solar_cycle_minutes"] * 60
        r = solar_logic.decide(solar_logic.SolarInput(
            price=readings["in_return_price"].value, grid_import=self._grid_import(readings, s),
            solar_power=readings["in_solar_power"].value, current_limit=_float(st.state) if st else None,
            boiler_temp=readings["in_boiler_temp"].value, boiler_controlled=s["boiler_enabled"],
            soc=readings["in_battery_soc"].value, due=due,
        ), s)
        if r.stage == "limit":
            if due and r.limit is not None:
                self.solar_cycle = ts  # a new cycle starts
        elif r.limit is not None:
            self.solar_cycle = None  # full power: the next limit starts at once
        return r

    def _solar_view(self, r: solar_logic.SolarResult, readings: dict[str, Reading], s: dict) -> dict:
        st = self.hass.states.get(s["solar_limit_entity"]) if s["solar_limit_entity"] else None
        cycle = self.solar_cycle
        return {**asdict(r), "enabled": s["solar_enabled"], "price": readings["in_return_price"].value,
                "grid_import": self._grid_import(readings, s), "current_limit": _float(st.state) if st else None,
                "next_cycle": _iso(cycle + s["solar_cycle_minutes"] * 60) if cycle else None}

    def _price_now(self, ts: float) -> tuple[float, bool]:
        """(€ per kWh now, from the price sensor). The price sensor (read every 15 minutes), else the fixed
        price (History tab)."""
        if self._prices is None or ts - self._prices[0] > 900:
            self._prices = (ts, self._price_slots() if self.s["price_entity"] else [])
        for start, end, price in self._prices[1]:
            if start <= ts < end:
                return price, True
        return self.s["energy_price"], False

    def mixed_days(self) -> set[str]:
        """Days on which the target differed from normal for more than 10 % of the recorded time."""
        return {d for d, v in self.day_log.items() if v["total_s"] >= 3600 and v["normal_s"] < 0.9 * v["total_s"]}

    def _price_slots(self) -> list[tuple[float, float, float]]:
        """The price list of the price sensor (Boiler tab)."""
        s = self.s
        items = []
        st = self.hass.states.get(s["price_entity"]) if s["price_entity"] else None
        for attribute in s["price_attribute"].split(","):
            value = st.attributes.get(attribute.strip()) if st else None
            if isinstance(value, list):
                items += value
        return price_logic.parse(items, s["price_time_key"], s["price_value_key"], s["price_factor"])

    def _plan_smart(self, now: datetime) -> None:
        """The cheapest hours of today for the boost, once a day (and again when there were no prices yet)."""
        today = now.date().isoformat()
        if (self.smart_plan or {}).get("date") == today and self.smart_plan.get("slots"):
            return
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        slots = self._price_slots()
        chosen = price_logic.cheapest(slots, start.timestamp(), end.timestamp(), self.s["boost_price_hours"])
        self.smart_plan = {"date": today, "slots": [[a, b, p] for a, b, p in chosen], "prices": len(slots)}

    def _plan_view(self) -> dict | None:
        if not self.price_plan:
            return None
        return {
            "date": self.price_plan["date"],
            "reason": self.price_plan["reason"],
            "slots": [[_iso(a), _iso(b), round(p, 4)] for a, b, p in self.price_plan["slots"]],
        }

    # ----------------------------------------------------------------------------- actions

    def _state(self, entity_id: str) -> str | None:
        st = self.hass.states.get(entity_id) if entity_id else None
        return None if st is None else st.state

    def _switch(self, entity_id: str, on: bool, label: str) -> list[Action]:
        state = self._state(entity_id)
        if not entity_id or state is None or state in ("unavailable", "unknown"):
            return []
        want = ON if on else OFF
        if state == want:
            return []
        return [Action(entity_id, _domain(entity_id), f"turn_{want}", {}, f"{label} {want}", ("state", want), not on)]

    def _set_number(self, entity_id: str, value: float, label: str, min_change: float) -> list[Action]:
        st = self.hass.states.get(entity_id) if entity_id else None
        if st is None or st.state in ("unavailable", "unknown"):
            return []
        domain = _domain(entity_id)
        if domain in ("climate", "water_heater"):
            current = _float(st.attributes.get("temperature"))
            low, high = _float(st.attributes.get("min_temp")), _float(st.attributes.get("max_temp"))
            step = _float(st.attributes.get("target_temp_step"))
            service, key = "set_temperature", "temperature"
        else:
            current = _float(st.state)
            low, high = _float(st.attributes.get("min")), _float(st.attributes.get("max"))
            step = _float(st.attributes.get("step"))
            service, key = "set_value", "value"
        value = round(value, 2)
        if low is not None:
            value = max(value, low)
        if high is not None:
            value = min(value, high)
        if self.rounds.get(entity_id) and step:
            min_change = max(min_change, step / 2)  # the device rounds: it cannot show a smaller change
        if current is not None and abs(current - value) < min_change:
            return []
        return [Action(entity_id, domain, service, {key: value}, f"{label} {value:g}", ("value", value))]

    def _select(self, entity_id: str, option: str, label: str) -> list[Action]:
        st = self.hass.states.get(entity_id) if entity_id else None
        if st is None or st.state in ("unavailable", "unknown") or not option:
            return []
        if _domain(entity_id) == "climate":
            if st.state == option:
                return []
            return [Action(entity_id, "climate", "set_hvac_mode", {"hvac_mode": option}, f"{label} {option}", ("state", option))]
        if st.state == option:
            return []
        return [Action(entity_id, _domain(entity_id), "select_option", {"option": option}, f"{label} {option}", ("state", option))]

    def _heat_pump_actions(self, ff: ff_logic.FeedforwardResult) -> list[Action]:
        s = self.s
        actions = []
        running = ff.demand != "off"
        if s["out_heating_switch"]:
            actions += self._switch(s["out_heating_switch"], running, "Heat pump")
        if s["out_mode_entity"]:
            mode = {"heat": s["mode_heat"], "cool": s["mode_cool"], "off": s["mode_off"]}[ff.demand]
            actions += self._select(s["out_mode_entity"], mode, "Heat pump mode")
        if s["out_water_temp_entity"] and running and ff.water_temp is not None:
            actions += self._set_number(s["out_water_temp_entity"], ff.water_temp, "Water temperature", s["out_min_change"])
        return actions

    def _vent_actions(self, boost: bool) -> list[Action]:
        s = self.s
        entity_id = s["vent_entity"]
        st = self.hass.states.get(entity_id)
        if st is None:
            return []
        domain = _domain(entity_id)
        value = s["vent_boost_value"] if boost else s["vent_normal_value"]
        if domain == "fan":
            if boost:
                self.vent_previous = st.attributes.get("percentage")
            elif not value:
                value = self.vent_previous
            percentage = _float(value)
            if percentage is None:
                return []
            return [Action(entity_id, "fan", "set_percentage", {"percentage": int(percentage)},
                           f"Ventilation {int(percentage)} %", ("attr_percentage", int(percentage)))]
        if domain in ("select", "input_select"):
            return self._select(entity_id, str(value or ""), "Ventilation")
        return self._switch(entity_id, boost, "Ventilation")

    def _boiler_actions(self, b: boiler_logic.BoilerResult) -> list[Action]:
        s = self.s
        actions = self._switch(s["element_switch"], b.element, "Boiler element")
        actions += self._switch(s["instant_switch"], b.instant, "Doorstroomboiler")
        if s["valve_entity"] and b.valve_setpoint is not None:
            actions += self._set_number(s["valve_entity"], b.valve_setpoint, "Valve", 0.1)
        return actions

    async def _async_execute(self, actions: list[Action], ts: float) -> None:
        """Switch off first, the rest one second later. Only log when not writing to devices."""
        dry_run = not self.s["outputs_enabled"]
        if not dry_run:
            self.dry_run_last.clear()
            actions = [a for a in actions if not self._sent_recently(a, ts)]
        else:
            wanted = {a.entity_id for a in actions}
            for entity_id in [e for e in self.dry_run_last if e not in wanted]:
                del self.dry_run_last[entity_id]  # no longer needed: log again when it comes back
            actions = [a for a in actions if self.dry_run_last.get(a.entity_id) != a.description]
            self.dry_run_last.update({a.entity_id: a.description for a in actions})
        if not actions:
            return
        first = [a for a in actions if a.first]
        rest = [a for a in actions if not a.first]
        for group in (first, rest):
            if group is rest and first and rest and not dry_run:
                await self._pause()
            for a in group:
                self.actions_log.appendleft({"time": _iso(ts), "action": a.description, "dry_run": dry_run})
                if dry_run:
                    continue
                try:
                    await self.hass.services.async_call(
                        a.domain, a.service, {"entity_id": a.entity_id, **a.data}, blocking=True
                    )
                    self.command_failures.pop(a.entity_id, None)
                    previous = self.commands.get(a.entity_id)
                    since = previous["at"] if previous and previous["want"] == a.want else ts  # repeated: keep the first time
                    self.commands[a.entity_id] = {"want": a.want, "at": since, "sent": ts, "description": a.description}
                except Exception as err:  # noqa: BLE001 - reported by the watchdog
                    _LOGGER.warning("%s failed: %s", a.description, err)
                    self.command_failures[a.entity_id] = f"{a.description} failed: {err}"

    async def _pause(self) -> None:
        """One second between switching off and switching on."""
        await asyncio.sleep(1)

    def _detect_changes_outside(self, ts: float) -> None:
        """A device that took Home Heating's command and now shows something else: another controller
        (Node-RED, an automation, the device itself) changed it. Two writers make the value jump."""
        for entity_id, command in list(self.followed.items()):
            if entity_id in self.commands or self._follows(entity_id, command["want"]):
                continue
            if entity_id == self.s["vent_entity"]:  # only controlled during a boost, otherwise free
                del self.followed[entity_id]
                continue
            del self.followed[entity_id]  # the next write sets a new expectation
            if not self.s["outputs_enabled"]:
                continue
            self.changed_outside[entity_id] = {
                "at": ts, "message": f"{entity_id} was changed outside Home Heating: {self._shows(entity_id)}, "
                f"Home Heating wrote '{command['description']}'. Is another controller (Node-RED, an "
                "automation, the device itself) still writing to it?"}

    def _sent_recently(self, a: Action, ts: float) -> bool:
        """The same command was sent less than 'must follow within' ago and the device has not taken it yet:
        wait for it instead of sending it again every minute."""
        pending = self.commands.get(a.entity_id)
        return bool(pending and pending["want"] == a.want
                    and ts - pending.get("sent", pending["at"]) < self.s["output_verify_minutes"] * 60)

    def _shows(self, entity_id: str) -> str:
        """What the device shows now, for the watchdog message."""
        st = self.hass.states.get(entity_id)
        if st is None:
            return "it does not exist"
        if _domain(entity_id) in ("climate", "water_heater"):
            temp = st.attributes.get("temperature")
            if temp is None:
                return f"it is {st.state} and has no set temperature"
            return f"it is {st.state} and shows {temp}"
        return f"it shows {st.state}"

    def _follows(self, entity_id: str, want: tuple[str, Any]) -> bool:
        st = self.hass.states.get(entity_id)
        if st is None:
            return False
        kind, value = want
        if kind == "state":
            return st.state == value
        if kind == "attr_percentage":
            return _float(st.attributes.get("percentage")) == value
        thermostat = _domain(entity_id) in ("climate", "water_heater")
        current = _float(st.attributes.get("temperature")) if thermostat else _float(st.state)
        if current is None:
            return False
        if abs(current - value) <= 0.001:
            self.rounds[entity_id] = False  # took the exact value: write with full precision
            return True
        if abs(current - value) < 0.15:
            return True
        # Some devices round to their step (e.g. 0.5 or 1 °C): followed when it shows the nearest step
        step = _float(st.attributes.get("target_temp_step" if thermostat else "step"))
        if step and abs(current - value) <= step / 2 + 0.001:
            self.rounds[entity_id] = True
            return True
        return False

    # ----------------------------------------------------------------------------- watchdog

    def _parts(self) -> set[str]:
        s = self.s
        parts = {"history"}
        if s["hp_enabled"]:
            parts.add("hp")
        if s["vent_enabled"]:
            parts.add("vent")
        if s["solar_enabled"]:
            parts.add("solar")
        if s["boiler_enabled"]:
            parts.add("boiler")
            if s["price_enabled"]:
                parts.add("price")
        return parts

    def _checks(self, readings: dict[str, Reading], ts: float) -> dict[str, tuple[str, str]]:
        s = self.s
        parts = self._parts()
        checks: dict[str, tuple[str, str]] = {}

        if self.run_error:
            checks["run"] = ("error", f"calculation failed: {self.run_error}")
            return checks
        checks["run"] = ("ok", "")

        # Inputs: unavailable, backup in use, stale, deviating
        for key, reading in readings.items():
            label, _unit, _numeric, needed_by = INPUTS[key]
            needed = parts.intersection(needed_by)
            if not needed:
                continue
            only_history = needed == {"history"}
            if reading.status == "not configured":
                if key not in ("in_holiday", "in_solar_remaining_today"):
                    checks[f"input_{key}"] = ("warning", f"{label}: not configured")
            elif reading.status == "unavailable":
                checks[f"input_{key}"] = ("warning" if only_history else "error",
                                          f"{label} unavailable: {'; '.join(reading.problems)}")
            elif reading.problems:
                used = f" (using backup {reading.source})" if reading.status == "backup" else ""
                checks[f"input_{key}"] = ("warning", f"{label}: {'; '.join(reading.problems)}{used}")
            else:
                checks[f"input_{key}"] = ("ok", "")
        if "hp" in parts and readings["in_inside_temp"].status == "not configured" and s["simple_enabled"]:
            checks["input_in_inside_temp"] = ("warning", "Inside temperature not configured: the simple day "
                                              "schedule cannot stop for the day")

        # Devices that should be controlled
        devices = []
        if "hp" in parts:
            devices += [s["out_water_temp_entity"], s["out_heating_switch"], s["out_mode_entity"]]
        if "vent" in parts:
            devices += [s["vent_entity"]]
        if "boiler" in parts:
            devices += [s["element_switch"], s["valve_entity"]] + ([s["instant_switch"]] if s["use_instant"] else [])
        checks["outputs"] = ("ok", "") if s["outputs_enabled"] else (
            "warning", "'Write to devices' is off: nothing is written, everything is only calculated")
        checks["hp_output"] = ("ok", "")
        if "hp" not in parts:
            checks["hp_output"] = ("warning", "'Control the heat pump' is off: the water temperature is only "
                                   "calculated, not written")
        elif not s["out_water_temp_entity"]:
            checks["hp_output"] = ("warning", "Control the heat pump is on, but 'Write water temperature to' is "
                                   "empty: the water temperature is only calculated")
        today = self.day_log.get(dt_util.now().date().isoformat(), {})
        if s["short_cycle_alert"] and today.get("short_cycles", 0) >= s["short_cycle_alert"]:
            checks["cycling"] = ("warning", f"Heat pump short cycling: {today['short_cycles']} runs shorter than "
                                 f"{s['short_cycle_minutes']:g} min today ({today.get('starts', 0)} starts)")
        else:
            checks["cycling"] = ("ok", "")
        if "solar" in parts:
            devices += [s["solar_limit_entity"]]
            if not s["solar_limit_entity"] or not s["solar_rated_power"]:
                checks["solar_setup"] = ("warning", "Solar limit on, but no inverter limit entity or rated power set")
            else:
                checks["solar_setup"] = ("ok", "")
        for entity_id in filter(None, devices):
            st = self.hass.states.get(entity_id)
            if st is None:
                checks[f"device_{entity_id}"] = ("error", f"{entity_id} does not exist")
            elif st.state in ("unavailable", "unknown"):
                checks[f"device_{entity_id}"] = ("error", f"{entity_id} is {st.state}")
            elif _domain(entity_id) == "climate" and entity_id == s["valve_entity"] and st.state == "heat/cool":
                checks[f"device_{entity_id}"] = ("warning", f"{entity_id} is heat/cool: the valve thermostat lost its own control")
            else:
                checks[f"device_{entity_id}"] = ("ok", "")

        # Commands that were not followed
        verify = s["output_verify_minutes"] * 60
        for entity_id, command in list(self.commands.items()):
            if self._follows(entity_id, command["want"]):
                self.followed[entity_id] = self.commands.pop(entity_id)
            elif ts - command["at"] > verify:
                checks[f"command_{entity_id}"] = ("error", f"{command['description']}: the device did not follow "
                                                  f"within {s['output_verify_minutes']} min, "
                                                  f"{self._shows(entity_id)}")
        for entity_id, message in self.command_failures.items():
            checks[f"command_{entity_id}"] = ("error", message)
        for entity_id in self.commands:
            checks.setdefault(f"command_{entity_id}", ("ok", ""))
        leak = (self.data or {}).get("boiler_loss", {}).get("warning")
        checks["boiler_leak"] = ("warning", leak) if leak else ("ok", "")
        for entity_id, change in list(self.changed_outside.items()):
            if ts - change["at"] < CHANGED_OUTSIDE_WARN_S:
                checks[f"outside_{entity_id}"] = ("warning", change["message"])
            else:
                del self.changed_outside[entity_id]  # no longer reported: solved

        # The element heats, but the boiler does not get warmer
        if "boiler" in parts and s["boiler_heating_check_minutes"]:
            temp = readings["in_boiler_temp"].value
            minutes = s["boiler_heating_check_minutes"]
            if self._state(s["element_switch"]) == ON and temp is not None:
                if self.element_check is None:
                    self.element_check = (ts, temp)
                elif ts - self.element_check[0] >= minutes * 60:
                    rise = temp - self.element_check[1]
                    self.boiler_heating_problem = (
                        f"Boiler element on for {minutes:g} min, temperature rose only {rise:.1f} °C"
                        if rise < s["boiler_min_rise"] else None
                    )
                    self.element_check = (ts, temp)  # next period
            else:
                self.element_check = self.boiler_heating_problem = None
            checks["boiler_heating"] = ("warning", self.boiler_heating_problem) if self.boiler_heating_problem else ("ok", "")

        # Forecast, history and prices
        if "hp" in parts and (s["outside_source"] == "Forecast" or s["cooling_enabled"]):
            if not ff_logic.forecast_recent(
                ff_logic.FeedforwardInput(now=dt_util.now(), outside=None, outside_avg_24h=None, inside=None,
                                          forecast=self.forecast, forecast_fetched=self.forecast_fetched),
                s["forecast_max_age_hours"],
            ):
                checks["forecast"] = ("warning", f"No recent weather forecast ({self.forecast_error or 'not fetched'}): "
                                      "using the current outside temperature")
            else:
                checks["forecast"] = ("ok", "")
        if self.history_error:
            level = "warning" if s["curve_source"] == "History" and "hp" in parts else "ok"
            checks["history"] = (level, f"History: {self.history_error}" if level != "ok" else "")
        else:
            checks["history"] = ("ok", "")
        if "price" in parts:
            plan = self.price_plan or {}
            if plan and not plan.get("prices"):
                checks["prices"] = ("warning", f"No prices found in {s['price_entity']}.{s['price_attribute']}")
            else:
                checks["prices"] = ("ok", "")
        # Smart heating: calendar, prices for the boost, presence question
        if s["smart_enabled"]:
            if s["away_calendar"] and self.hass.states.get(s["away_calendar"]) is None:
                checks["calendar"] = ("warning", f"{s['away_calendar']} does not exist")
            elif self.events_error:
                checks["calendar"] = ("warning", f"Calendar could not be read: {self.events_error}")
            else:
                checks["calendar"] = ("ok", "")
            if s["boost_price_enabled"] and self.smart_plan is not None and not self.smart_plan.get("prices"):
                checks["smart_prices"] = ("warning", f"No prices for the boost in {s['price_entity']}.{s['price_attribute']}")
            else:
                checks["smart_prices"] = ("ok", "")
        if s["presence_enabled"]:
            if not presence_logic.people(s["presence_people"]):
                checks["presence"] = ("warning", "Presence question on, but no people set")
            elif self.presence.get("error"):
                checks["presence"] = ("warning", self.presence["error"])
            elif unknown := [n for n in presence_logic.phones(s["presence_phones"])
                             if n.lower() not in {p.lower() for p in presence_logic.people(s["presence_people"])}]:
                checks["presence"] = ("warning", f"Phones: {', '.join(unknown)} not in People, gets no question")
            elif unknown := [n for n in presence_logic.name_map(s["presence_switches"])
                             if n.lower() not in {p.lower() for p in presence_logic.people(s["presence_people"])}]:
                checks["presence"] = ("warning", f"Home tomorrow switches: {', '.join(unknown)} not in People")
            elif missing := [e for e in self._switches().values() if self.hass.states.get(e) is None]:
                checks["presence"] = ("warning", f"Home tomorrow switch {', '.join(missing)} does not exist")
            else:
                checks["presence"] = ("ok", "")
        return checks

    async def _async_watchdog(self, readings: dict[str, Reading], ts: float) -> None:
        checks = self._checks(readings, ts) if readings or self.run_error else {"run": ("ok", "")}
        alerts = self.watchdog.update(checks, ts, self.s["alert_repeat_hours"])
        self.data["watchdog"] = {"state": self.watchdog.state, "checks": self.watchdog.as_dict()}
        for alert in alerts:
            payload = {
                "check": alert.check,
                "state": alert.state,
                "message": alert.message,
                "since": _iso(alert.since),
                "repeat": alert.repeat,
                "title": f"Home Heating {alert.state}: {alert.message}" if alert.state != "ok"
                else f"Home Heating ok again: {alert.check}",
            }
            self.hass.bus.async_fire(EVENT_ALERT, payload)
            await self._async_mqtt("alert", payload, retain=False)
            if alert.state != "ok":
                _LOGGER.warning("%s", payload["title"])

    # ----------------------------------------------------------------------------- MQTT

    async def _async_mqtt(self, topic: str, payload: dict, retain: bool) -> None:
        if not self.s["mqtt_enabled"] or "mqtt" not in self.hass.config.components:
            return
        from homeassistant.components import mqtt  # noqa: PLC0415

        try:
            await mqtt.async_publish(
                self.hass, f"{self.s['mqtt_base_topic'].rstrip('/')}/{topic}",
                json.dumps(payload, default=str), 0, retain,
            )
        except Exception as err:  # noqa: BLE001 - MQTT down must not stop the control
            _LOGGER.debug("MQTT publish failed: %s", err)

    async def _async_publish_status(self) -> None:
        d = self.data
        ff, boiler = d["feedforward"], d["boiler"]
        await self._async_mqtt("status", {
            "updated": d["updated"],
            "outputs_enabled": d["outputs_enabled"],
            "watchdog": d["watchdog"]["state"],
            "heat_pump": {"mode": ff["mode"], "demand": ff["demand"], "water_temp": ff["water_temp"],
                          "outside_temp_used": ff["outside_temp_used"]},
            "ventilation_boost": d["ventilation"]["active"],
            "boiler": {"element": boiler["element"], "element_reason": boiler["element_reason"],
                       "instant": boiler["instant"], "valve_setpoint": boiler["valve_setpoint"],
                       "legionella": boiler["legionella"]},
        }, retain=True)
        await self._async_mqtt("watchdog", d["watchdog"], retain=True)
        await self._async_mqtt("heartbeat", {"time": d["updated"]}, retain=False)

    # ----------------------------------------------------------------------------- smart heating

    def _smart_view(self, smart, used: float | None, now: datetime) -> dict:
        upcoming = [
            {"start": a.isoformat(), "end": b.isoformat(), "title": t}
            for a, b, t in sorted(self.events)
            if b > now and any(w.lower() in (t or "").lower() for w in (self.s["away_word"], self.s["work_word"]) if w)
        ][:10]
        return {
            "enabled": self.s["smart_enabled"],
            "result": asdict(smart) if smart else None,
            "plan": [[_iso(a), _iso(b), round(p, 4)] for a, b, p in (self.smart_plan or {}).get("slots", [])],
            "used_target": used,
            "change": self.target_state,
            "away_events": upcoming,
            "calendar_error": self.events_error,
        }

    async def async_refresh_calendar(self) -> None:
        """Calendar events of the last month until two months ahead."""
        entity_id = self.s["away_calendar"]
        if not entity_id:
            self.events, self.events_error = [], None
            return
        now = dt_util.now()
        try:
            response = await self.hass.services.async_call(
                "calendar", "get_events",
                {"entity_id": entity_id, "start_date_time": (now - timedelta(days=31)).isoformat(),
                 "end_date_time": (now + timedelta(days=62)).isoformat()},
                blocking=True, return_response=True,
            )
            events = []
            for e in (response or {}).get(entity_id, {}).get("events", []):
                start, end = self._event_time(e.get("start")), self._event_time(e.get("end"))
                if start and end:
                    events.append((start, end, e.get("summary") or ""))
            self.events, self.events_error = events, None
        except Exception as err:  # noqa: BLE001 - reported by the watchdog
            self.events_error = str(err) or type(err).__name__

    @staticmethod
    def _event_time(value) -> datetime | None:
        """Event start / end: a date (all-day event, local midnight) or a date and time."""
        if not value:
            return None
        if len(str(value)) == 10:
            d = dt_util.parse_date(str(value))
            return dt_util.start_of_local_day(d) if d else None
        t = dt_util.parse_datetime(str(value))
        return dt_util.as_local(t) if t else None

    async def async_ask_presence(self) -> None:
        """Ask every person whether they will be at home tomorrow."""
        s = self.s
        names = presence_logic.people(s["presence_people"])
        if not s["presence_enabled"] or not names:
            return
        tomorrow = (dt_util.now() + timedelta(days=1)).date().isoformat()
        away_until = self.presence.get("away_until") or {}
        # people away by an earlier answer are not asked: they count as away
        answers = {n: d for n in names if (d := presence_logic.still_away(away_until.get(n), tomorrow))}
        self.presence = {**self.presence, "date": tomorrow, "answers": answers, "asked": dt_util.now().isoformat(),
                         "error": None, "not_asked": sorted(answers)}
        for name in names:
            if name in answers:
                continue
            question = s["presence_question"].replace("{person}", name)
            if s["presence_mqtt"]:
                await self._async_mqtt("presence/question", {"person": name, "question": question, "date": tomorrow},
                                       retain=False)
            if s["presence_notify_service"]:
                await self._async_notify(s["presence_notify_service"], {"message": question, "title": "Home Heating"})
            await self._async_phone(name, question, presence_logic.question_buttons(tomorrow, name))
        await self._async_sync_switches()
        await self.async_tick()

    async def _async_notify(self, service_id: str, data: dict) -> None:
        domain, _, service = service_id.partition(".")
        try:
            if not self.hass.services.has_service(domain, service):
                raise ValueError("this notify action does not exist")
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:  # noqa: BLE001 - reported by the watchdog
            self.presence["error"] = f"{service_id} failed: {err}"

    async def _async_phone(self, name: str, message: str, buttons: list[dict]) -> None:
        """A notification in the person's Home Assistant app. The same tag: a new one replaces the previous."""
        phones = {n.lower(): v for n, v in presence_logic.phones(self.s["presence_phones"]).items()}
        service = phones.get(name.lower())
        if not service:
            return
        domain, _, short = service.partition(".")
        if not self.hass.services.has_service(domain, short) and self.hass.services.has_service(
                "notify", f"mobile_app_{short}"):
            service = f"notify.mobile_app_{short}"  # "pixel_10" is the app's notify.mobile_app_pixel_10
        data = {"tag": presence_logic.notification_tag(name)}
        if buttons:
            data["actions"] = buttons
        await self._async_notify(service, {"title": "Home Heating", "message": message, "data": data})

    async def _async_button(self, event) -> None:
        """A tapped button in the Home Assistant app."""
        parsed = presence_logic.parse_action(event.data.get("action"))
        if parsed is None:
            return
        date, name, answer = parsed
        if answer == presence_logic.HOME:
            await self.async_home_today(name)
            return
        if date != self.presence.get("date"):
            await self._async_phone(name, f"This question was for {date}; the answer is not used.", [])
            return
        await self.async_presence_answer(name, answer)

    async def async_presence_answer(self, person: str, answer) -> str:
        """An answer: yes / no / no and a number of days. Returns what was understood."""
        s = self.s
        names = presence_logic.people(s["presence_people"])
        name = next((n for n in names if n.lower() == str(person).strip().lower()), None)
        days = presence_logic.parse(answer)
        if name is None:
            result = f"unknown person {person!r} (people: {', '.join(names) or 'none set'})"
        elif days is None:
            result = f"answer {answer!r} not understood: use yes, no, or no and a number of days"
        else:
            if not self.presence.get("date"):
                self.presence["date"] = (dt_util.now() + timedelta(days=1)).date().isoformat()
            self.presence["answers"] = {**self.presence.get("answers", {}), name: days}
            away_until = dict(self.presence.get("away_until") or {})
            if days >= 1:
                away_until[name] = presence_logic.last_away_day(self.presence["date"], days)
            else:
                away_until.pop(name, None)
            self.presence["away_until"] = away_until
            result = f"{name}: {presence_logic.describe(days)} on {self.presence['date']}"
            await self._async_sync_switches()
            await self._async_shorten_if_needed()
            await self._async_create_away_event()
            await self._async_phone(name, presence_logic.confirm_text(days),
                                    presence_logic.confirm_buttons(self.presence["date"], name, days))
        await self._async_mqtt("presence/status", {"result": result, **self.presence}, retain=True)
        await self.async_tick()
        return result

    async def _async_create_away_event(self) -> None:
        """Everybody is away (or at work): add the away or work period to the calendar. Away days that are
        already in the calendar from earlier answers ('away_end') are not added again."""
        s = self.s
        names = presence_logic.people(s["presence_people"])
        result = presence_logic.summary(self.presence.get("answers", {}), names)
        date = self.presence.get("date")
        if not result or not date or not s["away_calendar"]:
            return
        kind, days = result
        start = dt_util.parse_date(date)
        description = ", ".join(f"{n}: {presence_logic.describe(d)}" for n, d in self.presence["answers"].items())
        if kind == "away":
            end = start + timedelta(days=days)
            covered = dt_util.parse_date(self.presence.get("away_end") or date)
            start = max(start, covered)
            if start >= end:
                return
            event = {"summary": f"{s['away_word']} (from the answers)", "start_date": start.isoformat(),
                     "end_date": end.isoformat()}
        else:
            if date in self.presence.get("work_created", []):
                return
            day = dt_util.start_of_local_day(start)
            (lh, lm), (bh, bm) = ((int(p) for p in s[k].split(":")) for k in ("work_leave_time", "work_back_time"))
            event = {"summary": f"{s['work_word']} (from the answers)",
                     "start_date_time": day.replace(hour=lh, minute=lm).isoformat(),
                     "end_date_time": day.replace(hour=bh, minute=bm).isoformat()}
        try:
            await self.hass.services.async_call(
                "calendar", "create_event",
                {"entity_id": s["away_calendar"], "description": description, **event},
                blocking=True,
            )
            if kind == "away":
                self.presence["away_end"] = event["end_date"]
            else:
                self.presence["work_created"] = [*self.presence.get("work_created", [])[-30:], date]
            await self.async_refresh_calendar()
        except Exception as err:  # noqa: BLE001 - reported by the watchdog
            self.presence["error"] = f"could not add the away period to {s['away_calendar']}: {err}"

    async def _async_shorten_if_needed(self) -> None:
        """Someone is home after all (or away shorter): shorten the away period from the answers."""
        date = self.presence.get("date")
        names = presence_logic.people(self.s["presence_people"])
        result = presence_logic.summary(self.presence.get("answers", {}), names)
        wanted = dt_util.parse_date(date) + timedelta(days=result[1] if result and result[0] == "away" else 0)
        away_end = self.presence.get("away_end")
        too_long = away_end is not None and dt_util.parse_date(away_end) > wanted
        work_not_needed = result is None and date in self.presence.get("work_created", [])
        if too_long or work_not_needed:
            await self._async_cut_answer_events(wanted)

    async def async_home_today(self, person: str) -> str:
        """'Home today': back early. The person is home from today; the away period from the answers ends today."""
        names = presence_logic.people(self.s["presence_people"])
        name = next((n for n in names if n.lower() == str(person).strip().lower()), None)
        if name is None:
            return f"unknown person {person!r}"
        today = dt_util.now().date()
        self.presence["away_until"] = {k: v for k, v in (self.presence.get("away_until") or {}).items() if k != name}
        if name in self.presence.get("answers", {}):
            self.presence["answers"] = {**self.presence["answers"], name: 0}
        await self._async_cut_answer_events(today)
        await self._async_sync_switches()
        await self._async_phone(name, "Welcome home ✓ The heating is back to normal.", [])
        await self.async_tick()
        return f"{name}: home from today"

    async def _async_cut_answer_events(self, cut) -> None:
        """Remove the part from `cut` (a date) of the events this integration added from the answers. Events
        you made yourself are never changed. Needs a calendar that can change events (Local Calendar)."""
        from homeassistant.components.calendar import DATA_COMPONENT, CalendarEntityFeature  # noqa: PLC0415

        s = self.s
        tail = "(from the answers)"
        entity = self.hass.data[DATA_COMPONENT].get_entity(s["away_calendar"]) if DATA_COMPONENT in self.hass.data else None
        try:
            if entity is None:
                raise ValueError("calendar not found")
            needed = CalendarEntityFeature.DELETE_EVENT | CalendarEntityFeature.UPDATE_EVENT
            if (entity.supported_features or 0) & needed != needed:
                raise ValueError("this calendar cannot change events; shorten the away period yourself")
            begin = dt_util.start_of_local_day(cut) - timedelta(days=60)
            events = await entity.async_get_events(self.hass, begin, begin + timedelta(days=400))
            for e in events:
                if not (e.summary or "").endswith(tail) or not e.uid:
                    continue
                start = e.start if not isinstance(e.start, datetime) else dt_util.as_local(e.start).date()
                end = e.end if not isinstance(e.end, datetime) else dt_util.as_local(e.end).date() + timedelta(days=1)
                if start >= cut:
                    await entity.async_delete_event(e.uid)
                elif end > cut and not isinstance(e.start, datetime):
                    await entity.async_update_event(e.uid, {"summary": e.summary, "dtstart": e.start, "dtend": cut,
                                                            "description": e.description or ""})
        except Exception as err:  # noqa: BLE001 - reported by the watchdog
            self.presence["error"] = f"could not shorten the away period in {s['away_calendar']}: {err}"
        away_end = self.presence.get("away_end")
        if away_end and dt_util.parse_date(away_end) > cut:
            self.presence["away_end"] = cut.isoformat()
        self.presence["work_created"] = [d for d in self.presence.get("work_created", []) if d < cut.isoformat()]
        await self.async_refresh_calendar()

    def _switches(self) -> dict[str, str]:
        """Per person (as in People) the 'home tomorrow' input_boolean."""
        names = {n.lower(): n for n in presence_logic.people(self.s["presence_people"])}
        return {names[n.lower()]: e for n, e in presence_logic.name_map(self.s["presence_switches"]).items()
                if n.lower() in names}

    def _subscribe_switches(self) -> None:
        """A person switching their 'home tomorrow' switch changes their answer."""
        if self._switch_unsub:
            self._switch_unsub()
            self._switch_unsub = None
        switches = self._switches() if self.s["presence_enabled"] else {}
        if not switches:
            return
        person_of = {e: n for n, e in switches.items()}

        async def changed(event) -> None:
            old, new = event.data.get("old_state"), event.data.get("new_state")
            if new is None or new.state not in ("on", "off") or old is None or old.state == new.state:
                return
            if new.context.id in self._own_contexts:
                return  # set by Home Heating to show the answer
            name = person_of[event.data["entity_id"]]
            on = new.state == "on"
            if presence_logic.home_switch(self.presence.get("answers", {}).get(name)) == on:
                return  # the answer already says so
            await self.async_presence_answer(name, presence_logic.switch_answer(on))

        self._switch_unsub = async_track_state_change_event(self.hass, list(switches.values()), changed)

    async def _async_sync_switches(self) -> None:
        """Show every person's answer on their 'home tomorrow' switch."""
        answers = self.presence.get("answers", {})
        for name, entity_id in self._switches().items():
            state = self.hass.states.get(entity_id)
            want = "on" if presence_logic.home_switch(answers.get(name)) else "off"
            if state is None or state.state == want:
                continue
            context = Context()
            self._own_contexts.append(context.id)
            try:
                await self.hass.services.async_call(entity_id.split(".")[0], f"turn_{want}", {"entity_id": entity_id},
                                                    blocking=True, context=context)
            except Exception as err:  # noqa: BLE001 - reported by the watchdog
                self.presence["error"] = f"could not set {entity_id}: {err}"

    async def _async_subscribe_answers(self) -> None:
        """Answers on MQTT: <base>/presence/answer {"person", "answer"} or <base>/presence/answer/<person> "no 3"."""
        if self._mqtt_unsub:
            self._mqtt_unsub()
            self._mqtt_unsub = None
        s = self.s
        if not (s["presence_enabled"] and s["presence_mqtt"] and "mqtt" in self.hass.config.components):
            return
        from homeassistant.components import mqtt  # noqa: PLC0415

        base = f"{s['mqtt_base_topic'].rstrip('/')}/presence/answer"

        async def received(msg) -> None:
            person, answer = None, msg.payload
            if msg.topic.startswith(base + "/"):
                person = msg.topic[len(base) + 1:]
            else:
                try:
                    data = json.loads(msg.payload)
                    person, answer = data.get("person"), data.get("answer")
                except (ValueError, AttributeError):
                    _LOGGER.warning("Presence answer not understood: %s", msg.payload)
                    return
            await self.async_presence_answer(person, answer)

        try:
            self._mqtt_unsub = await mqtt.async_subscribe(self.hass, f"{base}/#", received)
            unsub_plain = await mqtt.async_subscribe(self.hass, base, received)
            first = self._mqtt_unsub
            self._mqtt_unsub = lambda: (first(), unsub_plain())
        except Exception as err:  # noqa: BLE001 - MQTT down must not stop the control
            self.presence["error"] = f"MQTT subscribe failed: {err}"

    # ----------------------------------------------------------------------------- learning mode

    def _limit(self) -> float:
        """Outside temperature at which heating stops, for the degree days."""
        yearly = ((self.history or {}).get("model") or {}).get("yearly") or {}
        return yearly.get("heating_limit") or learning_logic.DEFAULT_LIMIT

    def days(self) -> list[dict]:
        return [self.day_log[d] for d in sorted(self.day_log) if "date" in self.day_log[d]]

    def _learning_today(self, now: datetime) -> dict:
        """The settings that today's variant changes. The variant is chosen once, at the first run of the day."""
        s = self.s
        day = self._day(now)
        exp = day.get("experiment")
        if exp is None and s["learn_enabled"]:
            state, exp, finished = learning_logic.plan_day(self.learning, self.days(), s, day["date"], self._limit())
            if exp is not None:
                # a day only counts when the variant was used from the start of the day
                exp["whole_day"] = now - dt_util.start_of_local_day(now) < timedelta(hours=2)
                day["experiment"] = exp
                self.learning.update(state)
            if finished:
                self._finish_experiment(finished)
        if exp is None:
            return {}
        if exp.get("stopped") or not s["learn_enabled"] or not s.get(f"learn_{exp['param']}"):
            exp["stopped"] = True  # switched off during the day: this day does not count
            return {}
        return exp["set"]

    def _finish_experiment(self, result: dict) -> None:
        """Store the result; with 'Use the best automatically' save the best variant as the setting."""
        variant = next((v for v in result["variants"] if v["label"] == result["best"]), None)
        result["applied"] = False
        if self.s["learn_auto_apply"] and variant and not variant["current"] and variant["set"]:
            options = {**settings_mod.merged(self.entry.options), **variant["set"]}
            self.hass.config_entries.async_update_entry(self.entry, options=options)
            result["applied"] = True
            _LOGGER.info("Learning mode: %s set to %s (%s)", result["title"], result["best"], result["reason"])
        result["finished"] = dt_util.now().date().isoformat()
        self.learning.setdefault("results", {})[result["param"]] = result

    def _learning_view(self, now: datetime) -> dict:
        s = self.s
        today = self.day_log.get(now.date().isoformat(), {}).get("experiment")
        param, run = self.learning.get("param"), self.learning.get("run")
        running = None
        if s["learn_enabled"] and param in learning_logic.PARAMS and run:
            running = learning_logic.score(param, run, self.days(), s, self._limit())
            running["variants_planned"] = [v["label"] for v in learning_logic.variants(param, s)]
        return {
            "enabled": s["learn_enabled"],
            "items": learning_logic.enabled(s),
            "today": today,
            "running": running,
            "results": self.learning.get("results", {}),
            "days_logged": len(self.day_log),
            "limit": self._limit(),
            "upload": self.upload,
        }

    def export(self) -> dict:
        """The day log for the download and the upload."""
        limit = self._limit()
        rows = []
        for d in self.days():
            exp = d.get("experiment") or {}
            rows.append({**learning_logic.day_values(d, limit), "experiment": exp.get("param"),
                         "variant": exp.get("label"),
                         "useful": learning_logic.useful(d, exp["param"], limit) if exp else None,
                         "warm_on_time": learning_logic.comfort(d, self.s), "settings": d.get("settings") or {}})
        return {
            "version": VERSION,
            "exported": dt_util.now().isoformat(),
            "heating_limit": limit,
            "days": rows,
            "learning": self.learning,
            "csv": learning_logic.to_csv(self.days(), self.s, limit),
        }

    def diagnostics(self) -> dict:
        """Everything the Status and History pages show, the settings (secrets masked) and the history
        days, so the control can be analysed afterwards."""
        return {
            "version": VERSION,
            "exported": dt_util.now().isoformat(),
            "settings": settings_mod.for_page(self.s),
            "status": self.data,
            "history_days": (self.history or {}).get("days") or [],
        }

    async def async_upload(self) -> str:
        """Upload days.csv, log.json and status.json to the private GitHub repository. Public repositories are refused."""
        s = self.s
        repo, token = s["github_repo"].strip(), s["github_token"]
        folder = s["github_folder"].strip("/ ")
        try:
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                raise ValueError("set the repository as owner/name")
            if not token:
                raise ValueError("no access token")
            session = async_get_clientsession(self.hass)
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                       "X-GitHub-Api-Version": "2022-11-28"}
            api = f"https://api.github.com/repos/{repo}"
            async with session.get(api, headers=headers) as r:
                if r.status != 200:
                    raise ValueError(f"repository {repo} not found or no access (HTTP {r.status})")
                if not (await r.json()).get("private"):
                    raise ValueError(f"{repo} is public: not uploaded, the log shows when nobody is home")
            data = self.export()
            files = {"days.csv": data.pop("csv"), "log.json": json.dumps(data, indent=1, default=str),
                     "status.json": json.dumps(self.diagnostics(), indent=1, default=str)}
            for name, content in files.items():
                url = f"{api}/contents/{folder + '/' if folder else ''}{name}"
                async with session.get(url, headers=headers) as r:
                    sha = (await r.json()).get("sha") if r.status == 200 else None
                body = {"message": f"Home Heating log {dt_util.now().date().isoformat()}",
                        "content": base64.b64encode(content.encode()).decode()}
                if sha:
                    body["sha"] = sha
                async with session.put(url, headers=headers, json=body) as r:
                    if r.status not in (200, 201):
                        raise ValueError(f"writing {name} failed (HTTP {r.status})")
            message = f"uploaded {len(data['days'])} days to {repo}"
            self.upload = {"time": dt_util.now().isoformat(), "ok": True, "message": message}
        except Exception as err:  # noqa: BLE001 - shown on the page, the control goes on
            message = f"upload failed: {err}"
            self.upload = {"time": dt_util.now().isoformat(), "ok": False, "message": message}
            _LOGGER.warning("Home Heating %s", message)
        await self.async_tick()
        return message

    # ----------------------------------------------------------------------------- services

    async def async_start_legionella(self) -> None:
        self.boiler_state.legionella = True
        await self.async_tick()

    async def async_plan_prices(self) -> None:
        now = dt_util.now()
        self._plan_prices(now, {"in_solar_remaining_today": self._read("in_solar_remaining_today", now.timestamp())}, force=True)
        await self.async_tick()

    @callback
    def status(self) -> dict:
        return self.data
