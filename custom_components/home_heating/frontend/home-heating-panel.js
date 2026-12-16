// Home Heating sidebar page: live status and all settings.
// The settings form is generated from the schema in settings.py (websocket home_heating/config),
// so a new setting only has to be added there.

// The version this page was loaded for (module url ...?v=0.1.4), compared with the running integration
const PAGE_VERSION = new URL(import.meta.url).searchParams.get("v");

const WEEKDAYS = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
const STATE_COLORS = { ok: "var(--success-color, #43a047)", warning: "var(--warning-color, #ffa600)", error: "var(--error-color, #db4437)" };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "style") node.style.cssText = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const fmt = (v, unit = "") => (v === null || v === undefined || v === "" ? "–" : `${typeof v === "number" ? Math.round(v * 100) / 100 : v}${unit ? " " + unit : ""}`);

class HomeHeatingPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = "status";
    this._settings = null; // saved settings
    this._draft = null; // edited settings
    this._sections = [];
    this._tabs = [];
    this._log = null; // day log (Learning tab), loaded when the tab opens
    this._status = {};
    this._message = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
  }

  set narrow(value) {
    this._narrow = value;
  }

  connectedCallback() {
    this._timer = setInterval(() => this._refreshStatus(), 10000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  async _load() {
    try {
      const config = await this._hass.callWS({ type: "home_heating/config" });
      this._sections = config.sections;
      this._tabs = config.tabs || [...new Set(config.sections.map((s) => s.tab || s.title))];
      this._settings = config.settings;
      this._draft = structuredClone(config.settings);
      await this._refreshStatus(false);
    } catch (err) {
      this._message = { error: true, text: `Could not load Home Heating: ${err.message || err}` };
    }
    this._render();
  }

  async _refreshStatus(render = true) {
    if (!this._hass) return;
    try {
      this._status = await this._hass.callWS({ type: "home_heating/status" });
    } catch (err) {
      return;
    }
    if (render && this._tab === "status") this._renderContent();
  }

  get _dirty() {
    return JSON.stringify(this._draft) !== JSON.stringify(this._settings);
  }

  async _save() {
    try {
      const result = await this._hass.callWS({ type: "home_heating/save", settings: this._draft });
      this._settings = result.settings;
      this._draft = structuredClone(result.settings);
      this._message = { error: false, text: "Saved. The new settings are used directly." };
      setTimeout(async () => { await this._refreshStatus(false); this._renderContent(); }, 1500);
    } catch (err) {
      this._message = { error: true, text: err.message || String(err) };
    }
    this._render();
  }

  async _action(action, label) {
    this._message = { error: false, text: `${label}…` };
    this._renderMessage();
    try {
      this._status = await this._hass.callWS({ type: "home_heating/action", action });
      this._message = { error: false, text: `${label}: done` };
    } catch (err) {
      this._message = { error: true, text: `${label}: ${err.message || err}` };
    }
    this._render();
  }

  // ------------------------------------------------------------------------------------------ layout

  _render() {
    const root = this.shadowRoot;
    root.innerHTML = "";
    root.append(el("style", {}, STYLE));
    const tabs = [["status", "Status"], ...this._tabs.map((t) => [t, t])];
    root.append(
      el("div", { class: "header" },
        el("div", { class: "title" }, "Home Heating"),
        el("div", { class: "tabs" }, tabs.map(([id, title]) =>
          el("button", { class: `tab ${this._tab === id ? "active" : ""}`, onclick: () => this._openTab(id) }, title)))),
      el("div", { class: "message-area" }),
      el("div", { class: "content" }),
    );
    this._renderMessage();
    this._renderContent();
  }

  _openTab(id) {
    this._tab = id;
    if (id === "Experiments") this._loadLog();
    this._render();
  }

  async _loadLog() {
    try {
      this._log = await this._hass.callWS({ type: "home_heating/log" });
    } catch (err) {
      this._log = { error: err.message || String(err) };
    }
    if (this._tab === "Experiments") this._renderContent();
  }

  _renderMessage() {
    const area = this.shadowRoot.querySelector(".message-area");
    if (!area) return;
    area.innerHTML = "";
    const bar = [];
    if (this._message) bar.push(el("div", { class: `message ${this._message.error ? "error" : ""}` }, this._message.text));
    if (PAGE_VERSION && this._status && this._status.version && this._status.version !== PAGE_VERSION) {
      bar.push(el("div", { class: "message error" },
        `Home Heating was updated to ${this._status.version}: reload this page (F5) before changing settings.`));
    }
    if (this._draft && this._dirty) {
      bar.push(el("div", { class: "savebar" }, "Unsaved changes",
        el("button", { class: "primary", onclick: () => this._save() }, "Save"),
        el("button", { onclick: () => { this._draft = structuredClone(this._settings); this._message = null; this._render(); } }, "Undo")));
    }
    area.append(...bar);
  }

  _renderContent() {
    const content = this.shadowRoot.querySelector(".content");
    if (!content) return;
    content.innerHTML = "";
    if (!this._settings) return;
    if (this._tab === "status") {
      content.append(this._statusView());
      return;
    }
    const cards = [];
    if (this._tab === "History") cards.push(this._historyView());
    if (this._tab === "Solar") cards.push(this._solarCard(true));
    const sections = this._sections.filter((s) => (s.tab || s.title) === this._tab).map((s) => this._sectionView(s));
    if (this._tab === "Experiments") {
      // results, then the experiment settings, then the long day log and its upload
      const [results, days] = this._learningView();
      cards.push(results, ...sections.slice(0, -1), days, sections[sections.length - 1]);
    } else {
      cards.push(...sections);
    }
    content.append(el("div", { class: "stack" }, cards));
  }

  // ------------------------------------------------------------------------------------------ status

  _statusView() {
    const d = this._status || {};
    const ff = d.feedforward || {};
    const b = d.boiler || {};
    const wd = d.watchdog || { state: "–", checks: {} };
    const problems = Object.entries(wd.checks || {}).filter(([, c]) => c.state !== "ok");

    const card = (title, ...rows) => el("div", { class: "card" }, el("h2", {}, title), ...rows);
    const row = (label, value) => el("div", { class: "row" }, el("span", { class: "label" }, label), el("span", {}, value));
    const badge = (state) => el("span", { class: "badge", style: `background:${STATE_COLORS[state] || "var(--disabled-text-color)"}` }, state);

    const watchdog = card("Watchdog",
      row("State", badge(wd.state)),
      problems.length
        ? el("div", {}, problems.map(([id, c]) => el("div", { class: "problem" }, badge(c.state), " ", c.message)))
        : el("div", { class: "muted" }, "Everything works."),
      d.outputs_enabled ? null : el("div", { class: "note" }, "Dry run: 'Write to devices' is off, nothing is switched."));

    const heat = card("Heat pump",
      row("Mode", `${fmt(ff.mode)} (${fmt(ff.demand)})`),
      row("Water temperature", fmt(ff.water_temp, "°C")),
      row("Written to", d.water_written_to || "not written (only calculated)"),
      d.cycling ? row("Starts today", `${d.cycling.starts}${d.cycling.short_cycles ? `, ${d.cycling.short_cycles} short` : ""}`
        + `${d.cycling.avg_run_min ? `, runs ${d.cycling.avg_run_min} min on average` : ""}`) : null,
      row("Heating curve", fmt(ff.curve_source)),
      row("Outside used", `${fmt(ff.outside_temp_used, "°C")} (${fmt(ff.outside_source)})`),
      ff.details && ff.details.offset ? row("Water temperature offset", fmt(ff.details.offset, "°C")) : null,
      ff.details && ff.details.inside_correction !== undefined
        ? row("Inside correction", `${fmt(ff.details.inside_correction, "°C")} (target ${fmt(ff.details.inside_correction_target, "°C")} inside)`) : null,
      ff.details && ff.details.water_unlimited !== undefined
        ? row("Without the rate limit", fmt(ff.details.water_unlimited, "°C")) : null,
      row("Measured outside", fmt(ff.outside_temp, "°C")),
      row("Forecast", ff.forecast_temp === null || ff.forecast_temp === undefined ? "–" : `${fmt(ff.forecast_temp, "°C")} (bias ${fmt(ff.forecast_bias, "°C")})`),
      row("Average for simple schedule", fmt(ff.outside_temp_avg_used, "°C")),
      row("Expected", `${fmt(ff.expected_power, "W")}, COP ${fmt(ff.expected_cop)}`),
      row("Ventilation boost", `${(d.ventilation || {}).active ? "on" : "off"} (${fmt((d.ventilation || {}).reason)})`),
      ff.available === false ? el("div", { class: "note" }, ff.reason) : null);

    const plan = b.price_plan;
    const boiler = card("Boiler",
      row("Element", `${b.element ? "on" : "off"} (${fmt(b.element_reason)})`),
      row("Doorstroomboiler", `${b.instant ? "on" : "off"} (${fmt(b.instant_reason)})`),
      row("Valve", `${fmt(b.valve_setpoint, "°C")} (${fmt(b.valve_reason)})`),
      row("Legionella run", b.legionella ? "active" : "–"),
      row("Price now", d.price_now ? `€ ${d.price_now.price.toFixed(3)} (${d.price_now.from_sensor ? "price sensor" : "fixed price: the price sensor gave no price"})` : "–"),
      row("Price plan", plan ? `${plan.reason}` : "–"),
      plan && plan.slots && plan.slots.length
        ? el("div", { class: "muted" }, plan.slots.map((s) => `${s[0].slice(11, 16)}–${s[1].slice(11, 16)} €${s[2]}`).join(", "))
        : null,
      b.available === false ? el("div", { class: "note" }, b.reason) : null,
      this._boilerLossRows(d.boiler_loss || {}));

    const inputs = card("Inputs",
      el("table", {},
        el("tr", {}, el("th", {}, "Input"), el("th", { class: "value" }, "Value"), el("th", {}, "Source")),
        Object.entries(d.inputs || {}).filter(([, r]) => r.status !== "not configured").map(([key, r]) =>
          el("tr", {},
            el("td", {}, this._label(key)),
            el("td", { class: "value" }, fmt(r.value, r.unit)),
            el("td", { class: `source ${r.status === "master" ? "" : "warn"}` }, r.source ? `${r.source} (${r.status})` : r.status)))));

    const hist = d.history || {};
    const water = (hist.fit || {}).water_target_temp || {};
    const history = card("History",
      row("Days used", `${fmt(hist.days_used)} (${fmt(hist.first_day)} – ${fmt(hist.last_day)})`),
      row("Water curve", (hist.model ? `${hist.model.degree.water === 3 ? "third degree" : "straight line"}, see the History tab` : water.slope !== undefined ? `${water.slope} × outside + ${water.intercept}` : "–")),
      row("Average COP", fmt((hist.averages || {}).cop_avg)),
      hist.days_mixed ? el("div", { class: "muted" }, `${hist.days_mixed} day(s) left out: the target temperature was lowered or raised for part of the day`) : null,
      d.history_error ? el("div", { class: "note" }, d.history_error) : null);

    const actions = card("Recent actions",
      (d.actions || []).length
        ? el("div", {}, (d.actions || []).map((a) => el("div", { class: "muted" }, `${(a.time || "").slice(11, 16)} ${a.action}${a.dry_run ? " (dry run)" : ""}`)))
        : el("div", { class: "muted" }, "None yet."),
      el("div", { class: "buttons" },
        el("button", { onclick: () => this._action("recalculate_history", "Recalculate history") }, "Recalculate history"),
        el("button", { onclick: () => this._action("refresh_forecast", "Refresh forecast") }, "Refresh forecast"),
        el("button", { onclick: () => this._action("plan_prices", "Plan prices") }, "Plan prices"),
        el("button", { onclick: () => this._action("start_legionella", "Start legionella run") }, "Start legionella run")));

    const sm = d.smart || {};
    const res = sm.result || {};
    const pr = d.presence || {};
    const day = (iso) => (iso || "").slice(0, 16).replace("T", " ");
    const smart = (sm.enabled || (pr.people || []).length) ? card("Target temperature",
      sm.enabled ? row("Target inside", `${fmt(res.target, "°C")} (${fmt(res.strategy)})`) : row("Target temperature", "off"),
      sm.enabled ? el("div", { class: "muted" }, fmt(res.reason)) : null,
      sm.enabled && sm.used_target !== null && sm.used_target !== res.target
        ? row("Used now", `${fmt(sm.used_target, "°C")}, ${sm.used_target < res.target ? "rising" : "lowering"} gradually`) : null,
      sm.enabled && (sm.plan || []).length
        ? row("Cheapest hours today", sm.plan.map((p) => `${p[0].slice(11, 16)}–${p[1].slice(11, 16)}`).join(", ")) : null,
      (sm.away_events || []).length
        ? el("div", {}, el("div", { class: "label" }, "Away and work"), sm.away_events.map((e) =>
          el("div", { class: "muted" }, `${day(e.start)} → ${day(e.end)} · ${e.title}`))) : null,
      sm.calendar_error ? el("div", { class: "note" }, `Calendar: ${sm.calendar_error}`) : null,
      (pr.people || []).length ? row(`Answers for ${fmt(pr.date)}`, (pr.people || []).map((n) => {
        const a = (pr.answers || {})[n];
        return `${n}: ${a === undefined ? "–" : a === 0 ? "home" : a === -1 ? "at work" : `away ${a} d`}`;
      }).join(", ")) : null,
      Object.keys(pr.away_until || {}).length ? row("Away by their answer", Object.entries(pr.away_until)
        .map(([n, until]) => `${n} until ${until}`).join(", ") + " (not asked meanwhile)") : null,
      pr.error ? el("div", { class: "note" }, pr.error) : null) : null;

    const ln = d.learning || {};
    const learning = ln.enabled ? card("Experiments",
      row("Today", ln.today ? `${this._title(ln.today.param)}: ${ln.today.label}${ln.today.stopped ? " (stopped)" : ""}` : "–"),
      row("Experiment", ln.running ? `${ln.running.title}, since ${ln.running.run}` : "–"),
      el("div", { class: "muted" }, "Results on the Experiments tab.")) : null;

    return el("div", { class: "grid" }, watchdog, heat, smart, this._solarCard(), learning, boiler, inputs, history, actions,
      el("div", { class: "muted footer" }, `Home Heating ${fmt(d.version)} · updated ${fmt((d.updated || "").slice(11, 19))}`));
  }

  _boilerLossRows(l) {
    // heat loss of the boiler: measured coefficients, the loss now and today
    const row = (label, value) => el("div", { class: "row" }, el("span", { class: "label" }, label), el("span", {}, value));
    const w = (x) => (x === null || x === undefined ? "–" : `${x} W`);
    const coef = l.to_room === null || l.to_room === undefined ? null
      : `${l.to_room} W/°C to the room, ${l.to_cv} W/°C into the CV`;
    return [
      el("h3", {}, "Heat loss"),
      row("Measured", coef || "not yet"),
      l.note ? el("div", { class: "muted" }, l.note) : null,
      coef ? row("Now", `${w(l.room_w)} to the room, ${l.cv_w === null ? "– (valve open)" : w(l.cv_w)} into the CV`) : null,
      coef ? row("Today", `${fmt(l.today_room_kwh, "kWh")} to the room, ${fmt(l.today_cv_kwh, "kWh")} into the CV`) : null,
      row("Measuring", l.measuring ? "yes (boiler cools down)" : `no: ${fmt(l.not_measuring)}`),
      l.warning ? el("div", { class: "note" }, l.warning) : null,
    ];
  }

  _label(key) {
    for (const section of this._sections) for (const f of section.fields) if (f.key === key) return f.label;
    return key;
  }

  // ------------------------------------------------------------------------------------------ settings

  _sectionView(section) {
    // a short help text is shown; of a long one the first paragraph, the rest can be opened
    const [first, ...rest] = (section.help || "").split("\n\n");
    const help = !section.help ? null : section.help.length < 300 || !rest.length ? this._helpText(section.help)
      : [this._helpText(first),
        el("details", { class: "how" }, el("summary", {}, "How it works"), this._helpText(rest.join("\n\n")))];
    return el("div", { class: "card wide" },
      el("h2", {}, section.title),
      help,
      section.fields.map((f) => this._field(f)));
  }

  // ------------------------------------------------------------------------------------------ history graphs

  _yearlyCost(model, sp) {
    const y = model.yearly;
    if (!y) return el("div", {}, el("h3", {}, "Estimated yearly cost"),
      el("p", { class: "muted" }, "Not yet: needs power and COP in the history."));
    const price = Number(this._draft.energy_price ?? 0.3);
    const cost = model.setpoints.map((s) => [s, y.kwh[s.toFixed(1)] * price]);
    const selected = y.kwh[sp.toFixed(1)];
    const per = (y.kwh[(sp + 1 <= 22 ? sp + 1 : sp).toFixed(1)] / selected - 1) * 100;
    return el("div", {},
      el("h3", {}, "Estimated yearly cost per inside temperature"),
      el("p", {}, el("b", {}, `${sp} °C inside: € ${Math.round(selected * price)} per year`),
        el("span", { class: "muted" }, ` (${selected} kWh at € ${price.toFixed(2)}/kWh${sp + 1 <= 22 ? `, +${per.toFixed(0)} % per °C warmer` : ""})`)),
      chart({
        x: [14, 22], xStep: 1, xLabel: "inside °C", yLabel: "€ per year",
        series: [
          { line: cost, color: "var(--primary-color)", width: 3, label: "estimated yearly cost, space heating" },
          { dots: cost.filter(([s]) => s === sp), color: "var(--primary-color)", opacity: 1 },
        ],
      }),
      el("p", { class: "muted legend-note" },
        `Estimate: heat loss ${y.heat_loss_kw_per_degree} kW per °C, heating stops at ${y.heating_limit} °C outside `
        + `(at ${model.reference_inside} °C inside), a typical year around ${y.climate_mean} °C. Space heating only. `
        + "Rough while there is little data; price and yearly average on the settings below."));
  }

  _historyView() {
    const d = this._status || {};
    const model = (d.history || {}).model;
    const card = el("div", { class: "card wide" }, el("h2", {}, "Learned curves"));
    if (!model) {
      card.append(el("p", { class: "muted" }, d.history_error
        ? `No curves yet: ${d.history_error}.`
        : "No curves yet: the history is calculated at start-up and daily."));
      return card;
    }
    if (this._setpoint === undefined) this._setpoint = Number(this._draft.history_inside_setpoint ?? 20);
    const sp = this._setpoint;
    const key = sp.toFixed(1);
    const xs = model.outside;
    const water = xs.map((x, i) => [x, model.water[key][i]]);
    const cop = xs.map((x, i) => [x, model.cop[key][i]]).filter(([, y]) => y !== null);
    const points = d.history_points || [];
    const near = (p) => p[3] !== null && Math.abs(p[3] - sp) <= 0.25;
    const table = (this._draft.heating_table || []).map((r) => [r.outside, r.water]);

    const how = (part, what) => part.learned
      ? `learned from ${part.days} days`
      : `estimated (${what})`;
    const inside = model.inside || {};
    const insideNote = !model.inside_measured
      ? "estimated (no inside temperature in the history)"
      : inside.rejected
        ? `estimated at about ${inside.estimate} °C water per °C inside; the ${inside.learned_value} learned from ${inside.days} days is ${inside.rejected} to be physical`
          + " (the inside temperature in the history varied by sun and other gains, not by the water temperature)"
        : inside.learned
          ? `learned from ${inside.days} days: ${Number(inside.per_degree).toFixed(2)} °C water per °C inside`
          : how(inside, "too little difference in inside temperature in the history yet");

    card.append(
      el("div", { class: "setpoint" },
        el("label", {}, "Inside temperature "),
        el("select", { onchange: (e) => { this._setpoint = Number(e.target.value); this._renderContent(); } },
          model.setpoints.map((s) => el("option", { value: s, selected: s === sp }, `${s} °C`))),
        sp === Number(this._draft.history_inside_setpoint) ? el("span", { class: "muted" }, " (used by the History heating curve)") : null),
      el("ul", { class: "notes" },
        el("li", {}, `Water curve: ${model.degree.water === 3 ? "third degree" : "straight line (too little data for third degree)"}, `
          + `${(d.history || {}).days_used} days, data from ${model.data_range[0]} to ${model.data_range[1]} °C outside; beyond that a straight line.`),
        el("li", {}, `Inside temperature: ${insideNote}. The history was at ${model.reference_inside} °C inside on average.`),
        el("li", {}, `COP per °C warmer water: ${how(model.cop_drop, "2.5 % per °C")}.`)),
      el("h3", {}, "Water temperature"),
      chart({
        x: [-20, 25], xLabel: "outside °C", yLabel: "water °C", band: model.data_range,
        series: [
          { dots: points.filter((p) => p[1] !== null && !near(p)).map((p) => [p[0], p[1]]), color: "var(--secondary-text-color)", opacity: 0.35 },
          { dots: points.filter((p) => p[1] !== null && near(p)).map((p) => [p[0], p[1]]), color: "var(--primary-color)", opacity: 0.8 },
          { line: table, color: "var(--warning-color, #ffa600)", dash: "6 4", label: "your lookup table" },
          { line: water, color: "var(--primary-color)", width: 3, label: `history curve at ${sp} °C inside` },
        ],
      }),
      el("h3", {}, "Average power"),
      chart({
        x: [-20, 25], xLabel: "outside °C", yLabel: "kW", band: model.data_range,
        series: [
          { dots: points.filter((p) => p[4] !== null && p[4] !== undefined).map((p) => [p[0], p[4] / 1000]), color: "var(--secondary-text-color)", opacity: 0.35 },
          { line: xs.map((x, i) => [x, model.power[i] === null ? null : model.power[i] / 1000]), color: "var(--error-color, #db4437)", width: 3, label: "average kW per outside temperature" },
        ],
      }),
      this._yearlyCost(model, sp),
      el("h3", {}, "COP"),
      cop.length ? chart({
        x: [-20, 25], xLabel: "outside °C", yLabel: "COP", band: model.data_range,
        series: [
          { dots: points.filter((p) => p[2] !== null).map((p) => [p[0], p[2]]), color: "var(--secondary-text-color)", opacity: 0.35 },
          { line: cop, color: "var(--success-color, #43a047)", width: 3, label: `COP at ${sp} °C inside` },
        ],
      }) : el("p", { class: "muted" }, "No COP data."),
      el("p", { class: "muted legend-note" }, "Dots: days from the history (coloured: inside temperature within 0.25 °C of the selected one). Shaded: the outside temperatures in the data."),
      el("h3", {}, `Per outside temperature at ${sp} °C inside`),
      el("table", { class: "curve-table" },
        el("tr", {}, el("th", {}, "Outside"), el("th", { class: "value" }, "Water"), el("th", { class: "value" }, "COP"), el("th", { class: "value" }, "Average kW")),
        xs.map((x, i) => [x, i]).filter(([x]) => x % 2 === 0).map(([x, i]) => el("tr", {},
          el("td", {}, `${x} °C`),
          el("td", { class: "value" }, fmt(model.water[key][i], "°C")),
          el("td", { class: "value" }, fmt(model.cop[key][i])),
          el("td", { class: "value" }, model.power[i] === null ? "–" : `${(model.power[i] / 1000).toFixed(2)} kW`)))),
    );
    return card;
  }

  // ------------------------------------------------------------------------------------------ solar

  _solarCard(wide = false) {
    const so = (this._status || {}).solar || {};
    if (!so.enabled && !wide) return null;
    const row = (label, value) => el("div", { class: "row" }, el("span", { class: "label" }, label), el("span", {}, value));
    const stage = { off: "off", normal: "full power", boiler: "heating the boiler", battery: "battery charging", limit: "limiting" }[so.stage] || so.stage;
    const watts = (v) => (v === null || v === undefined ? "–" : v < 0 ? `export ${fmt(-v, "W")}` : `import ${fmt(v, "W")}`);
    return el("div", { class: `card ${wide ? "wide" : ""}` }, el("h2", {}, "Solar limit now"),
      !so.enabled ? el("p", { class: "muted" }, "Off (settings below).") : null,
      so.enabled ? [
        row("Return price", so.price === null || so.price === undefined ? "–" : `€ ${so.price.toFixed(3)}${so.low_price ? " (low)" : ""}`),
        row("Now", stage),
        row("Inverter limit", fmt(so.current_limit, "%")),
        row("Grid", watts(so.grid_import)),
        so.boost ? row("Heat pump", "boost with the surplus") : null,
        so.next_cycle ? row("Next change", so.next_cycle.slice(11, 16)) : null,
        el("div", { class: "muted" }, fmt(so.reason)),
      ] : null);
  }

  // ------------------------------------------------------------------------------------------ learning

  _title(param) {
    return { level: "Lowering level", change: "Change time", boost: "Boosts", curve: "Water temperature offset" }[param] || param;
  }

  _useVariant(result, label) {
    const v = result.variants.find((x) => x.label === label);
    if (!v) return;
    Object.assign(this._draft, v.set);
    this._message = { error: false, text: `${result.title}: ${label} put in the settings. Press Save to use it.` };
    this._render();
  }

  _resultTable(result, live) {
    const best = result.best;
    const variants = live
      ? (result.variants_planned || []).map((label) => result.variants.find((v) => v.label === label) || { label, days: 0, useful_days: 0 })
      : result.variants;
    return el("div", { class: "scroll" },
      el("table", { class: "results" },
        el("tr", {}, el("th", {}, "Value"), el("th", { class: "value" }, "Days (useful)"), el("th", { class: "value" }, "€ per degree day"),
          el("th", { class: "value" }, "kWh per degree day"), el("th", { class: "value" }, "Warm on time"), el("th", { class: "value" }, "Starts per day"),
          el("th", { class: "value" }, "Calm"), el("th", { class: "value" }, "Score per degree day"), el("th", {})),
        variants.map((v) => el("tr", { class: v.label === best ? "best" : "" },
          el("td", {}, v.label, v.label === best ? " ★" : ""),
          el("td", { class: "value" }, `${v.days} (${v.useful_days})`),
          el("td", { class: "value" }, v.cost_per_degree_day == null ? "–" : `€ ${v.cost_per_degree_day.toFixed(3)}`),
          el("td", { class: "value" }, fmt(v.kwh_per_degree_day)),
          el("td", { class: "value" }, v.comfort == null ? "–" : `${Math.round(v.comfort * 100)} %`),
          el("td", { class: "value" }, v.starts_per_day == null ? "–" : `${fmt(v.starts_per_day)}${v.short_per_day ? ` (${fmt(v.short_per_day)} short)` : ""}`),
          el("td", { class: "value" }, v.calm == null ? "–" : `${Math.round(v.calm * 100)} %`),
          el("td", { class: "value" }, v.score_per_degree_day == null ? "–" : `€ ${v.score_per_degree_day.toFixed(3)}`),
          el("td", {}, !live && v.set && Object.keys(v.set).length && !v.current
            ? el("button", { onclick: () => this._useVariant(result, v.label) }, "Use") : null)))),
      el("p", { class: "muted" }, result.reason ? `${best ? `Best: ${best}. ` : ""}${result.reason}${result.applied ? " (saved as setting)" : ""}.` : ""));
  }

  _download(name, text, type) {
    const a = el("a", { href: URL.createObjectURL(new Blob([text], { type })), download: name });
    this.shadowRoot.append(a);
    a.click();
    a.remove();
  }

  _learningView() {
    const ln = (this._status || {}).learning || {};
    const log = this._log || {};
    const stamp = new Date().toISOString().slice(0, 10);
    const status = el("div", { class: "card wide" }, el("h2", {}, "Results"),
      !ln.enabled ? el("p", { class: "muted" }, "Experiments are off (settings below). Days are logged anyway.") : null,
      ln.enabled && !(ln.items || []).length ? el("p", { class: "note" }, "Nothing to try: check at least one 'Try' below (boost needs at least one boost on).") : null,
      ln.today ? el("p", {}, el("b", {}, "Today: "), `${this._title(ln.today.param)} ${ln.today.label}`,
        ln.today.stopped ? " (stopped, this day does not count)" : !ln.today.whole_day ? " (started during the day, this day does not count)" : "") : null,
      ln.running ? el("div", {}, el("h3", {}, `Running: ${ln.running.title}, since ${ln.running.run}`), this._resultTable(ln.running, true)) : null,
      Object.values(ln.results || {}).map((r) => el("div", {}, el("h3", {}, `${r.title}: finished ${r.finished || ""}`), this._resultTable(r, false))),
      el("p", { class: "muted legend-note" }, `Degree days: below ${fmt(ln.limit, "°C")} outside (the heating limit from the History). `
        + "Calm: days with few compressor starts and no short cycles. Score: electricity plus the cost per start, per degree day; the best value has the lowest score. "
        + "Useful days: a whole day with the value, enough heating, and for the away/work temperatures and change time a work or away period."));

    const rows = (log.days || []).slice(-60).reverse();
    const days = el("div", { class: "card wide" }, el("h2", {}, "Day log"),
      el("div", { class: "buttons" },
        el("button", { disabled: !log.csv, onclick: () => this._download(`home-heating-days-${stamp}.csv`, log.csv, "text/csv") }, "Download CSV"),
        el("button", { disabled: !log.days, onclick: () => { const { csv, ...rest } = log; this._download(`home-heating-log-${stamp}.json`, JSON.stringify(rest, null, 1), "application/json"); } }, "Download JSON"),
        el("button", { onclick: () => this._loadLog() }, "Refresh"),
        el("button", { disabled: !this._settings.github_repo, onclick: async () => { await this._action("upload", "Upload to GitHub"); } }, "Upload now")),
      ln.upload && ln.upload.time ? el("p", { class: ln.upload.ok ? "muted" : "warn" }, `${ln.upload.time.slice(0, 16).replace("T", " ")}: ${ln.upload.message}`) : null,
      log.error ? el("p", { class: "warn" }, log.error) : null,
      rows.length ? el("div", { class: "scroll" }, el("table", { class: "days" },
        el("tr", {}, ["Date", "Outside", "Inside", "Water calc", "Water HP", "kWh", "Cost", "Starts", "Lowered h", "Boost h", "Change h", "Export kWh", "Export €", "Limited h", "Experiment", "Useful", "Warm"]
          .map((h, i) => el("th", { class: i ? "value" : "" }, h))),
        rows.map((r) => el("tr", {},
          el("td", {}, r.date),
          el("td", { class: "value" }, fmt(r.outside_avg)),
          el("td", { class: "value" }, fmt(r.inside_avg)),
          el("td", { class: "value" }, fmt(r.water_calc_avg)),
          el("td", { class: "value", title: (r.settings || {}).writes_water_temp ? "written by Home Heating" : "not written by Home Heating" },
            `${fmt(r.water_hp_avg)}${(r.settings || {}).writes_water_temp ? "" : " *"}`),
          el("td", { class: "value" }, fmt(r.kwh)),
          el("td", { class: "value", title: r.priced_share < 0.9 ? "mostly the fixed price: no price from the price sensor" : "" },
            `€ ${(r.cost || 0).toFixed(2)}${r.priced_share !== null && r.priced_share < 0.9 ? " *" : ""}`),
          el("td", { class: "value" }, `${fmt(r.starts)}${r.short_cycles ? ` (${r.short_cycles} short)` : ""}`),
          el("td", { class: "value" }, fmt(r.lowered_h)),
          el("td", { class: "value" }, fmt(r.boost_h)),
          el("td", { class: "value" }, fmt((r.settings || {}).change_hours)),
          el("td", { class: "value" }, fmt(r.export_kwh)),
          el("td", { class: "value" }, `€ ${(r.export_cost || 0).toFixed(2)}`),
          el("td", { class: "value" }, fmt(r.solar_limited_h)),
          el("td", { class: "value" }, r.variant ? `${this._title(r.experiment)}: ${r.variant}` : "–"),
          el("td", { class: "value" }, r.useful === null || r.useful === undefined ? "–" : r.useful ? "yes" : "no"),
          el("td", { class: "value" }, r.warm_on_time === null || r.warm_on_time === undefined ? "–" : r.warm_on_time ? "yes" : "no"))))) 
        : el("p", { class: "muted" }, log.days ? "No days logged yet." : "Loading…"),
      el("p", { class: "muted legend-note" }, "The last 60 days. Water calc: what Home Heating calculates; Water HP: the "
        + "heat pump's water target while running (* not written by Home Heating that day). Cost *: mostly the fixed "
        + "price, the price sensor gave no price. The downloads have all days, with all settings that were used."));
    return [status, days];
  }

  // Paragraphs separated by an empty line; lines starting with "- " become a list
  _helpText(text) {
    return el("div", { class: "section-help" }, text.split("\n\n").map((block) => {
      const lines = block.split("\n");
      const items = lines.filter((l) => l.startsWith("- "));
      const intro = lines.filter((l) => !l.startsWith("- "));
      return el("div", {},
        intro.length ? el("p", {}, intro.join(" ")) : null,
        items.length ? el("ul", {}, items.map((l) => el("li", {}, l.slice(2)))) : null);
    }));
  }

  _set(key, value) {
    this._draft[key] = value;
    this._message = null;
    this._renderMessage();
  }

  _field(f) {
    const value = this._draft[f.key];
    let input;
    switch (f.type) {
      case "bool":
        input = el("input", { type: "checkbox", checked: !!value, onchange: (e) => this._set(f.key, e.target.checked) });
        break;
      case "number":
        input = el("input", { type: "number", value, min: f.min, max: f.max, step: f.step ?? "any",
          onchange: (e) => this._set(f.key, e.target.value === "" ? f.default : Number(e.target.value)) });
        break;
      case "time":
        input = el("input", { type: "time", value, onchange: (e) => this._set(f.key, e.target.value) });
        break;
      case "select":
      case "weekday": {
        const options = f.type === "weekday" ? Object.entries(WEEKDAYS) : f.options.map((o) => [o, o]);
        const numeric = typeof options[0][0] === "number";
        input = el("select", { onchange: (e) => this._set(f.key, numeric ? Number(e.target.value) : e.target.value) },
          options.map(([v, label]) => el("option", { value: v, selected: v === value }, label)));
        break;
      }
      case "entity":
        input = this._entityInput(f, value, (v) => this._set(f.key, v));
        break;
      case "entities":
        input = this._entitiesInput(f);
        break;
      case "entity_list":
        input = this._entitiesInput(f, false);
        break;
      case "table":
        input = this._tableInput(f);
        break;
      case "secret":
        input = el("input", { type: "password", value: value ?? "", autocomplete: "new-password", placeholder: "not set",
          onfocus: (e) => { if (e.target.value === "********") e.target.value = ""; },
          onblur: (e) => { if (e.target.value === "" && value === "********") e.target.value = value; },
          onchange: (e) => this._set(f.key, e.target.value) });
        break;
      default:
        input = el("input", { type: "text", value: value ?? "", onchange: (e) => this._set(f.key, e.target.value) });
    }
    // only works while the checkbox it needs is on: greyed out, with the reason
    const needs = f.requires && !this._draft[f.requires];
    if (f.type === "bool" && this._sections.some((s) => s.fields.some((g) => g.requires === f.key))) {
      input.addEventListener("change", () => this._renderContent());
    }
    return el("div", { class: `field ${f.type} ${f.requires ? "sub" : ""} ${needs ? "inactive" : ""}` },
      el("label", {}, f.label, f.unit ? el("span", { class: "unit" }, ` (${f.unit})`) : null),
      el("div", { class: "control" }, input,
        needs ? el("div", { class: "help" }, `Only works while '${this._label(f.requires)}' is on.`) : null,
        f.help ? el("div", { class: "help" }, f.help) : null));
  }

  _entityIds(domains) {
    return Object.keys(this._hass.states).filter((id) => !domains || domains.includes(id.split(".")[0])).sort();
  }

  _entityInput(f, value, onchange) {
    const listId = `list-${f.key}`;
    const state = value ? this._hass.states[value] : null;
    return el("span", { class: "entity" },
      el("input", { type: "text", value: value || "", list: listId, placeholder: "entity_id",
        onchange: (e) => { onchange(e.target.value.trim()); this._renderContent(); } }),
      el("datalist", { id: listId }, this._entityIds(f.domains).map((id) => el("option", { value: id }))),
      value ? el("span", { class: state ? "muted" : "warn" }, state ? ` ${state.state}${state.attributes.unit_of_measurement ? " " + state.attributes.unit_of_measurement : ""}` : " does not exist") : null);
  }

  _entitiesInput(f, roles = true) {
    const list = [...(this._draft[f.key] || [])];
    const update = (newList) => { this._set(f.key, newList); this._renderContent(); };
    return el("div", { class: "entities" },
      list.map((id, i) => el("div", { class: "entity-row" },
        roles ? el("span", { class: "role" }, i === 0 ? "master" : `backup ${i}`) : null,
        this._entityInput({ ...f, key: `${f.key}-${i}` }, id, (v) => { const n = [...list]; n[i] = v; update(n.filter(Boolean)); }),
        !roles && f.key === "weather_temperature_sensors" ? this._createdSensor(id) : null,
        roles && i > 0 ? el("button", { title: "Make master", onclick: () => { const n = [...list]; n.splice(i, 1); n.unshift(id); update(n); } }, "▲ master") : null,
        el("button", { title: "Remove", onclick: () => { const n = [...list]; n.splice(i, 1); update(n); } }, "✕"))),
      el("button", { onclick: () => update([...list, ""]) }, !roles ? "+ add" : list.length ? "+ backup sensor" : "+ sensor"));
  }

  _createdSensor(weather) {
    const created = ((this._status || {}).weather_sensors || {})[weather];
    if (!weather) return null;
    if (!created) return el("span", { class: "muted" }, " → sensor is created after saving");
    const st = this._hass.states[created];
    return el("span", { class: "created" }, " → creates ", el("b", {}, created),
      st ? el("span", { class: "muted" }, ` (${st.state}${st.attributes.unit_of_measurement ? " " + st.attributes.unit_of_measurement : ""})`) : null);
  }

  _tableInput(f) {
    const rows = structuredClone(this._draft[f.key] || []);
    const update = (newRows) => { this._set(f.key, newRows); this._renderContent(); };
    const cell = (i, key) => el("input", { type: "number", step: "any", value: rows[i][key],
      onchange: (e) => { rows[i][key] = Number(e.target.value); this._set(f.key, structuredClone(rows)); } });
    return el("div", {},
      el("table", { class: "points" },
        el("tr", {}, el("th", {}, "Outside °C"), el("th", {}, "Water °C"), el("th", {})),
        rows.map((r, i) => el("tr", {}, el("td", {}, cell(i, "outside")), el("td", {}, cell(i, "water")),
          el("td", {}, el("button", { onclick: () => { rows.splice(i, 1); update(rows); } }, "✕"))))),
      el("button", { onclick: () => update([...rows, { outside: (rows.at(-1)?.outside ?? 0) + 5, water: rows.at(-1)?.water ?? 30 }]) }, "+ point"));
  }
}

// ------------------------------------------------------------------------------------------ chart

const SVG = "http://www.w3.org/2000/svg";

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) node.setAttribute(k, v);
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;  // 0 is a value: keep it
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

