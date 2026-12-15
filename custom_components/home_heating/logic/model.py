"""Learned heating model: curves against the outside temperature, per inside temperature.

From the days in the history:
1. Base curves against the outside temperature: water target temperature, power and COP.
   A third degree polynomial when there is enough data (at least MIN_DAYS_CUBIC days over at least
   MIN_SPAN_CUBIC °C outside), else a straight line. Beyond the outside temperatures in the data the
   curve continues as a straight line with the slope of the overall straight-line fit: a polynomial
   can run off outside its data.
2. Inside temperature: how much warmer the water has to be per °C warmer inside.
   - learned: from days with a different inside temperature at the same outside temperature
     (enough days, and enough spread in the inside temperature)
   - estimated until then: heat loss is proportional to (inside - outside), so one °C warmer inside
     needs (1 - curve slope) °C warmer water
   - a learned value is only used when it is physically plausible: at least 1 and between
     PLAUSIBLE_LOW and PLAUSIBLE_HIGH times the estimate. When the old control set the water
     temperature from the outside temperature only, the inside temperature varied by sun and other
     gains instead of by the water temperature, and the learned value comes out far too low.
3. COP: how much it drops per °C warmer water.
   - learned: from days with a different water temperature at the same outside temperature
   - estimated until then: 2.5 % of the COP per °C

4. Yearly energy per inside temperature (an estimate):
   - heat loss: the heat delivered per day (power x COP) against the outside temperature is a straight
     line that reaches 0 at the heating limit; one °C warmer inside moves the limit up by one °C
   - electricity = heat / COP (the COP for that inside temperature)
   - a typical year: days per outside temperature, normally distributed around the yearly average
     (De Bilt: 10.5 °C, spread 6.5 °C)
   Space heating only, no hot water.

The result is a table per inside temperature (14 to 22 °C in steps of 0.5) with the water
temperature, COP and power per outside temperature. The History heating curve reads it.
"""

from __future__ import annotations

import math

SETPOINTS = [14 + 0.5 * i for i in range(17)]  # 14.0 .. 22.0
OUTSIDE = list(range(-20, 26))  # °C
MIN_DAYS_CUBIC = 10
MIN_SPAN_CUBIC = 6.0  # °C outside
MIN_DAYS_LEARN = 20
MIN_INSIDE_SPREAD = 0.4  # °C standard deviation of the inside temperature
PLAUSIBLE_LOW = 0.6  # learned inside shift, as a fraction of the estimate (1 - curve slope)
PLAUSIBLE_HIGH = 1.6
MIN_WATER_SPREAD = 0.5  # °C standard deviation of the water temperature, after the outside temperature
DEFAULT_INSIDE = 20.0  # assumed inside temperature of the history without an inside sensor
COP_DROP_ESTIMATE = 0.025  # fraction of the COP per °C warmer water
CLIMATE_SPREAD = 6.5  # °C, standard deviation of the daily average outside temperature over a year (De Bilt)


