"""All settings, in one place.

The sidebar page is built from SECTIONS, so a new setting only needs to be added here.
Defaults are the values of the Node-RED flows this integration replaces.
No Home Assistant imports: the algorithm tests use the defaults directly.
"""

from __future__ import annotations

import re
from copy import deepcopy

TEMP = ["sensor", "input_number", "number"]
NUMBER_OUT = ["number", "input_number", "climate", "water_heater"]

# Field types: bool, number, text, time, select, weekday, entity (one), entities (master + backups),
# entity_list (several, no order),
# table (rows of outside / water)
SECTIONS = [
    {
        "id": "general",
        "title": "General",
        "help": "Nothing is switched or written until 'Write to devices' is on: compare the decisions with "
        "your current setup first.",
        "fields": [
            {"key": "outputs_enabled", "type": "bool", "default": False, "label": "Write to devices",
             "help": "Off: only calculate and show what would be done (dry run)."},
            {"key": "update_interval", "type": "number", "default": 60, "min": 10, "max": 600, "step": 10,
             "unit": "s", "label": "Update every"},
        ],
    },
    {
        "id": "inputs",
        "title": "Inputs",
        "help": "Per input one or more entities. The first is the master; when it is unavailable the next one "
        "takes over. The watchdog reports unavailable, stale and deviating sensors.",
        "fields": [
            {"key": "in_outside_temp", "type": "entities", "domains": TEMP, "label": "Outside temperature",
             "default": ["sensor.sparrow_p60_heat_pump_outside_temperature"]},
            {"key": "weather_entity", "type": "entity", "domains": ["weather"], "label": "Outside temperature forecast",
             "default": "weather.forecast_home",
             "help": "Weather entity with an hourly forecast (Met.no: weather.forecast_home). Only used when the "
             "outside temperature is set to Forecast on the Heat pump tab: by default the average of 3 to 5 hours "
             "ahead, for the heating curve, the simple day schedule and cooling."},
            {"key": "weather_temperature_sensors", "type": "entity_list", "domains": ["weather"], "default": [],
             "label": "Temperature sensors from weather entities",
             "help": "Creates a separate sensor with the current temperature of each weather entity (e.g. Met.no). "
             "The name of each created sensor is shown next to it after saving. Add that sensor to Outside "
             "temperature as a backup; it goes unavailable when the weather entity stops delivering."},
            {"key": "in_inside_temp", "type": "entities", "domains": TEMP, "label": "Inside temperature",
             "default": []},
            {"key": "in_water_target_temp", "type": "entities", "domains": TEMP, "label": "Heat pump water target temperature",
             "default": ["sensor.sparrow_p60_heat_pump_water_target_temperature"]},
            {"key": "in_heat_pump_power", "type": "entities", "domains": ["sensor"], "label": "Heat pump power (W)",
             "default": ["sensor.sparrow_p60_heat_pump"]},
            {"key": "in_cop", "type": "entities", "domains": ["sensor"], "label": "Heat pump COP",
             "default": ["sensor.heatpump_cop_not_below_0"]},
            {"key": "in_boiler_temp", "type": "entities", "domains": TEMP, "label": "Boiler temperature",
             "default": ["sensor.thermostat_heatexchanger_w_offset"]},
            {"key": "in_cv_temp", "type": "entities", "domains": TEMP, "label": "CV water temperature",
             "default": ["sensor.diyless_thermostat_1_ch_return_temperature"]},
            {"key": "in_solar_next_hour", "type": "entities", "domains": ["sensor"], "label": "Expected solar power next hour (W)",
             "default": ["sensor.power_production_next_hour"]},
            {"key": "in_solar_remaining_today", "type": "entities", "domains": ["sensor"],
             "label": "Expected solar energy rest of today (kWh)", "default": [],
             "help": "For heating the boiler on the cheapest prices. Empty: always plan the cheapest hours."},
            {"key": "in_holiday", "type": "entities", "domains": ["input_boolean", "binary_sensor", "switch"],
             "label": "On holiday", "default": ["input_boolean.onholiday"]},
            {"key": "input_max_age_minutes", "type": "number", "default": 0, "min": 0, "max": 1440, "step": 5,
             "unit": "min", "label": "Sensor stale after",
             "help": "A sensor that did not report for this long counts as unavailable. 0: no check "
             "(sensors that only report on change look stale)."},
            {"key": "input_max_deviation", "type": "number", "default": 2.0, "min": 0, "max": 20, "step": 0.5,
             "unit": "°C", "label": "Max deviation from the master",
             "help": "Warn when a backup temperature differs more from the master. 0: no check."},
        ],
    },
    {
        "id": "heat_pump",
        "title": "Heat pump feedforward",
        "fields": [
            {"key": "hp_enabled", "type": "bool", "default": False, "label": "Control the heat pump"},
            {"key": "outside_source", "type": "select", "options": ["Current", "Forecast"], "default": "Current",
             "label": "Outside temperature"},
            {"key": "forecast_lead_time", "type": "number", "default": 3, "min": 0, "max": 24, "step": 0.5, "unit": "h",
             "label": "Forecast lead time"},
            {"key": "forecast_window", "type": "number", "default": 2, "min": 0, "max": 12, "step": 0.5, "unit": "h",
             "label": "Forecast average window"},
            {"key": "forecast_weight", "type": "number", "default": 100, "min": 0, "max": 100, "step": 5, "unit": "%",
             "label": "Forecast weight", "help": "100 %: forecast only, 0 %: current temperature only."},
            {"key": "forecast_bias_correction", "type": "bool", "default": False,
             "label": "Correct the forecast with the measured temperature"},
            {"key": "forecast_max_age_hours", "type": "number", "default": 3, "min": 1, "max": 24, "step": 1, "unit": "h",
             "label": "Use the current temperature when the forecast is older than"},
            {"key": "curve_source", "type": "select", "options": ["Manual", "History"], "default": "Manual",
             "label": "Heating curve"},
            {"key": "history_inside_setpoint", "type": "select", "label": "Inside temperature for the history curve",
             "options": [14 + 0.5 * i for i in range(17)], "default": 20.0, "unit": "°C",
             "help": "Only with heating curve History: the learned curve for this inside temperature (History tab)."},
            {"key": "heating_table", "type": "table", "label": "Manual heating curve (lookup table)",
             "default": [{"outside": -20, "water": 50}, {"outside": -10, "water": 44}, {"outside": 0, "water": 38},
                         {"outside": 10, "water": 27}, {"outside": 20, "water": 18}],
             "help": "Water temperature per outside temperature, linear in between, the end value beyond the table."},
            {"key": "min_water_temp", "type": "number", "default": 15, "min": 10, "max": 45, "step": 0.5, "unit": "°C",
             "label": "Min water temperature"},
            {"key": "max_water_temp", "type": "number", "default": 55, "min": 25, "max": 65, "step": 0.5, "unit": "°C",
             "label": "Max water temperature"},
            {"key": "out_water_temp_entity", "type": "entity", "domains": NUMBER_OUT, "default": "",
             "label": "Write water temperature to", "help": "Empty: only calculate."},
            {"key": "out_min_change", "type": "number", "default": 0.5, "min": 0.1, "max": 5, "step": 0.1, "unit": "°C",
             "label": "Only write when it changes at least"},
            {"key": "out_heating_switch", "type": "entity", "domains": ["switch", "input_boolean"], "default": "",
             "label": "Heat pump on/off switch", "help": "On while heating or cooling, off when the simple schedule stops."},
            {"key": "out_mode_entity", "type": "entity", "domains": ["climate", "select", "input_select"], "default": "",
             "label": "Heat pump mode (heat / cool)", "help": "climate: hvac mode, select: the options below."},
            {"key": "mode_heat", "type": "text", "default": "heat", "label": "Mode option for heating"},
            {"key": "mode_cool", "type": "text", "default": "cool", "label": "Mode option for cooling"},
            {"key": "mode_off", "type": "text", "default": "off", "label": "Mode option for off"},
        ],
    },
    {
        "id": "simple",
        "title": "Simple day schedule",
        "help": (
            "In mild weather the heating curve would ask for a low water temperature all day long. Instead, the "
            "simple day schedule heats in one block per day.\n\n"
            "How it works:\n"
            "- It applies when the average outside temperature is at or above 'From average outside temperature'. "
            "Below that, the normal heating curve (Heat pump tab) is used.\n"
            "- The average is the measured average of the last 24 hours. With Outside temperature set to Forecast "
            "on the Heat pump tab, it is the average forecast of the next 'Average over the next' hours.\n"
            "- From 'Start heating at', the heat pump heats at 'Water temperature'.\n"
            "- It heats at least 'Heat at least' hours, also when it is already warm enough inside.\n"
            "- After that it keeps heating until the inside temperature reaches 'Stop at inside temperature'. Then "
            "it is off for the rest of the day, until the next start time.\n"
            "- How long it heats beyond the minimum is not fixed: it depends on how cold the house is.\n"
            "- Without an inside temperature it keeps heating; the watchdog warns about that.\n\n"
            "The Status tab shows mode 'Simple' and whether the heat pump is heating or off for today."
        ),
        "fields": [
            {"key": "simple_enabled", "type": "bool", "default": True, "label": "Simple day schedule in mild weather",
             "help": "Off: always the heating curve."},
            {"key": "simple_outside_temp", "type": "number", "default": 13.5, "min": -10, "max": 25, "step": 0.5,
             "unit": "°C", "label": "From average outside temperature",
             "help": "Your lookup table reaches 24 °C water at 13.3 °C outside: above that, the curve would ask "
             "for less than 24 °C."},
            {"key": "simple_forecast_hours", "type": "number", "default": 24, "min": 1, "max": 48, "step": 1, "unit": "h",
             "label": "Average over the next",
             "help": "Only with Outside temperature set to Forecast on the Heat pump tab."},
            {"key": "simple_start_time", "type": "time", "default": "00:00", "label": "Start heating at",
             "help": "Start of the heating day. Before this time the previous day still counts."},
            {"key": "simple_min_hours", "type": "number", "default": 2, "min": 0, "max": 12, "step": 0.5, "unit": "h",
             "label": "Heat at least",
             "help": "After the start time it heats at least this long, also when it is already warm enough inside. "
             "0: stop as soon as the inside temperature is reached."},
            {"key": "simple_stop_inside_temp", "type": "number", "default": 21, "min": 15, "max": 25, "step": 0.1,
             "unit": "°C", "label": "Stop at inside temperature",
             "help": "Off for the rest of the day once the inside temperature reaches this."},
            {"key": "simple_water_temp", "type": "number", "default": 24, "min": 18, "max": 35, "step": 0.5, "unit": "°C",
             "label": "Water temperature", "help": "While heating with the simple day schedule."},
        ],
    },
    {
        "id": "smart",
        "title": "Smart heating",
        "help": (
            "Smart heating chooses a target inside temperature; the heat pump feedforward turns it into the water "
            "temperature: the history curve for that inside temperature, or your lookup table shifted for it. "
            "In this order:\n"
            "- Away: an event in the calendar whose title contains the away word is running. The longer the away "
            "period, the lower the temperature. On the day you leave you are still home in the morning: until the "
            "leave time it stays at least the set temperature.\n"
            "- Work: an event whose title contains the work word: the work temperature.\n"
            "- Before the end of a work or away period the target rises gradually, at the rate the house warms "
            "up, so it is back at the normal temperature when you come home.\n"
            "- Boost: during the cheapest hours of the day or with enough expected solar power, or when the COP "
            "will be clearly lower in a few hours (colder forecast): heat the house up to the boost temperature now.\n"
            "- Otherwise the normal inside temperature. After a boost or away period the target goes back to it, "
            "so the water temperature goes down again.\n\n"
            "The water temperature changes gradually: raising at most 'Raise the water temperature at most' per "
            "hour, so the COP does not drop by a sudden jump, and lowering at most 'Lower the water temperature "
            "at most', so the compressor runs down instead of stopping and starting again.\n\n"
            "Days on which smart heating changed the target for more than 10 % of the day (work, boost) are left "
            "out of the history curves: their daily averages mix two situations.\n\n"
            "Presence question: every evening each person gets 'Will you be at home tomorrow?' via MQTT (for "
            "Node-RED / Signal) and/or a notify service. Answers: yes, work (away during working hours, home in "
            "the evening), no (1 day), or no and a number of days (e.g. 'no 3'), back via MQTT topic <base>/presence/answer {\"person\": \"Rick\", \"answer\": \"no 3\"} "
            "or the action home_heating.presence_answer. When everybody is away, the away period is added to the "
            "calendar; when everybody is away or at work, a work period for tomorrow's working hours. You can also add away events to the calendar yourself."
        ),
        "fields": [
            {"key": "smart_enabled", "type": "bool", "default": False, "label": "Smart heating"},
            {"key": "smart_normal_temp", "type": "number", "default": 20, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Normal inside temperature"},
            {"key": "table_inside_temp", "type": "number", "default": 20, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Your lookup table is for inside temperature",
             "help": "With the manual heating curve: the table is shifted for other targets, by (1 - slope of the "
             "table) °C water per °C inside."},
            {"key": "water_ramp_per_hour", "type": "number", "default": 2, "min": 0, "max": 20, "step": 0.5, "unit": "°C/h",
             "label": "Raise the water temperature at most",
             "help": "Per hour, so the COP does not drop by a jump. 0: no limit."},
            {"key": "water_lower_per_hour", "type": "number", "default": 1, "min": 0, "max": 20, "step": 0.5,
             "unit": "°C/h", "label": "Lower the water temperature at most",
             "help": "Per hour: the compressor runs down instead of stopping and starting again. 0: immediately. "
             "Switching off, and between heating and cooling, is always immediate."},
            {"key": "warmup_per_hour", "type": "number", "default": 0.5, "min": 0, "max": 5, "step": 0.1,
             "unit": "°C/h", "label": "The house warms up about",
             "help": "Before the end of a work or away period the target rises at this rate, so it is back at the "
             "normal temperature when you come home. 0: back to normal only at the end."},
            {"key": "boost_temp", "type": "number", "default": 22, "min": 18, "max": 24, "step": 0.5, "unit": "°C",
             "label": "Boost inside temperature"},
            {"key": "boost_price_enabled", "type": "bool", "default": True, "label": "Boost during the cheapest hours",
             "help": "Uses the price sensor of the Boiler tab."},
            {"key": "boost_price_hours", "type": "number", "default": 3, "min": 0.25, "max": 12, "step": 0.25, "unit": "h",
             "label": "Cheapest hours per day"},
            {"key": "boost_solar_enabled", "type": "bool", "default": True, "label": "Boost with solar power"},
            {"key": "boost_solar_threshold", "type": "number", "default": 2500, "min": 0, "max": 20000, "step": 100,
             "unit": "W", "label": "Expected solar power next hour above"},
            {"key": "boost_cop_enabled", "type": "bool", "default": True, "label": "Boost before the COP drops",
             "help": "Needs the learned curves (History) and the outside temperature forecast."},
            {"key": "boost_cop_hours", "type": "number", "default": 6, "min": 1, "max": 24, "step": 1, "unit": "h",
             "label": "Look ahead"},
            {"key": "boost_cop_drop", "type": "number", "default": 0.4, "min": 0.1, "max": 3, "step": 0.05,
             "label": "When the COP will be lower by at least"},
            {"key": "away_calendar", "type": "entity", "domains": ["calendar"], "default": "",
             "label": "Away calendar",
             "help": "Create a Local Calendar once (Settings → Devices & services → Add integration → Local "
             "Calendar), e.g. 'Home Heating', and choose it here."},
            {"key": "away_word", "type": "text", "default": "Away", "label": "Away events contain"},
            {"key": "work_word", "type": "text", "default": "Work", "label": "Work events contain"},
            {"key": "work_temp", "type": "number", "default": 18, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Work temperature", "help": "While everybody is away for work."},
            {"key": "work_leave_time", "type": "time", "default": "08:00", "label": "Work: away from",
             "help": "For the work period added from the answers."},
            {"key": "work_back_time", "type": "time", "default": "17:00", "label": "Work: home at"},
            {"key": "away_short_temp", "type": "number", "default": 18, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away temperature (short)",
             "help": "Away for less than the 'medium' number of days, e.g. one night."},
            {"key": "away_mid_days", "type": "number", "default": 3, "min": 1, "max": 60, "step": 1, "unit": "days",
             "label": "Medium away from"},
            {"key": "away_mid_temp", "type": "number", "default": 16, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away temperature (medium)"},
            {"key": "away_long_days", "type": "number", "default": 14, "min": 2, "max": 120, "step": 1, "unit": "days",
             "label": "Long away from"},
            {"key": "away_long_temp", "type": "number", "default": 14, "min": 8, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away temperature (long)"},
            {"key": "leave_min_enabled", "type": "bool", "default": True, "label": "Warm in the morning of the day you leave"},
            {"key": "leave_min_temp", "type": "number", "default": 19, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Leaving day: at least"},
            {"key": "leave_time", "type": "time", "default": "09:00", "label": "Leaving day: until",
             "help": "On the first day of an away period you are still home in the morning: until this time the "
             "temperature stays at least the value above, then the away temperature."},
            {"key": "presence_enabled", "type": "bool", "default": False, "label": "Ask every evening who is home tomorrow"},
            {"key": "presence_people", "type": "text", "default": "", "label": "People",
             "help": "Names, comma separated. The number of names is the number of people that is asked."},
            {"key": "presence_time", "type": "time", "default": "20:00", "label": "Ask at"},
            {"key": "presence_question", "type": "text", "label": "Question",
             "default": "{person}, will you be at home tomorrow? Answer yes, work, no, or no and a number of days (no 3)."},
            {"key": "presence_mqtt", "type": "bool", "default": True, "label": "Send the question on MQTT",
             "help": "Topic <base>/presence/question with {person, question, date}; Node-RED sends it via Signal."},
            {"key": "presence_notify_service", "type": "text", "default": "", "label": "Send the question with",
             "help": "A notify action, e.g. notify.signal. Empty: not used."},
        ],
    },
    {
        "id": "cooling",
        "title": "Cooling",
        "fields": [
            {"key": "cooling_enabled", "type": "bool", "default": False, "label": "Cooling mode"},
            {"key": "cooling_from_outside", "type": "number", "default": 24, "min": 18, "max": 35, "step": 0.5,
             "unit": "°C", "label": "Cool when the outside temperature will be above"},
            {"key": "cooling_hysteresis", "type": "number", "default": 2, "min": 0, "max": 10, "step": 0.5, "unit": "°C",
             "label": "Stop cooling below that minus"},
            {"key": "cooling_forecast_hours", "type": "number", "default": 12, "min": 1, "max": 48, "step": 1, "unit": "h",
             "label": "Look ahead (with forecast)"},
            {"key": "cooling_table", "type": "table", "label": "Cooling curve",
             "default": [{"outside": 22, "water": 19}, {"outside": 40, "water": 22}]},
            {"key": "cooling_min_water", "type": "number", "default": 19, "min": 15, "max": 25, "step": 0.5, "unit": "°C",
             "label": "Min cooling water temperature"},
        ],
    },
    {
        "id": "ventilation",
        "title": "Ventilation",
        "fields": [
            {"key": "vent_enabled", "type": "bool", "default": False, "label": "Ventilation boost"},
            {"key": "vent_entity", "type": "entity", "domains": ["fan", "select", "input_select", "switch", "input_boolean"],
             "default": "", "label": "Ventilation"},
            {"key": "vent_boost_value", "type": "text", "default": "100", "label": "Boost value",
             "help": "fan: percentage, select: option, switch: ignored (on)."},
            {"key": "vent_normal_value", "type": "text", "default": "", "label": "Normal value",
             "help": "After the boost. Empty for a fan: back to the percentage before the boost."},
            {"key": "vent_min_outside", "type": "number", "default": 10, "min": 0, "max": 25, "step": 0.5, "unit": "°C",
             "label": "Outside above"},
            {"key": "vent_min_inside", "type": "number", "default": 22, "min": 15, "max": 30, "step": 0.5, "unit": "°C",
             "label": "Inside above"},
            {"key": "vent_hysteresis", "type": "number", "default": 0.5, "min": 0, "max": 3, "step": 0.1, "unit": "°C",
             "label": "Hysteresis"},
        ],
    },
    {
        "id": "boiler",
        "title": "Boiler",
        "fields": [
            {"key": "boiler_enabled", "type": "bool", "default": False, "label": "Control the boiler"},
            {"key": "use_instant", "type": "bool", "default": False, "label": "Use doorstroomboiler"},
            {"key": "element_switch", "type": "entity", "domains": ["switch"], "default": "switch.sonoff_10023c6bdb",
             "label": "Boiler element"},
            {"key": "instant_switch", "type": "entity", "domains": ["switch"], "default": "switch.sonoff_1002736ed7",
             "label": "Doorstroomboiler"},
            {"key": "valve_entity", "type": "entity", "domains": ["climate"], "default": "climate.heatexchanger_valve_thermostat",
             "label": "Heat exchanger valve"},
            {"key": "solar_threshold", "type": "number", "default": 3000, "min": 0, "max": 20000, "step": 100, "unit": "W",
             "label": "Heat on solar from"},
            {"key": "max_temp", "type": "number", "default": 60, "min": 40, "max": 80, "step": 1, "unit": "°C",
             "label": "Max boiler temperature"},
            {"key": "restart_hysteresis", "type": "number", "default": 5, "min": 0, "max": 20, "step": 0.5, "unit": "°C",
             "label": "Restart below the target minus"},
            {"key": "instant_below", "type": "number", "default": 38, "min": 20, "max": 60, "step": 1, "unit": "°C",
             "label": "Doorstroomboiler on below"},
            {"key": "valve_open", "type": "number", "default": 35, "min": 5, "max": 80, "step": 1, "unit": "°C",
             "label": "Valve set point open"},
            {"key": "valve_closed", "type": "number", "default": 7, "min": 5, "max": 80, "step": 1, "unit": "°C",
             "label": "Valve set point closed"},
            {"key": "legionella_enabled", "type": "bool", "default": True, "label": "Weekly legionella run"},
            {"key": "legionella_weekday", "type": "weekday", "default": "sun", "label": "Legionella day"},
            {"key": "legionella_time", "type": "time", "default": "11:00", "label": "Legionella time"},
            {"key": "legionella_temp", "type": "number", "default": 60, "min": 55, "max": 80, "step": 1, "unit": "°C",
             "label": "Legionella temperature"},
            {"key": "price_enabled", "type": "bool", "default": False, "label": "Heat on the cheapest prices without enough solar"},
            {"key": "price_entity", "type": "entity", "domains": ["sensor"], "label": "Price sensor",
             "default": "sensor.zonneplan_current_quarter_hourly_electricity_tariff"},
            {"key": "price_attribute", "type": "text", "default": "forecast", "label": "Attribute with the price list"},
            {"key": "price_time_key", "type": "text", "default": "start_date", "label": "Start time key"},
            {"key": "price_value_key", "type": "text", "default": "price_tax_included.amount", "label": "Price key",
             "help": "Dots for nested values."},
            {"key": "price_factor", "type": "number", "default": 10000000, "min": 0.0001, "max": 1e12, "step": "any",
             "label": "Divide the price by", "help": "To get € per kWh. Zonneplan: 10000000."},
            {"key": "price_hours", "type": "number", "default": 2, "min": 0.25, "max": 12, "step": 0.25, "unit": "h",
             "label": "Cheapest hours per day"},
            {"key": "price_plan_time", "type": "time", "default": "00:05", "label": "Plan the day at"},
            {"key": "price_deadline", "type": "time", "default": "17:00", "label": "Warm before"},
            {"key": "price_target_temp", "type": "number", "default": 55, "min": 40, "max": 80, "step": 1, "unit": "°C",
             "label": "Heat up to"},
            {"key": "price_min_solar_kwh", "type": "number", "default": 5, "min": 0, "max": 100, "step": 0.5, "unit": "kWh",
             "label": "Enough solar from"},
        ],
    },
    {
        "id": "history",
        "title": "History",
        "help": (
            "Learns from your own heat pump how it actually runs at each outside temperature. Once a day, and at "
            "start-up, it reads all history of the master sensors of four inputs: outside temperature, heat pump "
            "water target temperature, heat pump power and COP.\n\n"
            "How a day is calculated:\n"
            "- Per day the time-weighted average of each value: a value counts for as long as it was the current one.\n"
            "- COP readings of 0 (heat pump off) are left out of the COP average.\n"
            "- Recent days come from the exact recorded history (as long as the recorder keeps it, default 10 days). "
            "Older days come from the hourly long-term statistics, which are kept forever; only sensors with a "
            "state class have those.\n"
            "- A day only counts when the data covers enough of it, and when the heat pump was used: at least "
            "'Day used from' of energy, and power above 'Heat pump running above' at some point. Today never counts.\n\n"
            "Result, in the graphs above:\n"
            "- A curve of the water temperature against the outside temperature: a third degree polynomial when "
            "there is enough data (at least 10 days over 6 °C outside), else a straight line. Beyond the outside "
            "temperatures in the data it continues as a straight line.\n"
            "- A curve per inside temperature, 14 to 22 °C in steps of 0.5. How much warmer the water must be per "
            "°C warmer inside is learned from days with different inside temperatures (needs the inside "
            "temperature input, at least 20 days and some variation). Until then it is estimated from the heat "
            "loss: (1 - slope of the curve) °C water per °C inside.\n"
            "- The COP per outside temperature for each inside temperature: warmer water lowers the COP. Learned "
            "from the days as well, estimated at 2.5 % per °C until there is enough data.\n"
            "- The History heating curve (Heat pump tab) uses the curve of the chosen inside temperature.\n\n"
            "Self-learning: every day adds to the history and the curves follow. With the inside temperature it "
            "corrects itself: when the curve for 20 °C actually gives 21 °C inside, those days show it, and the "
            "curve for 20 °C comes out lower. Without an inside temperature it only knows which water temperature "
            "was used, not what it gave, and with the History heating curve it then mostly confirms itself. All "
            "days count equally, so a correction takes a while.\n\n"
            "Yearly cost (estimate): the heat delivered per day (power × COP) against the outside temperature gives "
            "the heat loss of the house and the outside temperature where heating stops. One °C warmer inside moves "
            "that limit up by one °C. Electricity = heat / COP for that inside temperature, over a typical year "
            "around the average outside temperature below. Space heating only, not hot water. Rough while there "
            "is little data.\n\n"
            "Use 'Recalculate history' on the Status tab to run it now, for example after changing these settings."
        ),
        "fields": [
            {"key": "history_time", "type": "time", "default": "00:05", "label": "Recalculate daily at",
             "help": "Once a day at this time, and at every start-up."},
            {"key": "min_run_power", "type": "number", "default": 50, "min": 0, "max": 2000, "step": 10, "unit": "W",
             "label": "Heat pump running above",
             "help": "Power above this means the heat pump is running: for the 'used' check and the running hours."},
            {"key": "min_day_energy", "type": "number", "default": 0.5, "min": 0, "max": 50, "step": 0.1, "unit": "kWh",
             "label": "Day used from", "help": "A day with less heat pump energy is left out."},
            {"key": "min_day_coverage", "type": "number", "default": 0.9, "min": 0.5, "max": 1, "step": 0.05,
             "label": "Data needed per day (fraction)",
             "help": "Part of the day the outside temperature and power must have data. 0.9 = 21.6 hours."},
            {"key": "energy_price", "type": "number", "default": 0.30, "min": 0, "max": 2, "step": 0.01, "unit": "€/kWh",
             "label": "Electricity price for the yearly cost", "help": "Only for the yearly cost graph above."},
            {"key": "climate_mean_temp", "type": "number", "default": 10.5, "min": 0, "max": 20, "step": 0.5,
             "unit": "°C", "label": "Average outside temperature of a year",
             "help": "For the yearly cost: the Netherlands (De Bilt) 10.5 °C. Used at the next recalculation."},
        ],
    },
    {
        "id": "watchdog",
        "title": "Watchdog & MQTT",
        "help": "Problems are sent to MQTT (and as a Home Assistant event) so Node-RED can forward them to "
        "Telegram or Signal.",
        "fields": [
            {"key": "mqtt_enabled", "type": "bool", "default": True, "label": "Publish to MQTT"},
            {"key": "mqtt_base_topic", "type": "text", "default": "home_heating", "label": "MQTT base topic"},
            {"key": "alert_repeat_hours", "type": "number", "default": 24, "min": 0, "max": 168, "step": 1, "unit": "h",
             "label": "Repeat an alert every", "help": "While the problem stays. 0: only when it changes."},
            {"key": "output_verify_minutes", "type": "number", "default": 2, "min": 1, "max": 30, "step": 1, "unit": "min",
             "label": "A device must follow a command within"},
            {"key": "boiler_heating_check_minutes", "type": "number", "default": 120, "min": 0, "max": 600, "step": 10,
             "unit": "min", "label": "Element on without temperature rise for",
             "help": "0: no check."},
            {"key": "boiler_min_rise", "type": "number", "default": 1, "min": 0.1, "max": 10, "step": 0.1, "unit": "°C",
             "label": "Minimum rise in that time"},
        ],
    },
]

FIELDS = {f["key"]: f for section in SECTIONS for f in section["fields"]}
DEFAULTS = {key: f["default"] for key, f in FIELDS.items()}


def defaults() -> dict:
    return deepcopy(DEFAULTS)


def entity_list(value) -> list[str]:
    """A list of entity ids. Text is split on commas and spaces; anything that is not an entity id
    (domain.name) is dropped, also single characters of a text that was stored as a list by mistake."""
    if isinstance(value, str):
        value = re.split(r"[,\s]+", value)
    result = []
    for item in value or []:
        item = str(item).strip()
        if re.fullmatch(r"[a-z_]+\.[\w]+", item) and item not in result:
            result.append(item)
    return result


def merged(options: dict | None) -> dict:
    """Stored options on top of the defaults (new settings get their default)."""
    result = defaults()
    for key, value in (options or {}).items():
        if key in FIELDS:
            result[key] = entity_list(value) if FIELDS[key]["type"] in ("entities", "entity_list") else value
    return result


def _time(value) -> str:
    hour, minute = (int(p) for p in str(value).split(":")[:2])
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"invalid time {value}")
    return f"{hour:02d}:{minute:02d}"


def validate(raw: dict) -> dict:
    """Check and convert settings from the sidebar page. Raises ValueError with the setting's label."""
    result = {}
    for key, value in raw.items():
        f = FIELDS.get(key)
        if f is None:
            continue  # unknown settings are dropped
        try:
            t = f["type"]
            if t == "bool":
                value = bool(value)
            elif t == "number":
                value = float(value)
                if "min" in f and value < f["min"] or "max" in f and value > f["max"]:
                    raise ValueError(f"must be between {f['min']:g} and {f['max']:g}")
                value = int(value) if value.is_integer() and isinstance(f["default"], int) else value
            elif t in ("text", "entity"):
                value = str(value or "").strip()
            elif t == "time":
                value = _time(value)
            elif t == "select":
                if isinstance(f["options"][0], (int, float)):
                    value = float(value)  # numeric options, e.g. 20.5
                if value not in f["options"]:
                    raise ValueError(f"must be one of {', '.join(str(o) for o in f['options'])}")
            elif t == "weekday":
                if value not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
                    raise ValueError("invalid weekday")
            elif t in ("entities", "entity_list"):
                value = entity_list(value)
            elif t == "table":
                rows = [{"outside": float(r["outside"]), "water": float(r["water"])} for r in value or []]
                if t == "table" and len(rows) < 2:
                    raise ValueError("needs at least 2 points")
                value = sorted(rows, key=lambda r: r["outside"])
        except (TypeError, ValueError, KeyError) as err:
            raise ValueError(f"{f['label']}: {err}") from err
        result[key] = value
    return result