// series: { line: [[x, y]] } or { dots: [[x, y]] }, with color, width, dash, opacity, label
function chart({ x, series, xLabel, yLabel, band, xStep = 5 }) {
  const W = 640, H = 300, L = 58, R = 12, T = 12, B = 34;
  const ys = series.flatMap((s) => (s.line || s.dots || []).filter(([px]) => px >= x[0] && px <= x[1]).map(([, y]) => y)).filter((y) => y !== null && Number.isFinite(y));
  if (!ys.length) return el("p", { class: "muted" }, "No data.");
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = Math.max((y1 - y0) * 0.08, 0.5);
  const positive = y0 >= 0;
  y0 = Math.floor(y0 - pad); y1 = Math.ceil(y1 + pad);
  if (positive) y0 = Math.max(y0, 0);  // power, COP: no axis below 0
  const sx = (v) => L + ((v - x[0]) / (x[1] - x[0])) * (W - L - R);
  const sy = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);
  const grid = [];
  for (let v = Math.ceil(x[0] / xStep) * xStep; v <= x[1]; v += xStep) {
    grid.push(svg("line", { x1: sx(v), x2: sx(v), y1: T, y2: H - B, class: "grid" }),
      svg("text", { x: sx(v), y: H - B + 16, "text-anchor": "middle", class: "tick" }, v));
  }
  // a round step: 1, 2, 5, 10, 20, 50, ... giving about 6 lines
  const raw = Math.max((y1 - y0) / 6, 1e-9);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((f) => f * mag).find((v) => v >= raw);
  y0 = Math.floor(y0 / step) * step;
  y1 = Math.ceil(y1 / step) * step;
  for (let v = y0; v <= y1 + step / 1000; v += step) {
    grid.push(svg("line", { x1: L, x2: W - R, y1: sy(v), y2: sy(v), class: "grid" }),
      svg("text", { x: L - 6, y: sy(v) + 4, "text-anchor": "end", class: "tick" }, Number(v.toFixed(6))));
  }
  const clip = (pts) => pts.filter(([px, py]) => px >= x[0] && px <= x[1] && py !== null && Number.isFinite(py));
  const drawn = series.map((s) => {
    if (s.line) {
      const pts = clip(s.line);
      if (pts.length < 2) return null;
      return svg("polyline", { points: pts.map(([px, py]) => `${sx(px)},${sy(py)}`).join(" "), fill: "none",
        stroke: s.color, "stroke-width": s.width || 2, "stroke-dasharray": s.dash, "stroke-linejoin": "round" });
    }
    return svg("g", { fill: s.color, "fill-opacity": s.opacity ?? 0.6 },
      clip(s.dots || []).map(([px, py]) => svg("circle", { cx: sx(px), cy: sy(py), r: 3 })));
  });
  const shade = band ? svg("rect", { x: sx(Math.max(band[0], x[0])), y: T, width: Math.max(sx(Math.min(band[1], x[1])) - sx(Math.max(band[0], x[0])), 0),
    height: H - T - B, class: "band" }) : null;
  const plot = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img" },
    shade, grid, drawn,
    svg("text", { x: (L + W - R) / 2, y: H - 4, "text-anchor": "middle", class: "axis" }, xLabel),
    svg("text", { x: 12, y: (T + H - B) / 2, "text-anchor": "middle", class: "axis", transform: `rotate(-90 12 ${(T + H - B) / 2})` }, yLabel));
  const legend = el("div", { class: "legend" }, series.filter((s) => s.label).map((s) =>
    el("span", {}, el("i", { style: `border-top: ${s.width || 2}px ${s.dash ? "dashed" : "solid"} ${s.color}` }), s.label)));
  return el("div", { class: "chart-wrap" }, plot, legend);
}

