"""Learning mode: try other values for one thing at a time and compare the days.

1. Experiments: one of PARAMS at a time (only the ones checked in the settings). Each has a few
   variants around the current setting, for example the change time 2, 3 and 4 hours.
2. Every day gets one variant: the one with the fewest useful days so far, so the variants alternate
   and get similar weather. The day log stores the variant and the settings that were used.
3. An experiment ends when every variant has `learn_days` useful days, or after `learn_max_days`.
   Then the next checked item starts.
4. Score: electricity cost per degree day. Degree days = how far the average outside temperature was
   below the temperature at which heating stops (the heating limit). Cold and mild days can then be
   compared. Days with fewer than MIN_DEGREE_DAYS do not count: too little heating to compare.
5. Comfort: a day is warm on time when the inside temperature was at least the normal temperature
   minus the comfort margin when you came home, and on average during the normal hours. A variant
   only counts as good when at least MIN_COMFORT of its days were warm on time.
6. Cycling: a day is calm with at most `learn_max_starts` compressor starts and no short cycles (runs
   shorter than `short_cycle_minutes`). A variant only counts as good when at least MIN_CALM of its
   days were calm. On top of that every start costs `learn_start_cost` (wear, the inefficient start),
   a short cycle twice: the score is (electricity cost + start costs) per degree day.
7. Best: the good variant with the lowest score, when it is at least MIN_GAIN lower than the current
   setting.

The day log record (filled by the controller every run) is described in day_values().
"""

from __future__ import annotations

import csv
import io
from datetime import date as date_cls

PARAMS = ["level", "change", "boost", "curve"]
TITLES = {"level": "Away and work temperatures", "change": "Change time", "boost": "Boost", "curve": "Water temperature offset"}
LEVEL_KEYS = ["work_temp", "away_short_temp", "away_mid_temp", "away_long_temp"]
BOOST_KEYS = ["boost_price_enabled", "boost_solar_enabled", "boost_cop_enabled"]
# the settings stored with every day
SNAPSHOT = ["smart_enabled", "smart_normal_temp", "change_hours", *LEVEL_KEYS, "boost_temp", *BOOST_KEYS,
            "curve_offset", "curve_source", "history_inside_setpoint", "simple_enabled", "outside_source",
            "outputs_enabled", "hp_enabled", "writes_water_temp"]

MIN_DEGREE_DAYS = 3.0
MIN_COVERAGE_S = 20 * 3600  # a day counts when it was logged for at least 20 hours
MIN_LOWERED_S = 3600  # level and change time: at least one hour in a work or away period
MIN_COMFORT = 0.8
MIN_CALM = 0.8
MIN_GAIN = 0.03
DEFAULT_LIMIT = 17.0  # °C outside at which heating stops, until the history knows it


# ------------------------------------------------------------------------------------- variants


def variants(param: str, s: dict) -> list[dict]:
    """The variants of an experiment: {"label", "set": settings to change}. The first variant that
    changes nothing is the current setting ("as set"). Variants that come out the same are dropped."""
    normal = s["smart_normal_temp"]
    options: list[tuple[str, dict]] = []
    if param == "level":
        for d in (-1, 0, 1):
            options.append(("as set" if d == 0 else f"{d:+d} °C", {k: min(s[k] + d, normal) for k in LEVEL_KEYS}))
        options.append(("not lowering", {k: normal for k in LEVEL_KEYS}))
    elif param == "change":
        t = s["change_hours"]
        shorter = t - 1 if t >= 1.5 else t / 2
        for value in (shorter, t, min(t + 1, 12)):
            options.append((f"{value:g} h" + (" (as set)" if value == t else ""), {"change_hours": value}))
    elif param == "boost":
        if not any(s[k] for k in BOOST_KEYS):
            return []  # no boosts set: nothing to compare
        options.append(("no boosts", {k: False for k in BOOST_KEYS}))
        options.append(("as set", {}))
        options.append((f"boost {min(s['boost_temp'] + 1, 24):g} °C", {"boost_temp": min(s["boost_temp"] + 1, 24)}))
    elif param == "curve":
        for d in (-1, 0, 1):
            value = min(max(s["curve_offset"] + d, -5), 5)
            options.append((f"offset {value:+g} °C" + (" (as set)" if d == 0 else ""), {"curve_offset": value}))
    keys = sorted({k for _, change in options for k in change})
    result, seen = [], set()
    for label, change in options:
        effective = tuple({**s, **change}.get(k) for k in keys)
        if effective in seen:
            continue
        seen.add(effective)
        current = all({**s, **change}.get(k) == s.get(k) for k in keys)
        result.append({"label": label, "set": {k: v for k, v in change.items() if v != s.get(k)}, "current": current})
    return result


