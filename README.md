# Home Heating

Home Assistant integration that controls a heat pump, an electric boiler with optional doorstroomboiler (instant water heater) and ventilation, with watchdogs that report problems over MQTT. All settings are on a **Home Heating** page in the sidebar.

It replaces a set of Node-RED flows (heat pump history, feedforward and boiler) with the same algorithms, now as plain Python with tests.

## What it does

**Heat pump feedforward**: the water temperature from the outside temperature.
- Outside temperature: the measured temperature, or the weather forecast (lead time, average window, weight, optional bias correction). Falls back to the measurement when the forecast is older than a set age.
- Heating curve: your own lookup table (linear between the points), or the straight line calculated from the history.
- Inside correction: a slow feedback on top of the heating curve. When it stays warmer inside than the target, the water slowly gets cooler (default 0.25 °C water per hour per °C difference, at most ±3 °C, not within 0.3 °C), and the other way round. Only while the target is steady: not while it changes, during a boost, or in the change time after a change. Shown on the Status page.
- Rate limit: the heating curve water temperature changes at most 1 °C per hour (setting), so a new weather forecast becomes a smooth ramp instead of a jump. Not while the target inside temperature changes: that is already a ramp over the change time.
- Simple day schedule for mild weather: when the average outside temperature is above a set value, heat at a fixed water temperature from a start time until the inside temperature is reached, then off for the rest of the day.
- Cooling: when the outside temperature *will be* above a set value (forecast), cool along a cooling curve (default 19 °C water at 22 °C outside to 22 °C at 40 °C), never below the minimum cooling water temperature.
- Outputs (all optional): the water temperature (number, input_number, climate or water_heater), an on/off switch and the heat / cool / off mode (climate hvac mode or select option).

**Boiler**
- Element: the weekly legionella run (also without sun), solar (expected solar power next hour above a threshold, not on holiday), or the cheapest prices of the day when not enough solar is expected. Heats up to the target, restarts only below the target minus a hysteresis.
- Doorstroomboiler: optional. On below a set boiler temperature, unless the element heats. Never both on; switching off always happens one second before switching on.
- Heat exchanger valve: open when the CV water is warmer than the boiler, closed otherwise.

**Target temperature** (tab): which inside temperature you want at each moment (away → work → boost → normal); fixed rules, it does not learn by itself. It chooses a target inside temperature, which the feedforward turns into the water temperature (the history curve for that inside temperature, or the lookup table shifted).
- Away (a Local Calendar): the longer away, the lower (default 18 / 16 / 14 °C for short / from 3 days / from 14 days). On the day you leave it stays at least 19 °C until 09:00.
- Work (an event with "Work" in the title): 18 °C during working hours (default 08:00–17:00).
- Change time (default 3 hours): every change of the target is gradual, a straight line to the new value. Lowering after you leave, the start and end of a boost, and warming up before you come home: that starts the change time earlier, so it is back at 20 °C when you come home. The water temperature follows, so the compressor runs down and up instead of stopping and restarting hard.
- Boost to 22 °C (not from 20 °C outside) during the cheapest hours of the day, with enough expected solar power, or before the COP drops (colder forecast in a few hours); not when it is already that warm inside.
- Presence question every evening per person: "Will you be at home tomorrow?" in the Home Assistant app with the buttons Yes / Work / No (after No: longer, up to 4 weeks, and 'Home today', which also works days later and shortens the away period; the confirmation replaces the question). Whoever answered away for several days is not asked until the last evening, the others are; no answer counts as at home, and/or via MQTT or a notify service. Set per person the app's notify action, e.g. `Rick: notify.mobile_app_pixel_8`. Optionally a 'home tomorrow' input_boolean per person, e.g. `Rick: input_boolean.tomorrow_home_rick`: it shows the answer (on: home or at work, off: away) and switching it corrects a wrong answer (on = yes, off = no for 1 day). Tapping a button needs a connection to Home Assistant (home network, Tailscale or Home Assistant Cloud). Answers: yes, work, no, or no and a number of days. When everybody is away, the away period is added to the calendar; when everybody is away or at work, a work period for tomorrow.
- Days on which the target was changed for more than 10 % of the day are left out of the history: their daily averages mix two situations.

