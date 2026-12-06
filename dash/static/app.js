/* Tent live dashboard. Vanilla JS, 5s poll, rAF-smoothed gauges. Read-only Now view. */
(() => {
  const HISTORY = 90;
  const POLL_MS = 5000;
  const W = "grow_controller_4x4_";
  const TABS = [
    ["now", "NOW"],
    ["water", "WATER"],
    ["decisions", "DECISIONS"],
    ["shadow", "SHADOW"],
    ["guard", "GUARD"],
    ["live", "LIVE LOG"],
    ["chat", "CHAT"],
  ];

  const $ = (id) => document.getElementById(id);
  const state = {
    tab: (location.hash || "#now").slice(1) || "now",
    snap: null,
    chat: [],
    hist: { t4t: [], t4r: [], t2t: [], t2r: [] },
  };
  const gauges = new Map();

  if (new URLSearchParams(location.search).get("embed")) document.body.classList.add("embed");

  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function getCss(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
  function push(arr, v) {
    if (v == null || isNaN(v)) return arr;
    arr.push(v);
    if (arr.length > HISTORY) arr.shift();
    return arr;
  }
  function fmt(v, d = 1) {
    if (v == null || v === "unknown" || v === "unavailable" || v === "") return "—";
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(d) : String(v);
  }
  function num(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  function ent(id) {
    return (state.snap && state.snap.entities && state.snap.entities[id]) || {};
  }
  function ev(id) { return ent(id).state; }
  function esc(v) {
    if (v == null) return "";
    return String(v).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
  }
  function clsTemp(t) {
    t = +t;
    if (!Number.isFinite(t)) return "";
    if (t < 68 || t > 84) return "hot";
    if (t < 72 || t > 80) return "warn-c";
    return "ok-c";
  }
  function clsRH(r) {
    r = +r;
    if (!Number.isFinite(r)) return "";
    if (r < 40 || r > 72) return "hot";
    if (r < 50 || r > 65) return "warn-c";
    return "ok-c";
  }
  function clsSoil(v) {
    v = +v;
    if (!Number.isFinite(v) || v <= 0) return "";
    if (v < 25) return "hot";
    if (v < 30) return "warn-c";
    return "ok-c";
  }
  function clsBatt(v) {
    v = +v;
    if (!Number.isFinite(v)) return "";
    if (v < 20) return "hot";
    if (v < 25) return "warn-c";
    return "ok-c";
  }
  function bandColor(v, good, warn, min, max) {
    // good/warn are [lo, hi] inclusive; outside warn -> red, outside good -> amber
    const cyan = getCss("--cyan") || "#00f6ff";
    const lime = getCss("--lime") || "#b8ff3c";
    const amber = getCss("--amber") || "#ffb020";
    const red = getCss("--red") || "#ff3b5c";
    if (v == null || isNaN(v)) return cyan;
    if (v < warn[0] || v > warn[1]) return red;
    if (v < good[0] || v > good[1]) return amber;
    return lime;
  }
  function soilColor(v) {
    const lime = getCss("--lime") || "#b8ff3c";
    const amber = getCss("--amber") || "#ffb020";
    const red = getCss("--red") || "#ff3b5c";
    const cyan = getCss("--cyan") || "#00f6ff";
    if (v == null || isNaN(v)) return cyan;
    if (v < 25) return red;
    if (v < 30) return amber;
    return lime;
  }
  function battColor(v) {
    const lime = getCss("--lime") || "#b8ff3c";
    const amber = getCss("--amber") || "#ffb020";
    const red = getCss("--red") || "#ff3b5c";
    const cyan = getCss("--cyan") || "#00f6ff";
    if (v == null || isNaN(v)) return cyan;
    if (v < 20) return red;
    if (v < 25) return amber;
    return lime;
  }

  /* ---------- Gauges ---------- */
  function makeGauge(el, opts) {
    const {
      label = "",
      min = 0,
      max = 100,
      unit = "%",
      decimals = 0,
      colorFn,
    } = opts;
    const ns = "http://www.w3.org/2000/svg";
    el.innerHTML = "";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 120 112");
    const cx = 60, cy = 62, r = 44;
    const start = Math.PI * 0.75;
    const end = Math.PI * 2.25;
    const arcLen = end - start;
    function pt(a) { return [cx + r * Math.cos(a), cy + r * Math.sin(a)]; }
    function describe(a0, a1) {
      const large = a1 - a0 > Math.PI ? 1 : 0;
      const [x0, y0] = pt(a0);
      const [x1, y1] = pt(a1);
      return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
    }
    const track = document.createElementNS(ns, "path");
    track.setAttribute("class", "track");
    track.setAttribute("d", describe(start, end));
    track.setAttribute("stroke-width", "8");
    svg.appendChild(track);
    for (let i = 0; i <= 10; i++) {
      const a = start + (arcLen * i) / 10;
      const inner = r - (i % 5 === 0 ? 8 : 5);
      const t1 = [cx + inner * Math.cos(a), cy + inner * Math.sin(a)];
      const t2 = [cx + (r - 1) * Math.cos(a), cy + (r - 1) * Math.sin(a)];
      const tick = document.createElementNS(ns, "line");
      tick.setAttribute("x1", t1[0].toFixed(1));
      tick.setAttribute("y1", t1[1].toFixed(1));
      tick.setAttribute("x2", t2[0].toFixed(1));
      tick.setAttribute("y2", t2[1].toFixed(1));
      tick.setAttribute("stroke", "rgba(0,246,255,0.28)");
      tick.setAttribute("stroke-width", i % 5 === 0 ? "1.4" : "0.8");
      svg.appendChild(tick);
    }
    const arc = document.createElementNS(ns, "path");
    arc.setAttribute("class", "arc");
    arc.setAttribute("stroke-width", "8");
    arc.setAttribute("stroke", "#00f6ff");
    svg.appendChild(arc);
    const val = document.createElementNS(ns, "text");
    val.setAttribute("class", "g-val");
    val.setAttribute("x", "60");
    val.setAttribute("y", "64");
    val.setAttribute("text-anchor", "middle");
    val.textContent = "—";
    svg.appendChild(val);
    const unitEl = document.createElementNS(ns, "text");
    unitEl.setAttribute("class", "g-unit");
    unitEl.setAttribute("x", "60");
    unitEl.setAttribute("y", "78");
    unitEl.setAttribute("text-anchor", "middle");
    unitEl.textContent = unit;
    svg.appendChild(unitEl);
    const lab = document.createElementNS(ns, "text");
    lab.setAttribute("class", "g-label");
    lab.setAttribute("x", "60");
    lab.setAttribute("y", "106");
    lab.setAttribute("text-anchor", "middle");
    lab.textContent = label;
    svg.appendChild(lab);
    el.appendChild(svg);
    const g = {
      el, min, max, unit, decimals, colorFn,
      display: 0, target: 0, has: false,
      set(v) {
        if (v == null || isNaN(v)) return;
        this.target = Number(v);
        this.has = true;
      },
      tick() {
        if (!this.has) return;
        this.display = lerp(this.display, this.target, 0.18);
        const pct = clamp((this.display - this.min) / (this.max - this.min || 1), 0, 1);
        const a1 = start + arcLen * pct;
        arc.setAttribute("d", pct <= 0.002 ? "" : describe(start, a1));
        const col = this.colorFn ? this.colorFn(this.display) : (getCss("--cyan") || "#00f6ff");
        arc.setAttribute("stroke", col);
        arc.style.color = col;
        const shown = this.decimals === 0 ? Math.round(this.display) : this.display.toFixed(this.decimals);
        val.textContent = shown;
        val.setAttribute("fill", col);
      },
    };
    gauges.set(el, g);
    return g;
  }

  function drawSpark(canvas, data, color, minHint, maxHint) {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cssW = canvas.clientWidth || canvas.width || 280;
    const cssH = canvas.clientHeight || canvas.height || 52;
    const w = Math.max(1, Math.floor(cssW * dpr));
    const h = Math.max(1, Math.floor(cssH * dpr));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    if (!data.length) return;
    const max = Math.max(maxHint != null ? maxHint : -Infinity, ...data);
    const min = Math.min(minHint != null ? minHint : Infinity, ...data);
    const span = Math.max(max - min, 1e-6);
    const pad = 2 * dpr;
    ctx.beginPath();
    data.forEach((v, i) => {
      const x = pad + (i / Math.max(HISTORY - 1, 1)) * (w - pad * 2);
      const y = h - pad - ((v - min) / span) * (h - pad * 2);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color || "#00f6ff";
    ctx.lineWidth = 1.4 * dpr;
    ctx.shadowColor = color || "#00f6ff";
    ctx.shadowBlur = 6 * dpr;
    ctx.stroke();
  }

  /* ---------- Nav / clock ---------- */
  function nav() {
    const n = $("nav");
    n.innerHTML = TABS.map(([id, l]) => `<button data-id="${id}" class="${state.tab === id ? "on" : ""}">${l}</button>`).join("");
    n.onclick = (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      state.tab = b.dataset.id;
      location.hash = state.tab;
      showTab();
      refresh();
    };
  }
  function showTab() {
    nav();
    const now = $("view-now");
    const aux = $("view-aux");
    if (state.tab === "now") {
      now.classList.remove("hide");
      aux.classList.remove("show");
      aux.innerHTML = "";
      return;
    }
    now.classList.add("hide");
    aux.classList.add("show");
    if (state.tab === "decisions") {
      aux.innerHTML = `<div class="grid2">
        <section class="card"><div class="card-head"><h2>4x4 DECISIONS</h2></div><div id="d4">Loading…</div></section>
        <section class="card"><div class="card-head"><h2>2x2 DECISIONS</h2></div><div id="d2">Loading…</div></section>
      </div>`;
    } else if (state.tab === "shadow") {
      aux.innerHTML = `<section class="card"><div class="card-head"><h2>SHADOW MODEL VS ACTUAL</h2><div class="meta">~25 MIN LATER</div></div>
        <div class="note">Predicted canopy versus the 1-minute sampler. Empty actuals mean 25 minutes have not passed yet.</div>
        <div id="sh">Loading…</div></section>`;
    } else if (state.tab === "guard") {
      aux.innerHTML = `<section class="card"><div class="card-head"><h2>LOOP HEARTBEAT · WRITER LOCK · GUARD</h2></div><div id="gu">Loading…</div></section>`;
    } else if (state.tab === "live") {
      aux.innerHTML = `<section class="card"><div class="card-head"><h2>LIVE LOG</h2></div><div class="scroll live" id="lv">Loading…</div></section>`;
    } else if (state.tab === "water") {
      aux.innerHTML = waterForm();
      wireWater();
    } else if (state.tab === "chat") {
      aux.innerHTML = `<section class="card"><div class="card-head"><h2>CHAT WITH THE TENT AI</h2></div>
        <div class="help" id="help"></div>
        <div id="chatlog"></div>
        <div class="row-chat"><input id="cmd" placeholder="Try: status" autocomplete="off"/><button id="send" type="button">SEND</button></div>
        <div style="margin-top:8px">
          ${["status","explain","help","pause 30 min","resume","set 2x2 fan 2","set 2x2 humidifier target 55","water 4x4 2L","last watering"].map((c) => `<button class="chip" type="button" data-c="${c}">${c}</button>`).join("")}
        </div>
      </section>`;
      $("send").onclick = sendChat;
      $("cmd").onkeydown = (e) => { if (e.key === "Enter") sendChat(); };
      document.querySelectorAll(".chip").forEach((b) => b.onclick = () => { $("cmd").value = b.dataset.c; sendChat(); });
      paintChat();
    }
  }

  function tickClock() {
    const el = $("clock-val");
    if (!el) return;
    const now = new Date();
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).formatToParts(now);
    const get = (t) => (parts.find((p) => p.type === t) || {}).value || "00";
    el.textContent = `${get("hour")}:${get("minute")}:${get("second")}`;
  }

  /* ---------- Failover pills ---------- */
  function setPill(id, tone, text, title) {
    const el = $(id);
    if (!el) return;
    el.classList.remove("ok", "warn", "bad", "active");
    if (tone) el.classList.add(tone);
    const v = el.querySelector(".val");
    if (v) v.textContent = text;
    if (title) el.title = title;
  }
  function paintPills() {
    const s = state.snap || {};
    const fo = s.failover || {};
    const loop = fo.loop || {};
    const step = fo.stepin || {};
    const pi = fo.autopilot || {};
    setPill("pill-loop", loop.tone || (loop.ok ? "ok" : "warn"), loop.label || "—", loop.detail || "Small rig tent loops");
    setPill("pill-stepin", step.tone || "", step.label || "—", step.detail || "Main rig step-in");
    setPill("pill-pi", pi.tone || "", pi.label || "—", pi.detail || "Pi autopilot");
    if (s.ok) setPill("pill-ha", "ok", "LIVE", "Home Assistant reachable");
    else setPill("pill-ha", "bad", s.ha_error || "DOWN", "Home Assistant not reachable");
  }

  function stat(k, v, cls) {
    return `<span><span class="k">${k}</span><span class="v ${cls || ""}">${v}</span></span>`;
  }
  function soilRows(temp, batt) {
    const bt = num(batt);
    const cls = bt == null ? "" : (bt < 20 ? "crit" : bt < 25 ? "warn" : "");
    const w = bt == null ? 0 : clamp(bt, 0, 100);
    return `<div class="temp-row"><span class="k">TEMP</span><span class="v">${fmt(temp)}°F</span></div>
      <div class="temp-row"><span class="k">BATT</span><div class="bar ${cls}"><i style="width:${w}%"></i></div><span class="v ${clsBatt(batt)}">${fmt(batt, 0)}%</span></div>`;
  }


  function prettyStage(s) {
    s = String(s || "").replace(/_/g, " ").trim();
    s = s.replace(/(\d+)\s+(\d+)\s*$/, "$1/$2");
    return s.toUpperCase();
  }
  function paintNow() {
    const s = state.snap;
    if (!s) return;
    const loc = s.local || {};

    const t4 = ev(`sensor.${W}probe_sensor_probe_temperature`);
    const rh4 = ev(`sensor.${W}probe_sensor_probe_humidity`);
    const vpd4 = ev(`sensor.${W}probe_sensor_probe_vpd`);
    const co2 = ev(`sensor.${W}co2_light_sensor_co2`);
    const light = ev(`sensor.${W}co2_light_sensor_light_level`);
    const p2 = ev(`sensor.${W}port_2_current_power`);
    const p5 = ev(`sensor.${W}port_5_current_power`);
    const p2mode = ev(`select.${W}port_2_active_mode`);
    const p5mode = ev(`select.${W}port_5_active_mode`);
    const p2set = ev(`number.${W}port_2_on_power`);
    const p5set = ev(`number.${W}port_5_on_power`);
    const p2th = ev(`number.${W}port_2_temperature_high_trigger`);
    const p2rh = ev(`number.${W}port_2_humidity_high_trigger`);
    const heat = ev(`binary_sensor.${W}port_3_state`);
    const stage = ev("sensor.tent_4x4_stage");
    const days = ev("sensor.tent_4x4_days_in_stage");
    const p1 = ev(`sensor.${W}port_1_current_power`);
    const p6 = ev(`sensor.${W}port_6_current_power`);

    $("t4-title").textContent = `4x4 · ${prettyStage(stage || "flower")}`;
    $("t4-meta").textContent = `DAY ${days && days !== "unknown" ? days : "—"} · LIGHTS 5 PM–5 AM ET`;
    gauges.get($("g-t4-temp")).set(num(t4));
    gauges.get($("g-t4-rh")).set(num(rh4));
    gauges.get($("g-t4-vpd")).set(num(vpd4));
    push(state.hist.t4t, num(t4));
    push(state.hist.t4r, num(rh4));
    const inlineBits = [];
    inlineBits.push(p2mode && p2mode !== "unavailable" ? String(p2mode).toUpperCase() : "—");
    inlineBits.push(`NOW ${fmt(p2, 0)}`);
    if (p2mode && String(p2mode).toLowerCase() === "auto") {
      inlineBits.push(`TRIG ${fmt(p2th, 0)}°F / ${fmt(p2rh, 0)}% RH`);
    } else if (p2set != null) {
      inlineBits.push(`SET ${fmt(p2set, 0)}`);
    }
    $("t4-stats").innerHTML = [
      stat("CO2", `${fmt(co2, 0)} ppm`),
      stat("LIGHT", `${fmt(light, 0)}%`, num(light) >= 50 ? "ok-c" : ""),
      stat("INLINE", inlineBits.join(" · ")),
      stat("CANOPY", `${(p5mode && p5mode !== "unavailable" ? String(p5mode).toUpperCase() + " " : "")}${fmt(p5, 0)}${p5set != null ? "  SET " + fmt(p5set, 0) : ""}`),
      stat("HEATER", heat === "on" ? "ON" : "OFF", heat === "on" ? "warn-c" : ""),
      stat("PORTS 1/6", `${fmt(p1, 0)} / ${fmt(p6, 0)}`),
    ].join("");
    $("t4-note").textContent = "Heater, lights and light fan are read-only. Inline fan is on controller Auto (loops hold it). Dehumidifier is out for warranty.";

    const t2 = ev("sensor.tent_2x2_temperature");
    const rh2 = ev("sensor.tent_2x2_humidity");
    const vpd2 = ev("sensor.tent_2x2_vpd");
    const fan = ev("sensor.tent_2x2_fan_level");
    const fanSet = ev("number.tent_2x2_fan_level_setting");
    const fanMode = ev("sensor.tent_2x2_fan_mode");
    const mist = ev("number.aerostream_h05_mist_level");
    const hum = ent("humidifier.aerostream_h05_humidifier");
    const waterWarn = !!hum.water_warning;
    const conn = ev("binary_sensor.aerostream_h05_connected");
    const stage2 = ev("sensor.tent_2x2_stage");
    const humTgt = hum.target != null ? hum.target : loc.dash_hum_target;
    const humMode = hum.mode;
    $("t2-title").textContent = `2x2 · ${prettyStage(stage2 || "veg")}`;
    $("t2-meta").textContent = "PERMANENT VEG · LIGHTS 5 AM–11 PM ET";
    gauges.get($("g-t2-temp")).set(num(t2));
    gauges.get($("g-t2-rh")).set(num(rh2));
    gauges.get($("g-t2-vpd")).set(num(vpd2));
    push(state.hist.t2t, num(t2));
    push(state.hist.t2r, num(rh2));
    $("t2-stats").innerHTML = [
      stat("FAN", `${fmt(fan, 0)}  SET ${fmt(fanSet, 0)}${fanMode && fanMode !== "unavailable" ? "  " + String(fanMode).toUpperCase() : ""}`),
      stat("MIST", fmt(mist, 0)),
      stat("HUM TGT", humTgt != null ? `${fmt(humTgt, 0)}%${humMode ? "  " + String(humMode).toUpperCase() : ""}` : "—"),
      stat("WATER", waterWarn ? "WARN" : "OK", waterWarn ? "hot" : "ok-c"),
      stat("H05", conn === "on" ? "OK" : "OFF", conn === "on" ? "ok-c" : "hot"),
    ].join("");
    $("t2-note").textContent = "Probe temps are raw; the AI applies a −1.5°F offset. Soil and this view are read-only.";

    const probes = [
      ["s1", "sensor.soil_probe_1_soil_moisture", "sensor.soil_probe_1_temperature", "sensor.soil_probe_1_battery"],
      ["s2", "sensor.soil_probe_2_soil_moisture", "sensor.soil_probe_2_temperature", "sensor.soil_probe_2_battery"],
      ["s3", "sensor.soil_probe_3_soil_moisture", "sensor.soil_probe_3_temperature", "sensor.soil_probe_3_battery"],
    ];
    probes.forEach(([id, mid, tid, bid]) => {
      const m = ev(mid), t = ev(tid), b = ev(bid);
      gauges.get($( `g-${id}-m` )).set(num(m));
      $(`${id}-meta`).innerHTML = soilRows(t, b);
    });

    const paused = [];
    if (loc.paused_4x4) paused.push("4x4 paused until " + String(loc.paused_4x4).slice(11, 16) + " ET");
    if (loc.paused_2x2) paused.push("2x2 fan paused");
    if (loc.paused_2x2_hum) paused.push("2x2 hum paused");
    const q = (loc.queue || []).length;
    const fo = s.failover || {};
    const bits = [];
    if (fo.loop && fo.loop.detail) bits.push(fo.loop.detail);
    if (paused.length) bits.push(paused.join(" · "));
    if (q) bits.push("Queued cmds: " + q);
    $("foot-right").textContent = (s.ts ? s.ts.replace("T", " ") + " ET" : "") + (bits.length ? " · " + bits.join(" · ") : "");

    drawSpark($("spark-t4-temp"), state.hist.t4t, getCss("--cyan") || "#00f6ff", 65, 85);
    drawSpark($("spark-t4-rh"), state.hist.t4r, getCss("--mag") || "#ff2ec8", 30, 80);
    drawSpark($("spark-t2-temp"), state.hist.t2t, getCss("--cyan") || "#00f6ff", 65, 85);
    drawSpark($("spark-t2-rh"), state.hist.t2r, getCss("--mag") || "#ff2ec8", 30, 80);
  }

  function table(rows, cols) {
    if (!rows || !rows.length) return `<div class="note">No rows yet.</div>`;
    const keys = cols || Object.keys(rows[0]);
    return `<div class="scroll"><table class="grid"><thead><tr>${keys.map((k) => `<th>${k}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r) => `<tr>${keys.map((k) => `<td>${esc(r[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  function hostbarHtml() {
    const loc = (state.snap && state.snap.local) || {};
    const host = ev("input_text.tentai_active_host") || "—";
    const cycle = ev("input_datetime.tentai_last_cycle") || "—";
    return `<div class="hostbar">
      <span class="pill"><span class="lab">WRITER</span><span class="val">${esc(host)}</span></span>
      <span class="pill"><span class="lab">LAST CYCLE</span><span class="val">${esc(cycle)} ET</span></span>
      <span class="pill ${state.snap && state.snap.ok ? "ok" : "bad"}"><span class="dot"></span><span class="lab">HA</span><span class="val">${state.snap && state.snap.ok ? "LIVE" : esc((state.snap && state.snap.ha_error) || "DOWN")}</span></span>
    </div>`;
  }

  async function localInputValue(d) {
    const p = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + "T" + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function waterForm() {
    const now = (() => {
      const d = new Date();
      const p = (n) => String(n).padStart(2, "0");
      return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + "T" + p(d.getHours()) + ":" + p(d.getMinutes());
    })();
    return `<section class="card"><div class="card-head"><h2>LOG A WATERING OR FEEDING</h2></div>
      <div class="note">Saved to the watering log on this PC. You can also type <code>water 4x4 2L</code> in Chat.</div>
      <div class="seg" id="tent-seg" style="margin-top:12px">
        <button type="button" data-v="4x4" class="on">4x4</button>
        <button type="button" data-v="2x2">2x2</button>
      </div>
      <div class="seg" id="kind-seg">
        <button type="button" data-v="water" class="on">PLAIN WATER</button>
        <button type="button" data-v="feed">FEED</button>
      </div>
      <div class="formgrid">
        <label class="f"><span>Time (ET, editable)</span><input id="w-when" type="datetime-local" value="${now}"/></label>
        <label class="f"><span>Volume</span>
          <span style="display:flex;gap:8px">
            <input id="w-vol" type="number" inputmode="decimal" min="0" step="any" placeholder="e.g. 2 or 500" style="flex:1"/>
            <select id="w-unit" style="width:88px"><option value="L">L</option><option value="ml">mL</option></select>
          </span>
        </label>
        <label class="f"><span>Nutrients (free text)</span><input id="w-nut" placeholder="Jack's 3-2-1, CalMag…"/></label>
        <label class="f"><span>Dose (free text)</span><input id="w-dose" placeholder="3.2 g/gal"/></label>
        <label class="f"><span>pH in</span><input id="w-ph" type="number" inputmode="decimal" step="0.01" min="0" max="14"/></label>
        <label class="f"><span>EC / PPM in</span><input id="w-ec" type="number" inputmode="decimal" step="any" min="0"/></label>
        <label class="f"><span>Runoff volume (mL)</span><input id="w-rml" type="number" inputmode="decimal" step="any" min="0"/></label>
        <label class="f"><span>Runoff pH</span><input id="w-rph" type="number" inputmode="decimal" step="0.01" min="0" max="14"/></label>
        <label class="f"><span>Runoff EC / PPM</span><input id="w-rec" type="number" inputmode="decimal" step="any" min="0"/></label>
        <label class="f span2"><span>Notes</span><textarea id="w-notes" placeholder="Optional"></textarea></label>
      </div>
      <div id="water-msg"></div>
      <div class="form-actions"><button type="button" id="w-save">SAVE LOG ENTRY</button></div>
    </section>
    <section class="card" style="margin-top:10px"><div class="card-head"><h2>RECENT ENTRIES</h2></div><div id="w-log">Loading…</div></section>`;
  }
  function wireWater() {
    const seg = (id) => {
      const box = document.getElementById(id);
      box.onclick = (e) => {
        const b = e.target.closest("button"); if (!b) return;
        box.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      };
    };
    seg("tent-seg"); seg("kind-seg");
    $("w-save").onclick = saveWater;
    loadWaterLog();
  }
  function segVal(id) {
    const on = document.querySelector("#" + id + " button.on");
    return on ? on.dataset.v : "";
  }
  async function saveWater() {
    const msg = $("water-msg");
    const vol = ($("w-vol").value || "").trim();
    const unit = $("w-unit").value || "ml";
    if (!vol) { msg.className = "bad"; msg.textContent = "Enter a volume."; return; }
    const body = {
      tent: segVal("tent-seg") || "4x4",
      kind: segVal("kind-seg") || "water",
      volume: vol + unit,
      when: $("w-when").value,
      nutrients: $("w-nut").value,
      dose: $("w-dose").value,
      ph_in: $("w-ph").value,
      ec_ppm_in: $("w-ec").value,
      runoff_ml: $("w-rml").value,
      runoff_ph: $("w-rph").value,
      runoff_ec_ppm: $("w-rec").value,
      notes: $("w-notes").value,
    };
    msg.className = ""; msg.textContent = "Saving…";
    try {
      const r = await fetch("/api/water", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!d.ok) { msg.className = "bad"; msg.textContent = d.error || "Could not save."; return; }
      msg.className = "ok"; msg.textContent = d.reply || "Saved.";
      $("w-vol").value = ""; $("w-notes").value = "";
      loadWaterLog();
    } catch (e) {
      msg.className = "bad"; msg.textContent = "Couldn't reach the dashboard.";
    }
  }
  async function loadWaterLog() {
    const box = $("w-log"); if (!box) return;
    try {
      const d = await fetch("/api/water?n=25").then((r) => r.json());
      const cols = ["ts_local_et", "tent", "kind", "volume_ml", "nutrients", "dose", "ph_in", "ec_ppm_in", "runoff_ml", "runoff_ph", "notes"];
      box.innerHTML = table((d.rows || []).slice().reverse(), cols);
    } catch (e) { box.textContent = "Couldn't load the log."; }
  }

  async function sendChat() {
    const inp = $("cmd"); if (!inp) return;
    const text = inp.value.trim(); if (!text) return;
    inp.value = "";
    state.chat.push({ who: "owner", text, ts: new Date().toISOString() });
    paintChat();
    try {
      const r = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
      const d = await r.json();
      state.chat.push({ who: "ai", text: d.reply || d.error || "No reply", ts: new Date().toISOString() });
    } catch (e) {
      state.chat.push({ who: "ai", text: "Couldn't reach the command handler.", ts: new Date().toISOString() });
    }
    paintChat();
  }
  function paintChat() {
    const box = $("chatlog"); if (!box) return;
    box.innerHTML = state.chat.map((m) => `<div class="msg ${m.who === "owner" ? "me" : "ai"}"><div class="who">${esc(m.who)} ${m.ts ? String(m.ts).slice(11, 19) : ""}</div>${esc(m.text)}</div>`).join("");
    box.scrollTop = box.scrollHeight;
  }

  async function refresh() {
    try {
      const s = await fetch("/api/status").then((r) => r.json());
      state.snap = s;
    } catch (e) { /* keep last */ }
    paintPills();
    if (state.tab === "now") paintNow();
    if (state.tab === "decisions") {
      const d = await fetch("/api/decisions?n=80").then((r) => r.json());
      const cols4 = ["ts_local", "period", "temp_f", "rh", "vpd", "co2", "p2_on_power", "p5_on_power", "p2_suggest", "p5_suggest", "applied", "reason", "limit_notes"];
      const cols2 = ["ts_local", "period", "temp_f", "rh", "vpd", "fan_setting", "action", "hum_action", "pulse_s", "applied", "reason", "hum_note", "limit_notes"];
      const d4 = $("d4"), d2 = $("d2");
      if (d4) d4.innerHTML = table((d["4x4"] || {}).rows, cols4);
      if (d2) d2.innerHTML = table((d["2x2"] || {}).rows, cols2);
    }
    if (state.tab === "shadow") {
      const d = await fetch("/api/shadow?n=120").then((r) => r.json());
      const cols = ["ts", "tent", "mode", "t", "rh", "vpd", "pred_t", "pred_rh", "pred_vpd", "actual_t", "actual_rh", "actual_vpd", "err_t", "err_rh", "err_vpd", "why"];
      const sh = $("sh"); if (sh) sh.innerHTML = table(d.rows, cols);
    }
    if (state.tab === "guard") {
      const d = await fetch("/api/guard").then((r) => r.json());
      const units = (d.units || []).map((u) => `<span class="pill"><span class="lab">${esc(u.unit)}</span><span class="val">${esc(u.active)}</span></span>`).join(" ");
      const evtbl = table(d.events || [], ["ts_local", "action", "source", "reason"]);
      const live = (d.live || []).slice(-40).map(esc).join("\n");
      const gu = $("gu");
      if (gu) gu.innerHTML = hostbarHtml() + `<div style="margin:8px 0;display:flex;flex-wrap:wrap;gap:8px">${units}</div>` + evtbl + `<div class="card-head" style="margin-top:16px"><h2>RECENT LOCK / GUARD / HEARTBEAT</h2></div><div class="scroll live">${live || "—"}</div>`;
    }
    if (state.tab === "water") loadWaterLog();
    if (state.tab === "live") {
      const d = await fetch("/api/live?n=200").then((r) => r.json());
      const lv = $("lv"); if (lv) { lv.textContent = (d.lines || []).join("\n"); lv.scrollTop = lv.scrollHeight; }
    }
    if (state.tab === "chat") {
      const help = $("help");
      if (help && !help.dataset.loaded) {
        const h = await fetch("/api/help").then((r) => r.json());
        help.textContent = h.help || ""; help.dataset.loaded = "1";
      }
      if (!state.chat.length) {
        const hist = await fetch("/api/chat?n=30").then((r) => r.json());
        state.chat = (hist.rows || []).map((r) => ({ who: r.who, text: r.text, ts: r.ts_local }));
        paintChat();
      }
    }
  }

  function initGauges() {
    const tCol = (v) => bandColor(v, [72, 80], [68, 84]);
    const rCol = (v) => bandColor(v, [50, 65], [40, 72]);
    const vCol = (v) => bandColor(v, [0.8, 1.5], [0.4, 1.8]);
    makeGauge($("g-t4-temp"), { label: "TEMP", min: 60, max: 90, unit: "°F", decimals: 1, colorFn: tCol });
    makeGauge($("g-t4-rh"), { label: "RH", min: 0, max: 100, unit: "%", decimals: 0, colorFn: rCol });
    makeGauge($("g-t4-vpd"), { label: "VPD", min: 0, max: 2.5, unit: "kPa", decimals: 2, colorFn: vCol });
    makeGauge($("g-t2-temp"), { label: "TEMP", min: 60, max: 90, unit: "°F", decimals: 1, colorFn: tCol });
    makeGauge($("g-t2-rh"), { label: "RH", min: 0, max: 100, unit: "%", decimals: 0, colorFn: rCol });
    makeGauge($("g-t2-vpd"), { label: "VPD", min: 0, max: 2.5, unit: "kPa", decimals: 2, colorFn: vCol });
    makeGauge($("g-s1-m"), { label: "MOISTURE", min: 0, max: 100, unit: "%", decimals: 0, colorFn: soilColor });
    makeGauge($("g-s2-m"), { label: "MOISTURE", min: 0, max: 100, unit: "%", decimals: 0, colorFn: soilColor });
    makeGauge($("g-s3-m"), { label: "MOISTURE", min: 0, max: 100, unit: "%", decimals: 0, colorFn: soilColor });
  }

  function raf() {
    gauges.forEach((g) => g.tick());
    setTimeout(() => requestAnimationFrame(raf), 66); // ~15fps cap to save CPU
  }

  window.addEventListener("hashchange", () => {
    state.tab = (location.hash || "#now").slice(1) || "now";
    showTab();
    refresh();
  });

  initGauges();
  nav();
  showTab();
  tickClock();
  setInterval(tickClock, 1000);
  refresh();
  setInterval(refresh, POLL_MS);
  requestAnimationFrame(raf);
})();