def enabled(s: dict) -> list[str]:
    """The checked items that have at least two different variants."""
    if not s["learn_enabled"]:
        return []
    return [p for p in PARAMS if s[f"learn_{p}"] and len(variants(p, s)) > 1]


# ------------------------------------------------------------------------------------- days


def _avg(d: dict, key: str) -> float | None:
    seconds = d.get(f"{key}_s") or 0
    return round(d[f"{key}_sum"] / seconds, 2) if seconds else None


def day_values(d: dict, limit: float = DEFAULT_LIMIT) -> dict:
    """The day log record as values. The record holds sums over the runs of that day:
    total_s, normal_s / lowered_s / boost_s (seconds per kind of target), kwh, cost (€),
    outside_sum / outside_s, inside_sum / inside_s, inside_normal_sum / inside_normal_s (inside while
    the target was normal), water_calc_sum / water_calc_s (the water temperature Home Heating calculates,
    while heating), water_hp_sum / water_hp_s (the heat pump's water target, while running), priced_s
    (seconds with a price from the price sensor), starts (compressor starts), returns (inside temperature when a work or away
    period ended), settings (snapshot), experiment ({"param", "run", "label", "set"})."""
    outside = _avg(d, "outside")
    return {
        "date": d["date"],
        "hours": round((d.get("total_s") or 0) / 3600, 1),
        "outside_avg": outside,
        "degree_days": None if outside is None else round(max(limit - outside, 0.0), 2),
        "inside_avg": _avg(d, "inside"),
        "inside_normal_avg": _avg(d, "inside_normal"),
        "inside_at_return": min(d["returns"]) if d.get("returns") else None,
        "kwh": round(d.get("kwh") or 0.0, 3),
        "cost": round(d.get("cost") or 0.0, 3),
        "starts": d.get("starts", 0),
        "short_cycles": d.get("short_cycles", 0),
        "run_h": round((d.get("run_s") or 0) / 3600, 2),
        "avg_run_min": round((d.get("run_s") or 0) / 60 / d["starts"]) if d.get("starts") else None,
        "normal_h": round((d.get("normal_s") or 0) / 3600, 2),
        "lowered_h": round((d.get("lowered_s") or 0) / 3600, 2),
        "boost_h": round((d.get("boost_s") or 0) / 3600, 2),
        "export_kwh": round(d.get("export_kwh") or 0.0, 3),
        "export_cost": round(d.get("export_cost") or 0.0, 3),
        "solar_limited_h": round((d.get("solar_limited_s") or 0) / 3600, 2),
        "water_calc_avg": _avg(d, "water_calc"),
        "water_hp_avg": _avg(d, "water_hp"),
        "boiler_room_kwh": round(d.get("boiler_room_kwh") or 0.0, 2),
        "boiler_cv_kwh": round(d.get("boiler_cv_kwh") or 0.0, 2),
        "priced_share": round((d.get("priced_s") or 0) / d["total_s"], 2) if d.get("total_s") else None,
    }


def comfort(d: dict, s: dict) -> bool | None:
    """Warm on time: None without an inside temperature."""
    v = day_values(d)
    normal = (d.get("settings") or {}).get("smart_normal_temp", s["smart_normal_temp"])
    least = normal - s["learn_comfort_margin"]
    checks = [x >= least for x in d.get("returns") or []]
    if v["inside_normal_avg"] is not None:
        checks.append(v["inside_normal_avg"] >= least)
    return all(checks) if checks else None


def calm(d: dict, s: dict) -> bool:
    """No cycling problem: at most learn_max_starts compressor starts and no short cycles."""
    return d.get("starts", 0) <= s["learn_max_starts"] and not d.get("short_cycles")