const STYLE = `
  :host { display: block; background: var(--primary-background-color); color: var(--primary-text-color); min-height: 100vh;
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .header { background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff);
    padding: 12px 16px 0; position: sticky; top: 0; z-index: 2; }
  .title { font-size: 20px; margin-bottom: 8px; }
  .tabs { display: flex; gap: 4px; overflow-x: auto; }
  .tab { background: none; border: none; color: inherit; opacity: .75; padding: 8px 12px; cursor: pointer; font-size: 14px;
    border-bottom: 2px solid transparent; white-space: nowrap; }
  .tab.active { opacity: 1; border-bottom-color: currentColor; }
  .content { padding: 16px; max-width: 1200px; margin: 0 auto; box-sizing: border-box; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(340px, 100%), 1fr)); gap: 16px; }
  .card { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); padding: 16px;
    box-shadow: var(--ha-card-box-shadow, none); border: 1px solid var(--divider-color); min-width: 0; overflow-wrap: anywhere; }
  .card.wide { max-width: 900px; margin: 0 auto; }
  h2 { font-size: 16px; margin: 0 0 12px; font-weight: 500; }
  .row { display: flex; justify-content: space-between; gap: 12px; padding: 3px 0; }
  .row > span:last-child { text-align: right; }
  .row > .label { flex: 0 0 auto; max-width: 50%; }
  .label, .muted, .help, .unit { color: var(--secondary-text-color); }
  .help { font-size: 12px; margin-top: 4px; }
  .note { margin-top: 8px; padding: 8px; border-radius: 6px; background: var(--secondary-background-color); font-size: 13px; }
  .warn { color: var(--warning-color, #ffa600); }
  .badge { color: #fff; border-radius: 10px; padding: 1px 8px; font-size: 12px; }
  .problem { padding: 4px 0; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--divider-color); vertical-align: middle; }
  table.points { width: auto; }
  th.value, td.value { white-space: nowrap; text-align: right; padding-right: 12px; }
  td.source { overflow-wrap: anywhere; font-size: 12px; }
  table.points input { width: 80px; }
  .field { display: grid; grid-template-columns: minmax(180px, 1fr) 2fr; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--divider-color); }
  .field label { padding-top: 6px; }
  input, select, button { font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color);
    border: 1px solid var(--divider-color); border-radius: 6px; padding: 6px 8px; }
  input[type=checkbox] { width: 18px; height: 18px; }
  input[type=text] { width: min(420px, 100%); box-sizing: border-box; }
  button { cursor: pointer; }
  button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  .entity-row { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; }
  .created { font-size: 13px; }
  .stack { display: flex; flex-direction: column; gap: 16px; max-width: 900px; margin: 0 auto; }
  .stack > .card.wide { width: 100%; box-sizing: border-box; }
  h3 { font-size: 14px; font-weight: 500; margin: 16px 0 6px; }
  .setpoint { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .notes { color: var(--secondary-text-color); font-size: 13px; padding-left: 20px; margin: 10px 0; }
  .chart { width: 100%; height: auto; display: block; }
  .chart .grid { stroke: var(--divider-color); stroke-width: 1; }
  .chart .band { fill: var(--primary-color); fill-opacity: 0.06; }
  .chart .tick, .chart .axis { fill: var(--secondary-text-color); font-size: 12px; }
  .legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 13px; color: var(--secondary-text-color); margin-top: 4px; }
  .legend i { display: inline-block; width: 22px; margin-right: 6px; vertical-align: middle; }
  .legend-note { font-size: 12px; }
  table.curve-table { max-width: 420px; }
  .field.sub { padding-left: 24px; }
  .field.inactive { opacity: .5; }
  details.how { margin-bottom: 8px; }
  details.how summary { cursor: pointer; color: var(--primary-color); margin-bottom: 6px; }
  tr.best td { font-weight: 500; }
  .scroll { overflow-x: auto; }
  table.days td, table.days th, table.results th, table.results td:first-child, table.results button { white-space: nowrap; }
  .section-help { color: var(--secondary-text-color); font-size: 14px; line-height: 1.45; margin-bottom: 8px; }
  .section-help p { margin: 0 0 6px; }
  .section-help ul { margin: 0 0 10px; padding-left: 20px; }
  .section-help li { margin-bottom: 3px; }
  .role { width: 70px; font-size: 12px; color: var(--secondary-text-color); }
  .buttons { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
  .message-area { position: sticky; top: 88px; z-index: 1; padding: 0 16px; }
  .message { margin: 8px auto 0; max-width: 1200px; padding: 8px 12px; border-radius: 6px; background: var(--secondary-background-color); }
  .message.error { background: var(--error-color, #db4437); color: #fff; }
  .savebar { margin: 8px auto 0; max-width: 1200px; display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 6px;
    background: var(--card-background-color); border: 1px solid var(--primary-color); }
  .footer { grid-column: 1 / -1; font-size: 12px; }
  @media (max-width: 600px) {
    .field { grid-template-columns: 1fr; }
    .content { padding: 12px; }
    .entity-row .entity { flex: 1 1 100%; }
  }
`;

customElements.define("home-heating-panel", HomeHeatingPanel);