**Solar limit** (Solar tab): no export while exporting costs money. On a dynamic contract the export is paid at the return price (about the bare market price, without energy tax and VAT, plus a small markup): it can be negative while the price you pay is still positive, so the return price is used (Zonneplan: `sensor.zonneplan_current_return_price`). While it is below the threshold (default € 0.01): first the boiler element heats the boiler up to a set temperature, then it waits until the home battery is charged to a set state of charge, then the heat pump boosts, and then the inverter limit (%, with the rated power as a setting) is set so only a small export remains (default 100 W: a little export is cheaper than importing at the full price). The limit changes only once per cycle (default 15 minutes) and only by at least 5 %, to spare the inverter and its memory. Back to 100 % as soon as the price is above the threshold. Export kWh, export cost and limited hours are in the day log.

**Experiments** (tab): finds better values for your settings. It tries other values for one thing at a time, alternating per day so the variants get similar weather: the lowering level for work and away (1 °C lower / as set / 1 °C higher / not lowering), the change time (1 hour shorter / as set / 1 hour longer), boosts (off / as set / 1 °C higher) and a water temperature offset (−1 / 0 / +1 °C). Each item has its own checkbox, which only works while the learning mode is on. Score: electricity cost plus a cost per compressor start (default € 0.10, a short cycle twice) per degree day, and only when the house was warm on time (needs the inside temperature) and calm: at most 6 starts a day and no short cycles (runs under 30 minutes) on 80 % of the days. The best variant is shown with a button to use it, or saved automatically.

**Boiler heat loss** (Boiler tab): while the element is off, the valve is closed and no hot water is tapped, the boiler only cools down. Every 2 hours the cooling times the volume gives the lost power; periods with different CV temperatures separate the loss to the room (W per °C boiler minus inside) from the leak into the CV water through the closed valve (W per °C boiler minus CV). The Status page shows both, the loss now and today, the day log the kWh per day. The watchdog warns when heat leaks into the CV and keeps the heat pump from heating: valve closed, boiler at least 10 °C warmer than the CV water, and the CV water above the heat pump set point for 15 minutes. Works also when the boiler is not controlled by Home Heating.

**Cycling detection**: compressor starts, short cycles (runs shorter than 30 minutes) and the average run length per day, on the Status page and in the day log. The watchdog warns from 3 short cycles a day.

**Day log**: one line per day with energy, cost, temperatures, compressor starts, how long the target was normal / lowered / boosted, the experiment value and all settings that were used. Download it as CSV or JSON on the Experiments tab, or upload it daily to a private GitHub repository, together with `status.json`: what the Status and History pages show and the settings, without the token (a fine-grained token with only Contents read/write on that repository; public repositories are refused, because the log shows when nobody is home).

**Ventilation boost**: maximum ventilation when it is warmer than the set value outside (default 10 °C), but cooler outside than inside, and warm inside (default 22 °C). Back to normal afterwards (for a fan: the speed it had before).

**History**: daily averages of outside temperature, water target temperature, power, energy and COP (COP 0 excluded), only for days on which the heat pump was used. Uses the exact state history plus the long-term statistics, so all history is used. Gives the History heating curve, the expected power and COP per outside temperature, and a table per °C. Per inside temperature the curve shifts by the water needed per °C inside: estimated as 1 minus the curve slope (heat loss is proportional to inside minus outside), or learned from the history when it is physically plausible (at least 1, and 0.6 to 1.6 times the estimate). A history in which the water temperature followed only the outside temperature gives a learned value that is far too low, because the inside temperature then varied by sun and other gains; the History tab then says the estimate is used and why. The dots in the graph are the measured days at their own inside temperature, so they are the same for every inside temperature you select.

**Redundant inputs**: every input is a list of entities. The first is the master; when it is unavailable (or stale) the next one takes over. The watchdog warns when a backup is in use or deviates from the master.

**Watchdogs**: sensors unavailable or deviating, devices unavailable, a device changed by another controller after it took Home Heating's command (warning for an hour, e.g. an old Node-RED flow still writing), a device that does not follow a command within a set time (default 5 min; values are written with decimals; a device that rounds to its own step, e.g. 0.5 °C, counts as followed and only gets changes of at least half its step; a command it has not taken yet is sent again only after that time, and the message says what the device shows), the boiler element on without the boiler getting warmer, no recent forecast, history or price problems, errors in the calculation itself, and nothing being written ("Write to devices" off, "Control the heat pump" off, or no water temperature entity). Each problem is sent once when it starts, again every set number of hours while it lasts, and once when it is solved.