def start_costs(d: dict, s: dict) -> float:
    """Every start costs learn_start_cost, a short cycle twice."""
    return (d.get("starts", 0) + d.get("short_cycles", 0)) * s["learn_start_cost"]


def useful(d: dict, param: str, limit: float = DEFAULT_LIMIT) -> bool:
    """Whether a day of an experiment can be compared."""
    exp = d.get("experiment") or {}
    v = day_values(d, limit)
    if exp.get("param") != param or exp.get("stopped") or not exp.get("whole_day"):
        return False
    if (d.get("total_s") or 0) < MIN_COVERAGE_S or (v["degree_days"] or 0) < MIN_DEGREE_DAYS:
        return False
    if param in ("level", "change") and (d.get("lowered_s") or 0) < MIN_LOWERED_S:
        return False
    return True


# ------------------------------------------------------------------------------------- score


def score(param: str, run: str, days: list[dict], s: dict, limit: float = DEFAULT_LIMIT) -> dict:
    """Results of one experiment run: per variant the useful days, cost and kWh per degree day,
    comfort and compressor starts, and the best variant."""
    vs = variants(param, s)
    labels = {v["label"]: v for v in vs}
    rows = {}
    for d in days:
        exp = d.get("experiment") or {}
        if exp.get("param") != param or exp.get("run") != run:
            continue
        row = rows.setdefault(exp["label"], {"label": exp["label"], "days": 0, "useful_days": 0, "kwh": 0.0,
                                             "cost": 0.0, "degree_days": 0.0, "starts": 0, "comfort_days": 0,
                                             "comfort_known": 0, "short": 0, "calm_days": 0, "penalty": 0.0,
                                             "set": exp.get("set", {})})
        row["days"] += 1
        if not useful(d, param, limit):
            continue
        v = day_values(d, limit)
        row["useful_days"] += 1
        row["kwh"] += v["kwh"]
        row["cost"] += v["cost"]
        row["degree_days"] += v["degree_days"]
        row["starts"] += v["starts"]
        row["short"] += v["short_cycles"]
        row["calm_days"] += 1 if calm(d, s) else 0
        row["penalty"] += start_costs(d, s)
        ok = comfort(d, s)
        if ok is not None:
            row["comfort_known"] += 1
            row["comfort_days"] += 1 if ok else 0
    result = []
    for label, row in rows.items():
        dd = row["degree_days"]
        n = row["useful_days"]
        result.append({
            "label": label,
            "current": labels[label]["current"] if label in labels else False,
            "set": row["set"],
            "days": row["days"],
            "useful_days": n,
            "kwh_per_degree_day": round(row["kwh"] / dd, 3) if dd else None,
            "cost_per_degree_day": round(row["cost"] / dd, 4) if dd else None,
            "comfort": round(row["comfort_days"] / row["comfort_known"], 2) if row["comfort_known"] else None,
            "starts_per_day": round(row["starts"] / n, 1) if n else None,
            "short_per_day": round(row["short"] / n, 1) if n else None,
            "calm": round(row["calm_days"] / n, 2) if n else None,
            # the score: electricity plus the cost of the starts, per degree day
            "score_per_degree_day": round((row["cost"] + row["penalty"]) / dd, 4) if dd else None,
        })
    order = [v["label"] for v in vs]
    result.sort(key=lambda r: order.index(r["label"]) if r["label"] in order else len(order))
    best, reason = choose(result, s)
    return {"param": param, "title": TITLES[param], "run": run, "variants": result, "best": best, "reason": reason}


def choose(rows: list[dict], s: dict) -> tuple[str | None, str]:
    """The best variant: the lowest score per degree day (electricity + starts), warm on time and calm,
    at least MIN_GAIN lower than now."""
    enough = [r for r in rows if r["useful_days"] >= s["learn_days"] and r["score_per_degree_day"] is not None]
    warm = [r for r in enough if r["comfort"] is not None and r["comfort"] >= MIN_COMFORT]
    good = [r for r in warm if r["calm"] >= MIN_CALM]
    current = next((r for r in rows if r["current"]), None)
    if current is None or current not in enough:
        return None, "not enough useful days with the current setting yet"
    if not any(r["comfort"] is not None for r in enough):
        return None, "no inside temperature: comfort unknown, nothing chosen"
    if not warm:
        return None, "no variant was warm on time often enough"
    if not good:
        return None, "every variant that was warm enough cycled too often"
    cheapest = min(good, key=lambda r: r["score_per_degree_day"])
    if current not in warm:
        return cheapest["label"], "the current setting was not warm on time often enough"
    if current not in good:
        return cheapest["label"], "the current setting cycled too often"
    if cheapest is current:
        return current["label"], "the current setting is the cheapest"
    gain = 1 - cheapest["score_per_degree_day"] / current["score_per_degree_day"]
    if gain < MIN_GAIN:
        return current["label"], f"{cheapest['label']} only {gain:.0%} cheaper: keep the current setting"
    return cheapest["label"], f"{gain:.0%} cheaper than the current setting (electricity and starts)"


