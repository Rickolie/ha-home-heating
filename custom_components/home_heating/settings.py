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

# Each section is a card; sections with the same "tab" are shown on one tab of the sidebar page.
# Field types: bool, number, text, secret (never sent back to the page), time, select, weekday,
# entity (one), entities (master + backups), entity_list (several, no order), table (rows of outside / water).
# "requires": the key of a checkbox; the field only works (and is greyed out otherwise) while it is on.
SECTIONS = [
    {
        "id": "general",
        "tab": "System",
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
        "tab": "Inputs",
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
            {"key": "in_return_price", "type": "entities", "domains": ["sensor", "input_number"],
             "label": "Return price (€/kWh)", "default": ["sensor.zonneplan_current_return_price"],
             "help": "What you get per exported kWh (Solar tab). Zonneplan: the return price sensor, not the "
             "electricity tariff: that one includes energy tax and VAT and can be positive while export costs money."},
            {"key": "in_grid_power", "type": "entities", "domains": ["sensor"], "label": "Grid power, P1 meter (W)",
             "default": ["sensor.p1_meter_power"]},
            {"key": "in_solar_power", "type": "entities", "domains": ["sensor"], "label": "Solar power (W)",
             "default": [], "help": "What the panels deliver now. Empty: the inverter is assumed to deliver its limit."},
            {"key": "in_battery_soc", "type": "entities", "domains": ["sensor", "input_number"],
             "label": "Home battery state of charge (%)", "default": ["sensor.marstek_m1_battery_state_of_charge"]},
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
        "tab": "Heat pump",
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
            {"key": "table_inside_temp", "type": "number", "default": 20, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "The lookup table is for inside temperature",
             "help": "With a target temperature (Target temperature tab) the table is shifted for other targets, "
             "by (1 - slope of the table) °C water per °C inside."},
            {"key": "curve_offset", "type": "number", "default": 0, "min": -5, "max": 5, "step": 0.5, "unit": "°C",
             "label": "Water temperature offset",
             "help": "Added to the heating curve (manual or history), not to the simple day schedule or cooling."},
            {"key": "water_max_change", "type": "number", "default": 1.0, "min": 0, "max": 10, "step": 0.1,
             "unit": "°C/h", "label": "Change the water temperature at most",
             "help": "Per hour, for the heating curve: a new forecast becomes a smooth ramp instead of a jump. "
             "Not while the target inside temperature changes: that is already a ramp over the change time. "
             "0: no limit."},
            {"key": "inside_correction_enabled", "type": "bool", "default": True,
             "label": "Correct on the inside temperature",
             "help": "A slow feedback on top of the heating curve: when it stays warmer inside than the target, the "
             "water slowly gets cooler, and the other way round. Only while the target is steady (not while it "
             "changes or during a boost). Needs the inside temperature."},
            {"key": "inside_correction_gain", "requires": "inside_correction_enabled", "type": "number",
             "default": 0.25, "min": 0.05, "max": 2, "step": 0.05, "unit": "°C/h per °C",
             "label": "Correction speed",
             "help": "°C water per hour, per °C difference inside. 0.25: 2 °C too warm lowers the water 0.5 °C an hour."},
            {"key": "inside_correction_max", "requires": "inside_correction_enabled", "type": "number", "default": 3,
             "min": 0.5, "max": 10, "step": 0.5, "unit": "°C", "label": "Correction at most"},
            {"key": "inside_correction_dead_band", "requires": "inside_correction_enabled", "type": "number",
             "default": 0.3, "min": 0, "max": 2, "step": 0.1, "unit": "°C", "label": "No correction within",
             "help": "Differences up to this much from the target are not corrected."},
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
        "tab": "Heat pump",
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
        "id": "cycling",
        "tab": "Heat pump",
        "title": "Compressor cycling",
        "help": "Starts and short runs per day, on the Status page and in the day log. Experiments also use them.",
        "fields": [
            {"key": "short_cycle_minutes", "type": "number", "default": 30, "min": 5, "max": 120, "step": 5,
             "unit": "min", "label": "A short cycle is a run shorter than"},
            {"key": "short_cycle_alert", "type": "number", "default": 3, "min": 0, "max": 50, "step": 1,
             "label": "Warn from short cycles per day", "help": "Watchdog warning. 0: no warning."},
        ],
    },
    {
        "id": "smart",
        "tab": "Target temperature",
        "title": "Target inside temperature",
        "help": (
            "Which inside temperature you want at each moment. The heat pump curve (Heat pump tab) turns it into "
            "a water temperature. The first that applies wins:\n"
            "- 1. Away: a calendar event with the away word is running → the away temperature.\n"
            "- 2. Work: a calendar event with the work word is running → the work temperature.\n"
            "- 3. Boost: electricity is cheap, there is solar power, or it gets colder soon → the boost temperature.\n"
            "- 4. Otherwise the normal temperature.\n\n"
            "This does not learn anything by itself: it follows your settings and the calendar. The Experiments "
            "tab can try other values for these settings.\n\n"
            "Change time: the target changes gradually, in a straight line over the change time: lowering after "
            "you leave, the start and end of a boost. Before you come home it starts the change time earlier, so "
            "the house is warm when you arrive. The water temperature follows, so the compressor runs down and up "
            "instead of stopping and starting.\n\n"
            "Days on which the target was changed for more than 10 % of the day are left out of the History "
            "curves: their daily averages mix two situations."
        ),
        "fields": [
            {"key": "smart_enabled", "type": "bool", "default": False, "label": "Use a target temperature",
             "help": "Off: always the inside temperature of the heat pump curve (Heat pump tab), no away, work or "
             "boost."},
            {"key": "smart_normal_temp", "requires": "smart_enabled", "type": "number", "default": 20, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Normal temperature"},
            {"key": "change_hours", "requires": "smart_enabled", "type": "number", "default": 3, "min": 0, "max": 12, "step": 0.5, "unit": "h",
             "label": "Change time",
             "help": "How long a change of the target takes: lowering after you leave, warming up before you come "
             "home, the start and end of a boost. 0: immediately."},
        ],
    },
    {
        "id": "away_temps",
        "tab": "Target temperature",
        "title": "1–2. Away and work temperatures",
        "help": "How warm the house is while nobody is home. The periods come from the calendar (card below).",
        "fields": [
            {"key": "work_temp", "type": "number", "default": 18, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Work temperature", "help": "While everybody is at work."},
            {"key": "away_short_temp", "type": "number", "default": 18, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away, short",
             "help": "Away for less than the 'medium' number of days, e.g. one night."},
            {"key": "away_mid_days", "type": "number", "default": 3, "min": 1, "max": 60, "step": 1, "unit": "days",
             "label": "Medium: away for at least"},
            {"key": "away_mid_temp", "type": "number", "default": 16, "min": 10, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away, medium"},
            {"key": "away_long_days", "type": "number", "default": 14, "min": 2, "max": 120, "step": 1, "unit": "days",
             "label": "Long: away for at least"},
            {"key": "away_long_temp", "type": "number", "default": 14, "min": 8, "max": 22, "step": 0.5, "unit": "°C",
             "label": "Away, long"},
            {"key": "leave_min_enabled", "type": "bool", "default": True, "label": "Keep it warm on the morning you leave"},
            {"key": "leave_min_temp", "requires": "leave_min_enabled", "type": "number", "default": 19, "min": 14, "max": 22, "step": 0.5, "unit": "°C",
             "label": "At least"},
            {"key": "leave_time", "requires": "leave_min_enabled", "type": "time", "default": "09:00", "label": "Until",
             "help": "On the first day of an away period you are still home in the morning: until this time at "
             "least the value above, then the away temperature."},
        ],
    },
    {
        "id": "boost",
        "tab": "Target temperature",
        "title": "3. Boost: store heat when it is cheap",
        "help": "Heat the house a little above normal when heat is cheap, so less is needed later.",
        "fields": [
            {"key": "boost_temp", "type": "number", "default": 22, "min": 18, "max": 24, "step": 0.5, "unit": "°C",
             "label": "Boost temperature"},
            {"key": "boost_max_outside", "type": "number", "default": 20, "min": 5, "max": 35, "step": 0.5, "unit": "°C",
             "label": "No boost from outside",
             "help": "At or above this outside temperature no boost at all (also not with solar power): the "
             "target stays at the normal temperature."},
            {"key": "boost_price_enabled", "type": "bool", "default": True, "label": "During the cheapest hours",
             "help": "Uses the price sensor of the Boiler tab."},
            {"key": "boost_price_hours", "requires": "boost_price_enabled", "type": "number", "default": 3, "min": 0.25, "max": 12, "step": 0.25, "unit": "h",
             "label": "Cheapest hours per day"},
            {"key": "boost_solar_enabled", "type": "bool", "default": True, "label": "With solar power"},
            {"key": "boost_solar_threshold", "requires": "boost_solar_enabled", "type": "number", "default": 2500, "min": 0, "max": 20000, "step": 100,
             "unit": "W", "label": "Expected solar power next hour above"},
            {"key": "boost_cop_enabled", "type": "bool", "default": True, "label": "Before it gets colder",
             "help": "When the COP will be clearly lower in a few hours (colder forecast), heat now. Needs the "
             "History curves and the outside temperature forecast."},
            {"key": "boost_cop_hours", "requires": "boost_cop_enabled", "type": "number", "default": 6, "min": 1, "max": 24, "step": 1, "unit": "h",
             "label": "Look ahead"},
            {"key": "boost_cop_drop", "requires": "boost_cop_enabled", "type": "number", "default": 0.4, "min": 0.1, "max": 3, "step": 0.05,
             "label": "When the COP will be lower by at least"},
        ],
    },
    {
        "id": "away",
        "tab": "Target temperature",
        "title": "Calendar",
        "help": "Away and work periods are events in a calendar: add them yourself, or let the presence question "
        "below add them.",
        "fields": [
            {"key": "away_calendar", "type": "entity", "domains": ["calendar"], "default": "",
             "label": "Calendar",
             "help": "Create a Local Calendar once (Settings → Devices & services → Add integration → Local "
             "Calendar), e.g. 'Home Heating', and choose it here."},
            {"key": "away_word", "type": "text", "default": "Away", "label": "Away events contain"},
            {"key": "work_word", "type": "text", "default": "Work", "label": "Work events contain"},
            {"key": "work_leave_time", "type": "time", "default": "08:00", "label": "Work period from",
             "help": "For a work period added from the answers to the presence question."},
            {"key": "work_back_time", "type": "time", "default": "17:00", "label": "Work period until"},
        ],
    },
    {
        "id": "presence",
        "tab": "Target temperature",
        "title": "Presence question",
        "help": (
            "Every evening each person gets 'Will you be at home tomorrow?' with the buttons Yes / Work / No in "
            "the Home Assistant app. When everybody is away, the away period is added to the calendar; when "
            "everybody is away or at work, a work period for tomorrow. No answer counts as at home.\n\n"
            "Away for longer: whoever answered away for several days is not asked again until the last evening and "
            "counts as away meanwhile; the others are still asked. After an away answer the notification has "
            "buttons for longer (up to 4 weeks) and 'Home today', which also works days later: the away period "
            "from the answers then ends today. Someone answering yes after all also shortens it. Only events "
            "added from the answers are changed, never your own; this needs a calendar that can change events "
            "(Local Calendar).\n\n"
            "Other ways to answer: the action home_heating.presence_answer, or MQTT topic "
            "<base>/presence/answer with {\"person\": \"Rick\", \"answer\": \"no 3\"}. Answers: yes, work, no "
            "(1 day), or no and a number of days."
        ),
        "fields": [
            {"key": "presence_enabled", "type": "bool", "default": False, "label": "Ask every evening who is home tomorrow"},
            {"key": "presence_people", "requires": "presence_enabled", "type": "text", "default": "", "label": "People",
             "help": "Names, comma separated."},
            {"key": "presence_phones", "requires": "presence_enabled", "type": "text", "default": "",
             "label": "Their phones (Home Assistant app)",
             "help": "Per person the app's notify action, e.g. 'Rick: notify.mobile_app_pixel_10, Anna: "
             "notify.mobile_app_galaxy_s23' (Developer tools → Actions, type mobile_app). After No, buttons for "
             "longer and 'Home today'. Tapping a button needs a connection to Home Assistant (home network, "
             "Tailscale or Home Assistant Cloud)."},
            {"key": "presence_switches", "requires": "presence_enabled", "type": "text", "default": "",
             "label": "Home tomorrow switches",
             "help": "Per person an input_boolean, e.g. 'Rick: input_boolean.tomorrow_home_rick, Anna: "
             "input_boolean.tomorrow_home_anna' (Settings → Devices & services → Helpers → Toggle). It shows the "
             "answer (on: home or at work, off: away) and is turned on when the question is asked. Switch it to "
             "correct a wrong answer: on = yes, off = no (1 day)."},
            {"key": "presence_time", "requires": "presence_enabled", "type": "time", "default": "20:00", "label": "Ask at"},
            {"key": "presence_question", "requires": "presence_enabled", "type": "text", "label": "Question",
             "default": "{person}, will you be at home tomorrow? Answer yes, work, no, or no and a number of days (no 3)."},
            {"key": "presence_mqtt", "requires": "presence_enabled", "type": "bool", "default": True, "label": "Also on MQTT",
             "help": "Topic <base>/presence/question with {person, question, date}, e.g. for Node-RED."},
            {"key": "presence_notify_service", "requires": "presence_enabled", "type": "text", "default": "", "label": "Also with",
             "help": "A notify action without buttons, e.g. notify.signal. Empty: not used."},
        ],
    },
    {
        "id": "learning",
        "tab": "Experiments",
        "title": "Experiments",
        "help": (
            "Experiments find better values for your settings. On different days they try a few values for one "
            "setting (for example the change time 2, 3 and 4 hours), measure electricity cost, comfort and "
            "compressor starts, and show which value is cheapest while the house stays warm on time. They do not "
            "control the heating themselves: they only change one setting per day.\n\n"
            "How it works:\n"
            "- One setting at a time. Each day uses the value with the fewest days so far, so all values get "
            "similar weather. Each day is logged with the settings that were used.\n"
            "- An experiment ends when every value has 'Days per value' useful days, or after 'Stop after'. Then "
            "the next checked setting starts.\n"
            "- Useful days: for the away/work temperatures and the change time only days with a work or away "
            "period; for boosts and the water offset every day. Mild days (less than 3 degree days) do not count.\n"
            "- Score: electricity cost per degree day, plus the cost per compressor start, so cold and mild days "
            "can be compared.\n"
            "- A value only counts as good when the house was warm on time on 80 % of its days and calm on 80 % "
            "of its days, and it must be at least 3 % cheaper than your current setting."
        ),
        "fields": [
            {"key": "learn_enabled", "type": "bool", "default": False, "label": "Run experiments"},
            {"key": "learn_level", "type": "bool", "default": True, "requires": "learn_enabled",
             "label": "Try: away and work temperatures",
             "help": "1 °C lower, as set, 1 °C higher, and not lowering at all."},
            {"key": "learn_change", "type": "bool", "default": True, "requires": "learn_enabled",
             "label": "Try: change time", "help": "1 hour shorter, as set, 1 hour longer."},
            {"key": "learn_boost", "type": "bool", "default": True, "requires": "learn_enabled",
             "label": "Try: boost", "help": "No boost, boost as set, and the boost temperature 1 °C higher."},
            {"key": "learn_curve", "type": "bool", "default": True, "requires": "learn_enabled",
             "label": "Try: water temperature offset",
             "help": "1 °C lower, as set, 1 °C higher (Heat pump tab: Water temperature offset)."},
            {"key": "learn_auto_apply", "type": "bool", "default": False, "requires": "learn_enabled",
             "label": "Use the best value automatically",
             "help": "Off: the results show the best value, with a button to use it."},
        ],
    },
    {
        "id": "learning_judge",
        "tab": "Experiments",
        "title": "How a value is judged",
        "fields": [
            {"key": "learn_days", "type": "number", "default": 4, "min": 2, "max": 30, "step": 1, "unit": "days",
             "requires": "learn_enabled", "label": "Days per value"},
            {"key": "learn_max_days", "type": "number", "default": 42, "min": 7, "max": 180, "step": 1, "unit": "days",
             "requires": "learn_enabled", "label": "Stop after",
             "help": "Also when not every value has enough useful days (for example no work days)."},
            {"key": "learn_comfort_margin", "type": "number", "default": 0.3, "min": 0, "max": 2, "step": 0.1,
             "unit": "°C", "requires": "learn_enabled", "label": "Warm on time: at most below the target",
             "help": "When you come home and during normal hours. Needs the inside temperature input."},
            {"key": "learn_max_starts", "type": "number", "default": 6, "min": 1, "max": 50, "step": 1,
             "requires": "learn_enabled", "label": "Calm day: at most starts",
             "help": "A day counts as calm with at most this many compressor starts and no short cycles "
             "(Heat pump tab)."},
            {"key": "learn_start_cost", "type": "number", "default": 0.10, "min": 0, "max": 5, "step": 0.01,
             "unit": "€", "requires": "learn_enabled", "label": "Cost per start",
             "help": "Added to the cost of a day for every compressor start (wear, the inefficient start-up), "
             "twice for a short cycle. 0: only the calm-day limit."},
        ],
    },
    {
        "id": "data",
        "tab": "Experiments",
        "title": "Data: download and upload",
        "help": "The day log (one line per day: energy, cost, temperatures, compressor starts and the settings "
        "used) can be downloaded with the buttons above, and uploaded daily to a private GitHub repository.\n\n"
        "For the upload: create a private repository on GitHub, and a fine-grained personal access token "
        "(GitHub → Settings → Developer settings) with access to only that repository and permission "
        "'Contents: read and write'. Public repositories are refused: the log shows when nobody is home.",
        "fields": [
            {"key": "upload_enabled", "type": "bool", "default": False, "label": "Upload daily to GitHub",
             "help": "After the daily history calculation. Overwrites the files with the whole log."},
            {"key": "github_repo", "type": "text", "default": "", "requires": "upload_enabled",
             "label": "Private repository", "help": "owner/name, e.g. Rickolie/home-heating-data"},
            {"key": "github_token", "type": "secret", "default": "", "requires": "upload_enabled",
             "label": "Access token", "help": "Stored in Home Assistant; never shown again after saving."},
            {"key": "github_folder", "type": "text", "default": "home-heating", "requires": "upload_enabled",
             "label": "Folder in the repository", "help": "days.csv, log.json and status.json (what the Status and History pages show, and the settings without the token) are written here."},
        ],
    },
    {
        "id": "cooling",
        "tab": "Heat pump",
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
        "tab": "Ventilation",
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
        "tab": "Boiler",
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
        "id": "boiler_loss",
        "tab": "Boiler",
        "title": "Boiler heat loss",
        "help": (
            "Measures how much heat the boiler loses: to the room (insulation) and into the CV water through the "
            "closed valve or the heat exchanger. Heat leaking into the CV warms the heat pump water, so the heat "
            "pump stops earlier; when cooling, the heat pump has to cool that heat away as well.\n\n"
            "How it works:\n"
            "- While the element is off, the valve is closed and nobody taps hot water, the boiler only cools down. "
            "Every 2 hours the cooling (°C per hour) times the volume gives the lost power in W.\n"
            "- Faster cooling than 2 °C per hour means hot water was tapped: left out.\n"
            "- Periods with different CV temperatures separate the two: loss to the room in W per °C (boiler minus "
            "inside temperature) and leak into the CV in W per °C (boiler minus CV water). Usually after a few "
            "nights; the Status page shows the result and the loss now, the day log the kWh per day.\n"
            "- Needs the boiler, CV water and inside temperature inputs and the valve entity; the boiler does not "
            "need to be controlled by Home Heating."
        ),
        "fields": [
            {"key": "boiler_volume", "type": "number", "default": 120, "min": 10, "max": 1000, "step": 10, "unit": "L",
             "label": "Boiler volume"},
            {"key": "boiler_leak_check_minutes", "type": "number", "default": 15, "min": 0, "max": 240, "step": 5,
             "unit": "min", "label": "Warn when heat leaks into the CV for",
             "help": "Valve closed, boiler at least 10 °C warmer than the CV water, and the CV water above the heat "
             "pump set point while it should heat. 0: no warning."},
        ],
    },
    {
        "id": "solar",
        "tab": "Solar",
        "title": "Solar limit",
        "help": (
            "On a dynamic contract each exported kWh is paid at the return price: about the bare market price "
            "(without energy tax and VAT) plus a small markup. When that is negative you pay for exporting, even "
            "when the price you pay for using electricity is still positive. Without net metering (from 2027 in "
            "the Netherlands) every exported kWh counts. Use the return price (Inputs tab), not the tariff.\n\n"
            "While the return price is below the threshold, in this order:\n"
            "- Boiler: the element heats the boiler up to the set temperature (needs the Boiler tab on).\n"
            "- Battery: wait until the home battery is charged to the set state of charge; until then it takes the "
            "surplus itself.\n"
            "- Heat pump: boost to the boost inside temperature (needs a target temperature, Target temperature tab).\n"
            "- Limit the inverter so that only a small export remains. A little export is cheaper than importing "
            "at the full price when the house uses more than expected.\n\n"
            "The limit only changes once per cycle: every change is written to the inverter, and fewer writes "
            "are better for the inverter and its memory. New limit = solar power now - export now + the export "
            "to aim for, as a percentage of the rated power. When the return price is above the threshold "
            "again it goes back to 100 %."
        ),
        "fields": [
            {"key": "solar_enabled", "type": "bool", "default": False, "label": "Limit the solar panels at a low return price"},
            {"key": "solar_price_below", "type": "number", "default": 0.01, "min": -1, "max": 1, "step": 0.005,
             "unit": "€/kWh", "label": "Low return price: below",
             "help": "0: only when exporting costs money. A little higher: also when it earns almost nothing."},
            {"key": "solar_limit_entity", "type": "entity", "domains": ["number", "input_number"], "default": "",
             "label": "Inverter power limit (%)", "help": "The setting of the inverter: maximum output in percent."},
            {"key": "solar_rated_power", "type": "number", "default": 0, "min": 0, "max": 100000, "step": 100,
             "unit": "W", "label": "Inverter rated power", "help": "The output at 100 %."},
            {"key": "solar_cycle_minutes", "type": "number", "default": 15, "min": 1, "max": 60, "step": 1,
             "unit": "min", "label": "Change the limit every"},
            {"key": "solar_target_export", "type": "number", "default": 100, "min": -1000, "max": 2000, "step": 10,
             "unit": "W", "label": "Aim for an export of"},
            {"key": "solar_min_limit", "type": "number", "default": 0, "min": 0, "max": 100, "step": 1, "unit": "%",
             "label": "Never limit below"},
            {"key": "solar_min_change", "type": "number", "default": 5, "min": 1, "max": 50, "step": 1, "unit": "%",
             "label": "Only write when it changes at least"},
            {"key": "solar_restore_now", "type": "bool", "default": True,
             "label": "Back to 100 % as soon as the price is above the threshold",
             "help": "Off: at the next cycle."},
            {"key": "grid_export_negative", "type": "bool", "default": True,
             "label": "P1 power is negative when exporting", "help": "Off: positive when exporting."},
            {"key": "solar_boiler", "type": "bool", "default": True, "label": "First heat the boiler",
             "help": "Needs 'Control the boiler' on the Boiler tab."},
            {"key": "solar_boiler_temp", "type": "number", "default": 60, "min": 30, "max": 80, "step": 1, "unit": "°C",
             "requires": "solar_boiler", "label": "Boiler heated above"},
            {"key": "solar_battery", "type": "bool", "default": True, "label": "Then wait for the home battery"},
            {"key": "solar_battery_soc", "type": "number", "default": 95, "min": 0, "max": 100, "step": 1, "unit": "%",
             "requires": "solar_battery", "label": "Battery charged above"},
            {"key": "solar_boost", "type": "bool", "default": True, "label": "Then boost the heat pump",
             "help": "To the boost inside temperature (Target temperature tab), while the panels are limited."},
        ],
    },
    {
        "id": "history",
        "tab": "History",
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
        "tab": "System",
        "title": "Watchdog & MQTT",
        "help": "Problems are sent to MQTT (and as a Home Assistant event) so Node-RED can forward them to "
        "Telegram or Signal.",
        "fields": [
            {"key": "mqtt_enabled", "type": "bool", "default": True, "label": "Publish to MQTT"},
            {"key": "mqtt_base_topic", "type": "text", "default": "home_heating", "label": "MQTT base topic"},
            {"key": "alert_repeat_hours", "type": "number", "default": 24, "min": 0, "max": 168, "step": 1, "unit": "h",
             "label": "Repeat an alert every", "help": "While the problem stays. 0: only when it changes."},
            {"key": "output_verify_minutes", "type": "number", "default": 5, "min": 1, "max": 30, "step": 1, "unit": "min",
             "label": "A device must follow a command within"},
            {"key": "boiler_heating_check_minutes", "type": "number", "default": 120, "min": 0, "max": 600, "step": 10,
             "unit": "min", "label": "Element on without temperature rise for",
             "help": "0: no check."},
            {"key": "boiler_min_rise", "type": "number", "default": 1, "min": 0.1, "max": 10, "step": 0.1, "unit": "°C",
             "label": "Minimum rise in that time"},
        ],
    },
]

TABS = ["Heat pump", "Target temperature", "Experiments", "History", "Boiler", "Solar", "Ventilation", "Inputs", "System"]
assert {section["tab"] for section in SECTIONS} == set(TABS)

FIELDS = {f["key"]: f for section in SECTIONS for f in section["fields"]}
DEFAULTS = {key: f["default"] for key, f in FIELDS.items()}


SECRET_MASK = "********"  # shown on the page instead of a saved secret


def for_page(values: dict) -> dict:
    """Settings for the sidebar page: secrets replaced by the mask (or empty when not set)."""
    return {k: (SECRET_MASK if v else "") if FIELDS.get(k, {}).get("type") == "secret" else v for k, v in values.items()}


def keep_secrets(changes: dict, current: dict) -> dict:
    """The mask coming back from the page means: keep the saved secret."""
    return {k: current.get(k, "") if FIELDS[k]["type"] == "secret" and v == SECRET_MASK else v for k, v in changes.items()}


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
            elif t in ("text", "entity", "secret"):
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