## Installation

1. HACS → three dots → **Custom repositories** → add `https://github.com/Rickolie/ha-home-heating` as type *Integration*.
2. Install **Home Heating** and restart Home Assistant.
3. Settings → Devices & services → **Add integration** → *Home Heating*.
4. Open **Home Heating** in the sidebar and check the **Inputs** tab: the defaults are the entities of the original Node-RED setup.

Without HACS: copy `custom_components/home_heating` to `/config/custom_components/` and restart.

## Safe switch-over from Node-RED

Nothing is switched or written until **Write to devices** is on (General tab, or `switch.home_heating_write_to_devices`). Until then the integration only calculates, and the Status tab shows what it *would* do ("dry run" in Recent actions).

1. Install, set the inputs, leave **Write to devices** off.
2. Turn on the parts you want to move (Heat pump control, Boiler control, …) and compare the Status tab with what Node-RED does.
3. Disable the matching Node-RED flow, then turn on **Write to devices**.

The parts are independent, so you can move the heat pump first and the boiler later.

## MQTT topics

Published through the MQTT integration of Home Assistant (base topic configurable, default `home_heating`):

| Topic | Retained | Content |
|---|---|---|
| `home_heating/alert` | no | `{check, state, message, since, repeat, title}`, on every change of a check and repeated while it fails |
| `home_heating/watchdog` | yes | overall state and all checks |
| `home_heating/status` | yes | main decisions (heat pump, ventilation, boiler) |
| `home_heating/heartbeat` | no | every run, to detect that Home Assistant or the integration stopped |

| `home_heating/presence/question` | no | `{person, question, date}`: send it to that person (Signal, Telegram) |
| `home_heating/presence/answer` | – | publish `{"person": "Rick", "answer": "no 3"}`: yes / work / no / no and a number of days |
| `home_heating/presence/answer/<person>` | – | publish the answer as plain text, e.g. `nee 5` |
| `home_heating/presence/status` | yes | the answers so far and what was understood |

The same alerts are fired as the Home Assistant event `home_heating_alert`. Answers can also be given with the action `home_heating.presence_answer` (person, answer), which returns what was understood.

`examples/node-red-alerts.json` is a Node-RED flow that forwards the alerts to Telegram, and warns when the heartbeat stops for 5 minutes. Set your chat id in its *Settings* node; for Signal, replace the Telegram sender by your Signal node.

## Entities

- Sensors: feedforward water temperature, outside temperature used, heat pump mode, boiler status, boiler price plan, history (days used, fit, curve), history water slope / intercept, watchdog, and the value used for every input (with its source: master or backup).
- Binary sensors: heat pump heating / cooling, ventilation boost, boiler element / doorstroomboiler should heat, legionella run, problem.
- Switches: write to devices, heat pump control, cooling, ventilation boost, boiler control, use doorstroomboiler, legionella, boiler on cheapest prices.
- Services: `home_heating.recalculate_history`, `refresh_forecast`, `start_legionella`, `plan_prices`.

## Changing the algorithm

The algorithms are in `custom_components/home_heating/logic/`, without Home Assistant imports:

| File | What |
|---|---|
| `feedforward.py` | outside temperature, heating curve, simple day schedule, cooling |
| `boiler.py` | element, doorstroomboiler, valve, legionella |
| `ventilation.py` | ventilation boost |
| `prices.py` | price list and cheapest hours |
| `history.py` | daily averages and fit lines |
| `inputs.py` | master / backup selection, 24 h average |
| `watchdog.py` | when to send an alert |

All settings, their defaults and the sidebar page are defined in `settings.py`: a new setting only needs to be added there.

Run the tests:

```bash
pip install -r requirements_test.txt
pip install "$(python scripts/frontend_requirement.py)"  # the frontend, for the sidebar page
pytest
```

`tests/logic/` tests the algorithms (including a comparison with the original Node-RED history flow), `tests/integration/` runs the integration in a real Home Assistant core.

Release a new version: raise `version` in `manifest.json` and `VERSION` in `const.py` and push. When all checks pass, the Validate workflow creates the GitHub release `v<version>` by itself. HACS then offers the update.
