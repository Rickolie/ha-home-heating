"""Heat pump feedforward: the water temperature from the outside temperature.

Steps, in this order:
1. Outside temperature: the current measurement, or the weather forecast.
2. Cooling: when the outside temperature will be above the set value, cool along the cooling table.
3. Heating curve: the manual lookup table, or the learned history curve for the chosen inside
   temperature (model.py).
   Then the inside correction: a slow feedback on the measured inside temperature (correction.py).
4. Simple day schedule: in mild weather heat at a fixed water temperature from the start time,
   at least the minimum time, until the inside temperature is reached; then off for the rest of the day.
5. Rate limit: the heating curve water temperature changes at most a set number of °C per hour.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise

from . import correction as correction_logic
from . import model as model_logic
from .curve import interpolate, table_from_rows

HOUR = 3600


@dataclass
class FeedforwardInput:
    now: datetime  # local, timezone aware
    outside: float | None  # current outside temperature
    outside_avg_24h: float | None  # measured average of the last 24 hours
    inside: float | None
    forecast: list[tuple[float, float]] | None = None  # [(timestamp s, °C)], sorted
    forecast_fetched: float | None = None  # timestamp s
    history_fit: dict | None = None  # straight lines from the history: {"water_target_temp": {...}, "power": .., "cop": ..}
    history_model: dict | None = None  # learned curves per inside temperature (model.py)
    target_steady: bool = True  # the target inside temperature is not changing (no change or boost running)
    target_changing: bool = False  # a change of the target inside temperature is running (change time)


@dataclass
class FeedforwardState:
    """Remembered between runs (and restarts)."""

    stopped_day: str | None = None  # heating day on which the simple schedule stopped
    cooling: bool = False
    inside_correction: float = 0.0  # °C water, slow feedback on the inside temperature
    last_ts: float | None = None  # timestamp of the previous calculation
    last_water: float | None = None  # water temperature of the previous calculation
    last_mode: str | None = None


@dataclass
class FeedforwardResult:
    available: bool
    reason: str = ""
    demand: str = "off"  # "heat", "cool" or "off"
    mode: str = ""  # "Curve", "Simple", "Cooling"
    water_temp: float | None = None
    outside_temp: float | None = None
    outside_source: str = ""
    outside_temp_used: float | None = None
    outside_temp_avg_used: float | None = None
    forecast_temp: float | None = None
    forecast_bias: float | None = None
    curve_source: str = ""
    slope: float | None = None
    intercept: float | None = None
    expected_power: float | None = None
    expected_cop: float | None = None
    heating_day: str | None = None
    details: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------------- forecast


def forecast_at(forecast: list[tuple[float, float]], t: float) -> float:
    """Temperature at time t, linear between the hourly forecast points."""
    if t <= forecast[0][0]:
        return forecast[0][1]
    for (t0, v0), (t1, v1) in pairwise(forecast):
        if t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return forecast[-1][1]


def forecast_average(forecast: list[tuple[float, float]], start: float, hours: float) -> float:
    """Average temperature over [start, start + hours], sampled every 15 minutes."""
    if not hours > 0:
        return forecast_at(forecast, start)
    steps = max(1, round(hours * 4))
    total = sum(forecast_at(forecast, start + (i + 0.5) * hours * HOUR / steps) for i in range(steps))
    return total / steps


def forecast_max(forecast: list[tuple[float, float]], start: float, hours: float) -> float:
    """Highest forecast temperature in [start, start + hours]."""
    values = [v for t, v in forecast if start <= t <= start + hours * HOUR]
    values.append(forecast_at(forecast, start))
    return max(values)


def forecast_recent(inp: FeedforwardInput, max_age_h: float) -> bool:
    return bool(
        inp.forecast
        and inp.forecast_fetched is not None
        and inp.now.timestamp() - inp.forecast_fetched < max_age_h * HOUR
    )


# ------------------------------------------------------------------------------------- helpers


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _line(fit: dict | None, x: float) -> float | None:
    if not fit or fit.get("slope") is None or fit.get("intercept") is None:
        return None
    return fit["slope"] * x + fit["intercept"]


def heating_day(now: datetime, start_time: str) -> str:
    """Heating day that started at start_time. Before that time the previous day still counts."""
    hour, minute = (int(p) for p in (start_time or "00:00").split(":")[:2])
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < start:
        start -= timedelta(days=1)
    return start.isoformat()


# ------------------------------------------------------------------------------------- calculate


def calculate(inp: FeedforwardInput, s: dict, state: FeedforwardState) -> FeedforwardResult:
    """Feedforward water temperature. Updates `state` (simple schedule stop, cooling)."""
    if inp.outside is None:
        return FeedforwardResult(False, "outside temperature unavailable")

    r = FeedforwardResult(True, outside_temp=inp.outside)
    now = inp.now.timestamp()
    hours = (now - state.last_ts) / HOUR if state.last_ts is not None else 0.0

    # 1. Outside temperature: current or forecast ------------------------------------------
    r.outside_source = s["outside_source"]
    r.outside_temp_used = inp.outside
    r.outside_temp_avg_used = inp.outside_avg_24h
    use_forecast = s["outside_source"] == "Forecast"
    if use_forecast and not forecast_recent(inp, s["forecast_max_age_hours"]):
        r.outside_source = "Current (forecast unavailable)"
        use_forecast = False
    bias = 0.0
    if use_forecast:
        # Optional: shift the forecast by the difference with the measurement right now
        if s["forecast_bias_correction"]:
            bias = inp.outside - forecast_at(inp.forecast, now)
        forecast_temp = forecast_average(inp.forecast, now + s["forecast_lead_time"] * HOUR, s["forecast_window"]) + bias
        weight = min(max(s["forecast_weight"], 0), 100) / 100
        r.forecast_temp = forecast_temp
        r.forecast_bias = bias
        r.outside_temp_used = inp.outside + weight * (forecast_temp - inp.outside)
        r.outside_temp_avg_used = forecast_average(inp.forecast, now, s["simple_forecast_hours"]) + bias

    x = r.outside_temp_used

    # 2. Cooling ------------------------------------------------------------------------------
    if s["cooling_enabled"]:
        # "Will be above": the highest forecast temperature of the coming hours, else the current one
        coming = (
            forecast_max(inp.forecast, now, s["cooling_forecast_hours"]) + bias if use_forecast else inp.outside
        )
        r.details["cooling_trigger_temp"] = _round(coming, 1)
        if coming >= s["cooling_from_outside"]:
            state.cooling = True
        elif coming < s["cooling_from_outside"] - s["cooling_hysteresis"]:
            state.cooling = False
    else:
        state.cooling = False

    if state.cooling:
        cooling_table = table_from_rows(s["cooling_table"])
        water = interpolate(cooling_table, x)
        r.mode, r.demand, r.curve_source = "Cooling", "cool", "Cooling table"
        r.water_temp = max(water, s["cooling_min_water"])
        return _finish(r, inp, s, state, hours)

    # 3. Heating curve ----------------------------------------------------------------------------
    hist = (inp.history_fit or {}).get("water_target_temp")
    # Smart heating sets a target inside temperature; without it the chosen history inside temperature
    target = s.get("target_inside")
    setpoint = target if target is not None else s["history_inside_setpoint"]
    if s["curve_source"] == "History" and inp.history_model:
        # learned curve for the chosen inside temperature
        r.curve_source = f"History ({setpoint:g} °C inside)"
        # between the curves of the two nearest inside temperatures (steps of 0.5 °C)
        low = math.floor(setpoint * 2) / 2
        part = (setpoint - low) / 0.5
        water = interpolate(model_logic.table(inp.history_model, "water", low), x)
        if part > 0:
            water += part * (interpolate(model_logic.table(inp.history_model, "water", low + 0.5), x) - water)
    elif s["curve_source"] == "History" and _line(hist, x) is not None:
        r.curve_source, r.slope, r.intercept = "History (straight line)", hist["slope"], hist["intercept"]
        water = _line(hist, x)
    else:
        r.curve_source = "Manual (history unavailable)" if s["curve_source"] == "History" else "Manual"
        table = table_from_rows(s["heating_table"])
        water = interpolate(table, x)
        if target is not None and target != s["table_inside_temp"]:
            # warmer inside needs warmer water: (1 - slope of the table) °C water per °C inside
            table_slope = (interpolate(table, x + 0.5) - interpolate(table, x - 0.5)) / 1.0
            water += (target - s["table_inside_temp"]) * (1 - table_slope)
            r.details["table_shift"] = round((target - s["table_inside_temp"]) * (1 - table_slope), 1)
    if s.get("curve_offset"):
        water += s["curve_offset"]
        r.details["offset"] = s["curve_offset"]
    correction_before = state.inside_correction
    water += _inside_correction(inp, s, state, r, setpoint if r.curve_source.startswith("History") else
                                (target if target is not None else s["table_inside_temp"]), hours)
    r.mode, r.demand = "Curve", "heat"
    r.water_temp = min(max(water, s["min_water_temp"]), s["max_water_temp"])

    # 4. Simple day schedule (mild weather) --------------------------------------------------------
    avg = r.outside_temp_avg_used
    if s["simple_enabled"] and avg is not None and avg >= s["simple_outside_temp"]:
        r.mode = "Simple"
        state.inside_correction = correction_before  # the fixed water temperature is not corrected
        r.details.pop("inside_correction", None)
        r.water_temp = s["simple_water_temp"]
        r.heating_day = heating_day(inp.now, s["simple_start_time"])
        heated_h = (inp.now - datetime.fromisoformat(r.heating_day)).total_seconds() / HOUR
        r.details["simple_heated_hours"] = round(heated_h, 2)
        if state.stopped_day == r.heating_day:
            r.demand = "off"  # stopped earlier today
        elif heated_h < s["simple_min_hours"]:
            pass  # heat at least the minimum time, also when it is already warm enough inside
        elif inp.inside is not None and inp.inside >= _stop_temp(s):
            state.stopped_day = r.heating_day  # reached: off for the rest of the heating day
            r.demand = "off"
        # inside temperature unavailable: keep heating

    return _finish(r, inp, s, state, hours)


def _inside_correction(inp: FeedforwardInput, s: dict, state: FeedforwardState, r: FeedforwardResult,
                       target: float, hours: float) -> float:
    """The inside correction for the heating curve (°C water), updated for the time since the last run."""
    if not s.get("inside_correction_enabled"):
        state.inside_correction = 0.0
        return 0.0
    state.inside_correction = correction_logic.inside_correction(
        state.inside_correction, target, inp.inside, hours, inp.target_steady,
        s["inside_correction_gain"], s["inside_correction_max"], s["inside_correction_dead_band"])
    r.details["inside_correction"] = round(state.inside_correction, 2)
    r.details["inside_correction_target"] = target
    return state.inside_correction


def _stop_temp(s: dict) -> float:
    """Stop temperature of the simple day schedule: the smart heating target when it differs from normal."""
    target = s.get("target_inside")
    if target is not None and target != s["smart_normal_temp"]:
        return target
    return s["simple_stop_inside_temp"]


def _finish(r: FeedforwardResult, inp: FeedforwardInput, s: dict | None = None,
            state: FeedforwardState | None = None, hours: float = 0.0) -> FeedforwardResult:
    if state is not None and s is not None:
        # 5. Rate limit, only from one heating curve value to the next (not after a gap or another mode)
        # not while the target changes: that is already a ramp over the change time, which must not be slowed down
        if r.mode == "Curve" and state.last_mode == "Curve" and hours < 1 and not inp.target_changing:
            limited = correction_logic.rate_limit(state.last_water, r.water_temp, hours, s["water_max_change"])
            if limited != r.water_temp:
                r.details["water_unlimited"] = round(r.water_temp, 1)
                r.water_temp = limited
        state.last_ts, state.last_water, state.last_mode = inp.now.timestamp(), r.water_temp, r.mode
    fit = inp.history_fit or {}
    x = r.outside_temp_used
    m = inp.history_model
    if m and s is not None:
        # expected from the learned curves, for the chosen inside temperature
        setpoint = s["history_inside_setpoint"]
        power, cop = model_logic.table(m, "power", setpoint), model_logic.table(m, "cop", setpoint)
        r.expected_power = _round(interpolate(power, x), 0) if power else None
        r.expected_cop = _round(interpolate(cop, x), 2) if cop else None
    else:
        r.expected_power = _round(_line(fit.get("power"), x), 0)
        r.expected_cop = _round(_line(fit.get("cop"), x), 2)
    for key, digits in (("water_temp", 1), ("outside_temp_used", 1), ("outside_temp_avg_used", 1),
                        ("forecast_temp", 1), ("forecast_bias", 1)):
        setattr(r, key, _round(getattr(r, key), digits))
    return r
