// tylo-remote web UI. Plain JavaScript, no build step. See docs/messages.md for the protocol.
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const tokenMatch = location.pathname.match(/^\/a\/([^/]+)\//);
  const accessToken = tokenMatch ? decodeURIComponent(tokenMatch[1]) : null;

  const model = {
    serverConnected: false,
    role: null,
    device: null, // name of the device we control
    dev: null, // last "state" message for that device
  };
  const pending = new Map(); // command id -> {onDone}
  let ws = null;
  let backoff = 500;
  // The server stamps the page with the app's version, and says in its hello which version it now
  // serves: after a deploy, an app that is still open reloads itself (see reloadWhenIdle).
  const APP_VERSION = (document.querySelector('meta[name="tylo-app"]') || {}).content || null;
  const PROTOCOL = 1;  // Of /ws/client; see docs/messages.md.
  let reloadScheduled = false;
  let reconnectTimer = null;
  // A tab left in the background goes dormant: it closes its connection, so the bridge stops
  // sending the sauna's state (it only does while someone is watching). Coming back reconnects.
  const DORMANT_AFTER_MS = (Number(new URLSearchParams(location.search).get("dormant_s")) || 600) * 1000;
  let dormantTimer = null;
  let dormant = false;
  let nextId = 1;

  // ---------------------------------------------------------------------------------------------
  // Units and formatting. The panel works in °C. We display what the panel is set to, unless this
  // device chose otherwise (Units, on the Temperature tab; kept in this browser only).

  const st = () => (model.dev && model.dev.state) || {};
  const UNIT_KEY = "tylo-unit";
  const UNIT_CHOICES = [["auto", "Sauna default"], ["C", "Celsius"], ["F", "Fahrenheit"]];
  const unitPref = () => { const u = localStorage.getItem(UNIT_KEY); return u === "C" || u === "F" ? u : "auto"; };
  const isF = () => (unitPref() === "auto" ? st().unit === "F" : unitPref() === "F");
  const toDisplay = (c) => (c == null ? null : isF() ? c * 9 / 5 + 32 : c);
  const fromDisplay = (d) => (isF() ? (d - 32) * 5 / 9 : d);
  const unitLabel = () => (isF() ? "°F" : "°C");
  const fmtTemp = (c) => (c == null ? "–" : `${Math.round(toDisplay(c))} ${unitLabel()}`);
  function fmtDuration(min) {
    if (min == null) return "–";
    const h = Math.floor(min / 60), m = min % 60;
    if (h && m) return `${h} hrs ${m} min`;
    if (h) return `${h} hrs`;
    return `${m} min`;
  }
  function fmtShortDuration(min) {
    if (min == null) return "";
    const h = Math.floor(min / 60), m = min % 60;
    return h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m} min`;
  }

  // ---------------------------------------------------------------------------------------------
  // Connection

  function connect() {
    clearTimeout(reconnectTimer);
    if (ws && ws.readyState <= 1) return;  // Already connecting or connected.
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const sock = new WebSocket(`${proto}://${location.host}/ws/client`);
    ws = sock;
    sock.onopen = () => {
      backoff = 500;
      sock.send(JSON.stringify({ type: "auth", token: accessToken, protocol: PROTOCOL, app: APP_VERSION }));
    };
    sock.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      onMessage(msg);
    };
    sock.onclose = (ev) => {
      if (sock !== ws) return;  // A socket we already replaced.
      model.serverConnected = false;
      for (const [, p] of pending) p.onDone(false, "connection lost");
      pending.clear();
      render();
      if (ev.code === 4003) {
        showBanner("This link is no longer valid. Ask for a new one.");
        return;
      }
      if (dormant) return;  // Reconnects when the tab is shown again.
      reconnectTimer = setTimeout(connect, backoff);
      backoff = Math.min(backoff * 2, 15000);
    };
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      clearTimeout(dormantTimer);
      dormantTimer = setTimeout(() => {
        dormant = true;
        clearTimeout(reconnectTimer);
        if (ws && ws.readyState <= 1) ws.close(1000, "dormant");
      }, DORMANT_AFTER_MS);
    } else {
      clearTimeout(dormantTimer);
      dormant = false;
      if (!ws || ws.readyState > 1) {
        backoff = 500;
        connect();
      }
    }
  });

  function onMessage(msg) {
    if (msg.type === "hello") {
      model.serverConnected = true;
      if (msg.app && APP_VERSION && msg.app !== APP_VERSION) reloadWhenIdle(msg.app);
      model.role = msg.role;
      if (!model.device && msg.devices && msg.devices.length) model.device = msg.devices[0];
    } else if (msg.type === "state") {
      if (!model.device) model.device = msg.device;
      if (msg.device === model.device) model.dev = msg;
    } else if (msg.type === "ack") {
      const p = pending.get(msg.id);
      if (p) {
        pending.delete(msg.id);
        p.onDone(msg.ok, msg.error);
      }
    } else if (msg.type === "reload") {
      reloadWhenIdle(msg.app || msg.reason || "server");
    } else if (msg.type === "error" && msg.error === "invalid_link") {
      showBanner("This link is no longer valid. Ask for a new one.");
    }
    render();
  }

  // Reloads to pick up a new version of the app, once nothing would be lost: no command waiting
  // for its answer and no edit sheet open. At most once per target, so it can never loop.
  function reloadWhenIdle(target) {
    const key = "tylo-reloaded-for";
    if (reloadScheduled || sessionStorage.getItem(key) === target) return;
    reloadScheduled = true;
    const attempt = () => {
      if (pending.size || !$("sheet").classList.contains("hidden")) {
        setTimeout(attempt, 1000);
        return;
      }
      sessionStorage.setItem(key, target);
      location.reload();
    };
    attempt();
  }

  function send(op, value, onDone = () => {}) {
    if (!ws || ws.readyState !== 1) {
      toast("Not connected");
      onDone(false);
      return;
    }
    const id = nextId++;
    pending.set(id, {
      onDone: (ok, err) => {
        if (!ok) toast(err ? `Failed: ${err}` : "Failed");
        onDone(ok, err);
        render();
      },
    });
    ws.send(JSON.stringify({ type: "cmd", id, device: model.device, op, value }));
  }

  // ---------------------------------------------------------------------------------------------
  // Rendering

  function showBanner(text, info = false) {
    const b = $("banner");
    if (!text) { b.classList.add("hidden"); return; }
    b.textContent = text;
    b.classList.toggle("info", info);
    b.classList.remove("hidden");
  }

  let toastTimer = null;
  function toast(text) {
    const t = $("toast");
    t.textContent = text;
    t.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.add("hidden"), 3500);
  }

  function ago(ts) {
    if (!ts) return "";
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 90) return "just now";
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 172800) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }

  function panelUsable() {
    return model.serverConnected && model.dev && model.dev.online && model.dev.panel && model.dev.panel.phase === "connected";
  }

  function render() {
    const dev = model.dev;
    const s = st();

    // Banner
    if (!model.serverConnected) showBanner("Connecting…", true);
    else if (!dev) showBanner("No sauna is set up yet.", true);
    else if (!dev.online) showBanner(`The sauna is offline${dev.last_seen ? ` (last seen ${ago(dev.last_seen)})` : ""}.`);
    // The bridge only reports while someone is watching, so right after opening the app there is
    // a moment with no report yet.
    else if (!dev.panel) showBanner("Connecting to the sauna…", true);
    else if (dev.panel.phase !== "connected") {
      const reason = dev.panel && dev.panel.last_reject === "no_door_switch" ? " (it reports no door switch)" :
        dev.panel && dev.panel.last_reject === "wrong_pin" ? " (wrong PIN)" : "";
      showBanner(`Can't reach the sauna's control panel${reason}.`);
    } else if (s.errors && s.errors.length) showBanner(`The sauna reports error ${s.errors.map((e) => e.code).join(", ")}. Check the panel.`);
    else showBanner(null);

    const usable = panelUsable();
    const on = s.mode === "on" || s.mode === "standby";

    // Home
    $("t-cur").textContent = s.t_cur == null ? "–" : Math.round(toDisplay(s.t_cur));
    $("t-unit").textContent = unitLabel();
    document.body.classList.toggle("heating", on);
    $("btn-off").className = "seg" + (s.mode && !on ? " active-off" : "");
    $("btn-on").className = "seg" + (on ? " active-on" : "");
    if (pendingOp === "set_mode") $(on ? "btn-off" : "btn-on").classList.add("pending");
    document.querySelector(".power").classList.toggle("disabled", !usable);
    let sub = "";
    if (s.mode === "on" || s.mode === "standby") {
      sub = `${s.mode === "standby" ? "Standby · " : "Heating to "}${fmtTemp(s.t_set)}`;
      if (s.run_time_left_min != null) sub += ` · ${fmtShortDuration(s.run_time_left_min)} left`;
    } else if (s.time_to_allowed_start_min) {
      sub = `Can be started again in ${fmtShortDuration(s.time_to_allowed_start_min)}`;
    }
    $("hero-sub").textContent = sub;

    // Settings
    $("v-temp").textContent = fmtTemp(s.t_set);
    $("v-unit").textContent = unitPref() === "auto" ? `Sauna default (${unitLabel()})` : unitPref() === "F" ? "Fahrenheit" : "Celsius";
    $("v-time").textContent = fmtDuration(s.bath_time_min);
    const light = $("sw-light");
    light.checked = shownLight();
    light.disabled = !usable;
    light.parentElement.classList.toggle("pending", light.checked !== !!s.light);

    // Favorites
    const favs = s.favorites || [];
    $("fav-empty").classList.toggle("hidden", favs.length > 0);
    $("fav-list").replaceChildren(...favs.map((f) => {
      const b = document.createElement("button");
      b.className = "row fav-row";
      b.innerHTML = `<span><span class="fav-name"></span><span class="sub"></span></span>` +
        `<svg class="play" viewBox="0 0 24 24"><path d="M8 5l11 7-11 7z"/></svg>`;
      b.querySelector(".fav-name").textContent = f.name || `Favorite ${f.index + 1}`;
      b.querySelector(".sub").textContent = `${fmtTemp(f.t_set)} · ${fmtDuration(f.bath_time_min)}${f.light ? " · light" : ""}`;
      b.disabled = !usable;
      b.onclick = () => send("start_favorite", f.index, (ok) => ok && toast(`Starting “${f.name || "favorite"}”`));
      return b;
    }));

    // Calendar
    const progs = s.calendar || [];
    $("cal-empty").classList.toggle("hidden", progs.length > 0);
    $("cal-list").replaceChildren(...progs.map((p) => {
      const div = document.createElement("div");
      div.className = "row";
      const when = describeProgramTime(p);
      const fav = p.favorite != null && s.favorites ? s.favorites.find((f) => f.index === p.favorite) : null;
      const what = fav ? `“${fav.name}”` : `${fmtTemp(p.t_set)} · ${fmtDuration(p.bath_time_min)}`;
      div.innerHTML = `<span><span class="when"></span><span class="sub"></span></span>`;
      div.querySelector(".when").textContent = when;
      div.querySelector(".sub").textContent = `${p.ready_at ? "Ready at" : "Starts at"} · ${what}${p.standby ? " · standby" : ""}`;
      return div;
    }));

    // Status
    $("st-server").textContent = model.serverConnected ? "Connected" : "Connecting…";
    $("st-bridge").textContent = !dev ? "–" : dev.online ? "Online" : `Offline${dev.last_seen ? ` · ${ago(dev.last_seen)}` : ""}`;
    $("st-panel").textContent = !dev || !dev.panel ? "–" : dev.panel.phase === "connected" ? `Connected${s.name ? ` · ${s.name}` : ""}` : dev.panel.phase;
    $("st-door").textContent = s.door_switch == null ? "–" : s.door_switch ? "Connected" : "Not connected";
    $("st-fw").textContent = dev && dev.fw ? dev.fw : "–";
    $("st-rssi").textContent = dev && dev.rssi != null ? `${dev.rssi} dBm` : "–";
    $("admin-link").classList.toggle("hidden", model.role !== "admin");
  }

  const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  function describeProgramTime(p) {
    if (p.time == null) return "–";
    // Panel times are local wall-clock milliseconds since 2000-01-01; read them back as UTC fields.
    const d = new Date(Date.UTC(2000, 0, 1) + p.time);
    const hhmm = `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
    if (p.weekly) return `Every ${WEEKDAYS[d.getUTCDay()]} ${hhmm}`;
    return `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" })} ${hhmm}`;
  }

  // ---------------------------------------------------------------------------------------------
  // Actions

  let pendingOp = null;
  function command(op, value, onOk) {
    pendingOp = op;
    render();
    send(op, value, (ok) => {
      pendingOp = null;
      if (ok && onOk) onOk();
    });
  }

  $("btn-on").onclick = () => { if (st().mode !== "on") command("set_mode", "on"); };
  $("btn-off").onclick = () => { if (st().mode !== "off") command("set_mode", "off"); };

  // The light switch stays where the user put it until the panel reports the change. The ack only
  // says the bridge passed the command on, so the state we have right after it is still the old
  // one: showing that would make the switch jump back and forth.
  const LIGHT_SETTLE_MS = 1500;  // Ignore reports this soon after a tap: with quick taps they lag.
  const LIGHT_GIVE_UP_MS = 5000;  // Not confirmed by then: show what the panel says.
  let wantedLight = null;  // {value, at} of the last tap, until it settles.
  function shownLight() {
    const actual = !!st().light;
    if (!wantedLight) return actual;
    const age = Date.now() - wantedLight.at;
    if (age >= LIGHT_GIVE_UP_MS || (age >= LIGHT_SETTLE_MS && actual === wantedLight.value)) {
      wantedLight = null;
      return actual;
    }
    return wantedLight.value;
  }
  $("sw-light").onchange = (e) => {
    const wanted = { value: e.target.checked, at: Date.now() };
    wantedLight = wanted;
    send("set_light", wanted.value, (ok) => {
      if (!ok && wantedLight === wanted) wantedLight = null;
    });
    render();
    setTimeout(render, LIGHT_SETTLE_MS + 50);
    setTimeout(render, LIGHT_GIVE_UP_MS + 50);
  };

  document.querySelectorAll(".tabbar button").forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll(".tabbar button").forEach((x) => x.classList.toggle("active", x === b));
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${b.dataset.tab}`));
    };
  });

  // Sheet (picker) helpers
  function openSheet(title, buildBody, onDone) {
    $("sheet-title").textContent = title;
    const body = $("sheet-body");
    body.replaceChildren();
    const getValue = buildBody(body);
    $("sheet").classList.remove("hidden");
    $("sheet-cancel").onclick = closeSheet;
    $("sheet-done").onclick = () => { const v = getValue(); if (v !== undefined) { onDone(v); closeSheet(); } };
  }
  function closeSheet() { $("sheet").classList.add("hidden"); }

  function stepperPicker(body, { value, min, max, step, format }) {
    let v = value;
    const big = document.createElement("div");
    big.className = "big-value";
    const range = document.createElement("input");
    Object.assign(range, { type: "range", min, max, step, value: v });
    const stepper = document.createElement("div");
    stepper.className = "stepper";
    stepper.innerHTML = "<button aria-label=less>−</button><button aria-label=more>+</button>";
    const update = () => { big.innerHTML = format(v); range.value = v; };
    range.oninput = () => { v = Number(range.value); update(); };
    stepper.children[0].onclick = () => { v = Math.max(min, v - step); update(); };
    stepper.children[1].onclick = () => { v = Math.min(max, v + step); update(); };
    update();
    body.append(big, stepper, range);
    return () => v;
  }

  $("row-temp").onclick = () => {
    if (!panelUsable()) return toast("The sauna is not reachable right now");
    const s = st();
    const lo = Math.round(toDisplay(s.t_min ?? 40)), hi = Math.round(toDisplay(s.t_max ?? 110));
    openSheet("Temperature", (body) => stepperPicker(body, {
      value: Math.round(toDisplay(s.t_set ?? 80)), min: lo, max: hi, step: 1,
      format: (v) => `${v}<small>${unitLabel()}</small>`,
    }), (v) => command("set_temp", Math.round(fromDisplay(v) * 10) / 10));
  };

  $("row-time").onclick = () => {
    if (!panelUsable()) return toast("The sauna is not reachable right now");
    const s = st();
    openSheet("Stop after", (body) => stepperPicker(body, {
      value: s.bath_time_min ?? 90, min: 10, max: s.max_bath_time_min ?? 360, step: 10,
      format: (v) => `${Math.floor(v / 60)}<small>h</small> ${String(v % 60).padStart(2, "0")}<small>min</small>`,
    }), (v) => command("set_bath_time", v));
  };

  $("row-save-fav").onclick = () => {
    if (!panelUsable()) return toast("The sauna is not reachable right now");
    const s = st();
    openSheet("Save as favorite", (body) => {
      const name = document.createElement("input");
      Object.assign(name, { className: "text-input", maxLength: 20, placeholder: "Name" });
      const summary = document.createElement("div");
      summary.className = "hero-sub";
      summary.textContent = `${fmtTemp(s.t_set)} · ${fmtDuration(s.bath_time_min)}${s.light ? " · light on" : ""}`;
      const slots = document.createElement("div");
      slots.className = "slots";
      const byIndex = new Map((s.favorites || []).map((f) => [f.index, f]));
      let selected = [...Array(8).keys()].find((i) => !byIndex.has(i)) ?? 0;
      for (let i = 0; i < 8; i++) {
        const b = document.createElement("button");
        b.className = "slot";
        b.textContent = byIndex.has(i) ? `${i + 1}. Replace “${byIndex.get(i).name}”` : `${i + 1}. Empty slot`;
        b.onclick = () => { selected = i; [...slots.children].forEach((c, j) => c.classList.toggle("selected", j === i)); };
        slots.append(b);
      }
      slots.children[selected].classList.add("selected");
      body.style.justifyContent = "flex-start";
      body.append(name, summary, slots);
      return () => {
        if (!name.value.trim()) { toast("Give the favorite a name"); return undefined; }
        return { index: selected, name: name.value.trim(), t_set: s.t_set, bath_time_min: s.bath_time_min, light: !!s.light };
      };
    }, (fav) => command("save_favorite", fav, () => toast("Favorite saved")));
  };

  // Display units: a choice for this device only; the sauna's own setting doesn't change.
  $("row-unit").onclick = () => {
    openSheet("Units", (body) => {
      let selected = unitPref();
      const panelUnit = st().unit === "F" ? "°F" : "°C";
      const options = document.createElement("div");
      options.className = "slots";
      for (const [value, label] of UNIT_CHOICES) {
        const b = document.createElement("button");
        b.className = "slot";
        b.textContent = value === "auto" ? `${label} (${panelUnit})` : `${label} (°${value})`;
        b.classList.toggle("selected", value === selected);
        b.onclick = () => {
          selected = value;
          [...options.children].forEach((c, j) => c.classList.toggle("selected", UNIT_CHOICES[j][0] === value));
        };
        options.append(b);
      }
      body.style.justifyContent = "flex-start";
      body.append(options);
      return () => selected;
    }, (value) => {
      if (value === "auto") localStorage.removeItem(UNIT_KEY);
      else localStorage.setItem(UNIT_KEY, value);
      render();
    });
  };

  // Re-render periodically so "last seen" texts stay fresh.
  setInterval(render, 30000);
  render();
  connect();
})();