# ------------------------------------------------------------------------------------- plan


def _days_between(a: str, b: str) -> int:
    return (date_cls.fromisoformat(b) - date_cls.fromisoformat(a)).days


def plan_day(state: dict, days: list[dict], s: dict, today: str, limit: float = DEFAULT_LIMIT) -> tuple[dict, dict | None, dict | None]:
    """The variant for today. Returns (new state, assignment or None, finished experiment result or None).

    state: {"param": running experiment, "run": its start date}.
    """
    items = enabled(s)
    if not items:
        return state, None, None
    finished = None
    param, run = state.get("param"), state.get("run")
    if param not in items:
        param, run = items[0], today
    else:
        done = _done(days, param, run, today)
        counts = _counts(param, done, s, limit)
        if all(n >= s["learn_days"] for n in counts.values()) or _days_between(run, today) >= s["learn_max_days"]:
            finished = score(param, run, days, s, limit)
            param = items[(items.index(param) + 1) % len(items)]
            run = today
    done = _done(days, param, run, today)
    counts = _counts(param, done, s, limit)
    assigned = {v["label"]: sum(1 for d in done if d["experiment"]["label"] == v["label"]) for v in variants(param, s)}
    last = done[-1]["experiment"]["label"] if done else None
    vs = variants(param, s)
    # fewest useful days; then fewest days at all; then not yesterday's
    chosen = min(vs, key=lambda v: (counts[v["label"]], assigned[v["label"]], v["label"] == last, vs.index(v)))
    assignment = {"param": param, "run": run, "label": chosen["label"], "set": chosen["set"]}
    return {"param": param, "run": run}, assignment, finished


def _done(days: list[dict], param: str, run: str, today: str) -> list[dict]:
    """The earlier days of an experiment run."""
    return [d for d in days if (d.get("experiment") or {}).get("param") == param
            and d["experiment"].get("run") == run and d["date"] < today]


def _counts(param: str, done: list[dict], s: dict, limit: float) -> dict[str, int]:
    counts = {v["label"]: 0 for v in variants(param, s)}
    for d in done:
        label = d["experiment"]["label"]
        if label in counts and useful(d, param, limit):
            counts[label] += 1
    return counts


# ------------------------------------------------------------------------------------- export

COLUMNS = ["date", "hours", "outside_avg", "degree_days", "inside_avg", "inside_normal_avg", "inside_at_return",
           "kwh", "cost", "starts", "short_cycles", "run_h", "avg_run_min", "normal_h", "lowered_h", "boost_h", "export_kwh", "export_cost", "solar_limited_h",
           "water_calc_avg", "water_hp_avg", "priced_share", "boiler_room_kwh", "boiler_cv_kwh"]


def to_csv(days: list[dict], s: dict, limit: float = DEFAULT_LIMIT) -> str:
    """One line per day: the values, the experiment and the settings that were used."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([*COLUMNS, "experiment", "variant", "useful", "warm_on_time", "calm", *SNAPSHOT])
    for d in sorted(days, key=lambda d: d["date"]):
        v = day_values(d, limit)
        exp = d.get("experiment") or {}
        ok = comfort(d, s)
        w.writerow([*(v[c] for c in COLUMNS), exp.get("param", ""), exp.get("label", ""),
                    useful(d, exp.get("param", ""), limit) if exp else "", "" if ok is None else ok, calm(d, s),
                    *((d.get("settings") or {}).get(k, "") for k in SNAPSHOT)])
    return out.getvalue()