# ------------------------------------------------------------------------------------- least squares


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Solve a x = b (Gaussian elimination with partial pivoting). None when singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                factor = m[r][col] / m[col][col]
                m[r] = [v - factor * w for v, w in zip(m[r], m[col], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def _least_squares(rows: list[list[float]], ys: list[float]) -> list[float] | None:
    k = len(rows[0])
    ata = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    aty = [sum(r[i] * y for r, y in zip(rows, ys, strict=True)) for i in range(k)]
    return _solve(ata, aty)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _std(values: list[float]) -> float:
    m = _mean(values)
    return (sum((v - m) ** 2 for v in values) / len(values)) ** 0.5


# ------------------------------------------------------------------------------------- curves


def fit_curve(points: list[tuple[float, float]]) -> dict | None:
    """Curve y(outside) through the points: third degree when there is enough data, else a straight line."""
    points = [(x, y) for x, y in points if x is not None and y is not None]
    if len(points) < 2:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    span = max(xs) - min(xs)
    if span == 0:
        return None
    degree = 3 if len(points) >= MIN_DAYS_CUBIC and span >= MIN_SPAN_CUBIC else 1
    x_mean, x_scale = _mean(xs), max(_std(xs), 1.0)  # scaled x keeps the equations well conditioned
    rows = [[((x - x_mean) / x_scale) ** k for k in range(degree + 1)] for x in xs]
    coef = _least_squares(rows, ys)
    line = _least_squares([[1.0, x] for x in xs], ys)
    if coef is None or line is None:
        return None
    return {"degree": degree, "coef": coef, "x_mean": x_mean, "x_scale": x_scale,
            "x_min": min(xs), "x_max": max(xs), "edge_slope": line[1], "days": len(points)}


def _poly(c: dict, x: float) -> float:
    u = (x - c["x_mean"]) / c["x_scale"]
    return sum(a * u**k for k, a in enumerate(c["coef"]))


def value(c: dict, x: float) -> float:
    """The curve at x; beyond the data a straight line from the edge."""
    if x < c["x_min"]:
        return _poly(c, c["x_min"]) + c["edge_slope"] * (x - c["x_min"])
    if x > c["x_max"]:
        return _poly(c, c["x_max"]) + c["edge_slope"] * (x - c["x_max"])
    return _poly(c, x)


def slope(c: dict, x: float) -> float:
    """Slope of the curve at x (°C per °C outside)."""
    if x < c["x_min"] or x > c["x_max"]:
        return c["edge_slope"]
    h = 0.25
    return (value(c, min(x + h, c["x_max"])) - value(c, max(x - h, c["x_min"]))) / (
        min(x + h, c["x_max"]) - max(x - h, c["x_min"]))


# ------------------------------------------------------------------------------------- sensitivities


def _inside_shift(days: list[dict], water: dict, reference: float) -> tuple[float | None, int]:
    """Learned °C water per °C inside, from the deviations of the days from the base curve."""
    pts = [(d["inside_temp_avg"] - reference, d["water_target_temp_avg"] - value(water, d["outside_temp_avg"]))
           for d in days if d.get("inside_temp_avg") is not None and d.get("water_target_temp_avg") is not None]
    if len(pts) < MIN_DAYS_LEARN or _std([p[0] for p in pts]) < MIN_INSIDE_SPREAD:
        return None, len(pts)
    k = sum(a * b for a, b in pts) / sum(a * a for a, _ in pts)
    return min(max(k, 0.3), 5.0), len(pts)  # physically plausible range


def _inside_estimate(water: dict) -> float:
    """Estimated °C water per °C inside, averaged over the data range: 1 - curve slope."""
    lo, hi = water["x_min"], water["x_max"]
    xs = [lo + (hi - lo) * i / 10 for i in range(11)]
    return _mean([1 - slope(water, x) for x in xs])


def plausible_inside_shift(learned: float, estimate: float) -> str | None:
    """None when a learned inside shift is physically plausible, else the reason why not."""
    if learned < max(1.0, PLAUSIBLE_LOW * estimate):
        return "too low"
    if learned > PLAUSIBLE_HIGH * estimate:
        return "too high"
    return None


def _cop_drop(days: list[dict], water: dict, cop: dict) -> tuple[float | None, int]:
    """Learned COP change per °C warmer water, from the deviations of the days from the base curves."""
    pts = [(d["water_target_temp_avg"] - value(water, d["outside_temp_avg"]), d["cop_avg"] - value(cop, d["outside_temp_avg"]))
           for d in days if d.get("cop_avg") is not None and d.get("water_target_temp_avg") is not None]
    if len(pts) < MIN_DAYS_LEARN or _std([p[0] for p in pts]) < MIN_WATER_SPREAD:
        return None, len(pts)
    m = sum(a * b for a, b in pts) / sum(a * a for a, _ in pts)
    return min(max(m, -0.5), 0.0), len(pts)  # warmer water never improves the COP


# ------------------------------------------------------------------------------------- model


def climate_days(mean: float, spread: float = CLIMATE_SPREAD) -> list[tuple[int, float]]:
    """Days per whole °C outside temperature in a typical year (365 days)."""
    xs = range(-20, 36)
    weights = [math.exp(-0.5 * ((x - mean) / spread) ** 2) for x in xs]
    total = sum(weights)
    return [(x, 365 * w / total) for x, w in zip(xs, weights, strict=True)]


def yearly_energy(water: dict, cop: dict | None, power: dict | None, reference: float, cop_at, climate_mean: float) -> dict | None:
    """Estimated electricity per year for space heating, per inside temperature."""
    if cop is None or power is None:
        return None
    # heat delivered (kW) against the outside temperature, inside the data: heat = loss x (limit - outside)
    lo, hi = math.ceil(water["x_min"]), math.floor(water["x_max"])
    pts = [(x, max(value(power, x), 0.0) / 1000 * max(value(cop, x), 0.0)) for x in range(lo, hi + 1)]
    if len(pts) < 3:
        return None
    line = _least_squares([[1.0, x] for x, _ in pts], [h for _, h in pts])
    if line is None or line[1] >= 0:
        return None
    loss = -line[1]  # kW heat per °C difference
    limit = line[0] / loss  # outside temperature without heating, at the reference inside temperature
    kwh = {}
    for s in SETPOINTS:
        total = 0.0
        for x, days in climate_days(climate_mean):
            heat = loss * max(limit + (s - reference) - x, 0.0)
            if heat > 0:
                total += heat / max(cop_at(s, x), 1.0) * 24 * days
        kwh[f"{s:.1f}"] = round(total)
    return {"kwh": kwh, "heat_loss_kw_per_degree": round(loss, 3), "heating_limit": round(limit, 1),
            "climate_mean": climate_mean}


def build(days: list[dict], climate_mean: float = 10.5) -> dict | None:
    """The model and its tables per inside temperature, or None without a water temperature curve."""
    water = fit_curve([(d["outside_temp_avg"], d.get("water_target_temp_avg")) for d in days])
    if water is None:
        return None
    cop = fit_curve([(d["outside_temp_avg"], d.get("cop_avg")) for d in days])
    power = fit_curve([(d["outside_temp_avg"], d.get("power_avg")) for d in days])
    insides = [d["inside_temp_avg"] for d in days if d.get("inside_temp_avg") is not None]
    reference = round(_mean(insides), 1) if insides else DEFAULT_INSIDE
    k_learned, inside_days = _inside_shift(days, water, reference)
    k_estimate = _inside_estimate(water)
    rejected = plausible_inside_shift(k_learned, k_estimate) if k_learned is not None else None
    k_inside = k_learned if rejected is None else None
    m_cop, cop_days = _cop_drop(days, water, cop) if cop else (None, 0)

    def water_at(setpoint: float, x: float) -> float:
        shift = k_inside if k_inside is not None else 1 - slope(water, x)
        return value(water, x) + (setpoint - reference) * shift

    def cop_at(setpoint: float, x: float) -> float | None:
        if cop is None:
            return None
        base = value(cop, x)
        drop = m_cop if m_cop is not None else -COP_DROP_ESTIMATE * base
        return max(base + drop * (water_at(setpoint, x) - value(water, x)), 0.0)

    yearly = yearly_energy(water, cop, power, reference, cop_at, climate_mean)

    return {
        "yearly": yearly,
        "reference_inside": reference,
        "inside_measured": bool(insides),
        "inside": {"learned": k_inside is not None, "per_degree": k_inside, "days": inside_days,
                   "estimate": round(k_estimate, 2), "rejected": rejected,
                   "learned_value": None if k_learned is None else round(k_learned, 2)},
        "cop_drop": {"learned": m_cop is not None, "per_degree": m_cop, "days": cop_days},
        "degree": {"water": water["degree"], "cop": cop["degree"] if cop else None,
                   "power": power["degree"] if power else None},
        "data_range": [round(water["x_min"], 1), round(water["x_max"], 1)],
        "setpoints": SETPOINTS,
        "outside": OUTSIDE,
        "water": {f"{s:.1f}": [round(water_at(s, x), 1) for x in OUTSIDE] for s in SETPOINTS},
        "cop": {f"{s:.1f}": [None if cop is None else round(cop_at(s, x), 2) for x in OUTSIDE] for s in SETPOINTS},
        "power": [None if power is None else round(max(value(power, x), 0.0)) for x in OUTSIDE],
    }


def table(model: dict, key: str, setpoint: float) -> list[tuple[float, float]]:
    """(outside, value) points of a table for the inside temperature nearest to setpoint."""
    nearest = min(model["setpoints"], key=lambda s: abs(s - setpoint))
    values = model[key][f"{nearest:.1f}"] if key != "power" else model["power"]
    return [(x, v) for x, v in zip(model["outside"], values, strict=True) if v is not None]
