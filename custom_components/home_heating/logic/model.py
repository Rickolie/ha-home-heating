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
3. COP: how much it drops per °C warmer water.
   - learned: from days with a different water temperature at the same outside temperature
   - estimated until then: 2.5 % of the COP per °C

The result is a table per inside temperature (14 to 22 °C in steps of 0.5) with the water
temperature, COP and power per outside temperature. The History heating curve reads it.
"""

from __future__ import annotations

SETPOINTS = [14 + 0.5 * i for i in range(17)]  # 14.0 .. 22.0
OUTSIDE = list(range(-20, 26))  # °C
MIN_DAYS_CUBIC = 10
MIN_SPAN_CUBIC = 6.0  # °C outside
MIN_DAYS_LEARN = 20
MIN_INSIDE_SPREAD = 0.4  # °C standard deviation of the inside temperature
MIN_WATER_SPREAD = 0.5  # °C standard deviation of the water temperature, after the outside temperature
DEFAULT_INSIDE = 20.0  # assumed inside temperature of the history without an inside sensor
COP_DROP_ESTIMATE = 0.025  # fraction of the COP per °C warmer water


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


def _cop_drop(days: list[dict], water: dict, cop: dict) -> tuple[float | None, int]:
    """Learned COP change per °C warmer water, from the deviations of the days from the base curves."""
    pts = [(d["water_target_temp_avg"] - value(water, d["outside_temp_avg"]), d["cop_avg"] - value(cop, d["outside_temp_avg"]))
           for d in days if d.get("cop_avg") is not None and d.get("water_target_temp_avg") is not None]
    if len(pts) < MIN_DAYS_LEARN or _std([p[0] for p in pts]) < MIN_WATER_SPREAD:
        return None, len(pts)
    m = sum(a * b for a, b in pts) / sum(a * a for a, _ in pts)
    return min(max(m, -0.5), 0.0), len(pts)  # warmer water never improves the COP


# ------------------------------------------------------------------------------------- model


def build(days: list[dict]) -> dict | None:
    """The model and its tables per inside temperature, or None without a water temperature curve."""
    water = fit_curve([(d["outside_temp_avg"], d.get("water_target_temp_avg")) for d in days])
    if water is None:
        return None
    cop = fit_curve([(d["outside_temp_avg"], d.get("cop_avg")) for d in days])
    power = fit_curve([(d["outside_temp_avg"], d.get("power_avg")) for d in days])
    insides = [d["inside_temp_avg"] for d in days if d.get("inside_temp_avg") is not None]
    reference = round(_mean(insides), 1) if insides else DEFAULT_INSIDE
    k_inside, inside_days = _inside_shift(days, water, reference)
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

    return {
        "reference_inside": reference,
        "inside_measured": bool(insides),
        "inside": {"learned": k_inside is not None, "per_degree": k_inside, "days": inside_days},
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
