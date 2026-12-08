/* The panel's phone, loaded on every page: one Twilio device per tab. It registers with Twilio so an
   incoming call rings here (a card with Answer / Decline, a desktop notification), and the Calls page
   (calls.js) places outgoing calls through the same device. */
(function () {
  "use strict";
  const root = document.getElementById("phone");
  if (!root) return;
  const csrf = () => (document.querySelector("meta[name=csrf]") || {}).content || "";
  let device = null, starting = null;
  let live = null;                 // the incoming call being shown: {call, info, answeredAt, ticker}

  async function request(url, fields) {
    const opts = { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" };
    if (fields) {
      opts.method = "POST";
      opts.headers["X-CSRF-Token"] = csrf();
      opts.body = new URLSearchParams(fields);
    }
    const resp = await fetch(url, opts);
    let data = {};
    try { data = await resp.json(); } catch (e) { /* not JSON: handled below */ }
    if (!resp.ok) throw new Error(data.error || (resp.status === 401 ? "You are signed out. Reload the page and sign in." : "The server did not answer (" + resp.status + ")."));
    return data;
  }

  /* Twilio and browser errors, in words a caller can act on. */
  function explain(err) {
    const code = err && err.code, name = err && err.name, text = (err && err.message) || String(err);
    if (name === "NotAllowedError" || code === 31401 || code === 31402 || /permission|denied/i.test(text))
      return "The browser blocked the microphone. Allow microphone access for this site and try again.";
    if (name === "NotFoundError" || /Requested device not found/i.test(text)) return "No microphone was found on this computer.";
    if (code === 20101 || code === 20104 || code === 31204 || code === 31205) return "The calling session expired. Reload the page and try again.";
    if (code === 31009 || code === 31000 || code === 53000) return "Lost the connection to Twilio. Check your internet connection.";
    if (code === 31002 || code === 31003) return "Twilio could not connect the call. Check the number and try again.";
    if (code === 13224 || code === 13223) return "Twilio says this number is not valid.";
    if (code === 13227 || code === 21215) return "Calls to this country are not enabled in your Twilio account (Voice > Geo permissions).";
    if (code === 21219) return "A Twilio trial account can only call verified numbers.";
    return text;
  }

  function getDevice() {
    if (device) return Promise.resolve(device);
    if (starting) return starting;
    starting = (async () => {
      if (!window.Twilio || !window.Twilio.Device) throw new Error("The calling component did not load. Reload the page.");
      if (!window.isSecureContext) throw new Error("Calls need a secure (https) address; this page is not served over https.");
      const t = await request(root.dataset.tokenUrl);
      const d = new window.Twilio.Device(t.token, { closeProtection: true });
      d.on("tokenWillExpire", async () => {
        try { d.updateToken((await request(root.dataset.tokenUrl)).token); } catch (e) { /* the next call asks again */ }
      });
      d.on("incoming", ring);
      d.on("error", () => { /* each call reports its own errors */ });
      if (t.incoming) d.register().catch(() => { /* outgoing calls still work */ });
      device = d;
      return d;
    })();
    starting.catch(() => { starting = null; });
    return starting;
  }

  /* ---- incoming call card ---- */
  const title = document.title;
  let flash = null, toast = null;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  }

  function card() {
    let c = document.getElementById("phone-card");
    if (!c) { c = el("div", "phone-card"); c.id = "phone-card"; c.setAttribute("role", "alertdialog"); document.body.append(c); }
    c.innerHTML = "";
    c.hidden = false;
    return c;
  }

  function clock(from) {
    const s = Math.floor((Date.now() - from) / 1000);
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  }

  function stopAlerts() {
    clearInterval(flash);
    document.title = title;
    if (toast) { toast.close(); toast = null; }
  }

  function who(info, from) {
    return info && info.person ? info.person.name + " (" + (info.number || from) + ")" : (info && info.number) || from || "Unknown number";
  }

  function close(message, link) {
    const mine = live;
    live = null;
    stopAlerts();
    if (mine && mine.ticker) clearInterval(mine.ticker);
    const c = card();
    c.append(el("div", "phone-card-head", message));
    if (link) { const a = el("a", "btn btn-sm", "Open the call log"); a.href = root.dataset.logUrl; c.append(a); }
    setTimeout(() => { if (!live) c.hidden = true; }, link ? 15000 : 5000);
  }

  async function ring(call) {
    if (live) { call.reject(); return; }               // one call at a time; the caller keeps ringing elsewhere
    const from = (call.parameters && call.parameters.From) || "";
    const id = call.customParameters && call.customParameters.get("CallId");
    const mine = live = { call, info: null, answeredAt: 0, ticker: null };

    const c = card();
    const head = el("div", "phone-card-head", "Incoming call");
    const name = el("div", "phone-card-who", from || "Unknown number");
    const state = el("div", "small muted");
    const answer = el("button", "btn btn-call", "Answer"), decline = el("button", "btn btn-solid-danger", "Decline");
    const mute = el("button", "btn", "Mute"), hangup = el("button", "btn btn-solid-danger", "Hang up");
    const row = el("div", "row");
    mute.hidden = hangup.hidden = true;
    [answer, decline, mute, hangup].forEach(b => { b.type = "button"; row.append(b); });
    c.append(head, name, state, row);
    answer.focus();

    let on = false;
    flash = setInterval(() => { on = !on; document.title = on ? "☎ Incoming call" : title; }, 900);
    if (window.Notification && Notification.permission === "granted") {
      try {
        toast = new Notification("Incoming call", { body: from || "Unknown number", tag: "crm-call", requireInteraction: true });
        toast.onclick = () => { window.focus(); };
      } catch (e) { /* notifications are a bonus */ }
    }
    if (id) {
      request(root.dataset.statusUrl.replace("/0.json", "/" + id + ".json")).then(info => {
        if (live !== mine) return;
        mine.info = info;
        name.textContent = who(info, from);
        if (info.person) {
          const a = el("a", "small", "open their page");
          a.href = "/people/" + info.person.id;
          state.append(a);
        }
      }).catch(() => { /* the number alone is shown */ });
    }

    const report = (url, fields) => { if (url) request(url, fields).catch(() => { /* Twilio's update still lands */ }); };
    answer.addEventListener("click", () => {
      stopAlerts();
      answer.hidden = decline.hidden = true;
      head.textContent = "Connecting…";
      call.accept();
    });
    decline.addEventListener("click", () => { call.reject(); close("Call declined here. It keeps ringing on your other phones."); });
    hangup.addEventListener("click", () => call.disconnect());
    mute.addEventListener("click", () => { call.mute(!call.isMuted()); mute.textContent = call.isMuted() ? "Unmute" : "Mute"; });

    call.on("accept", () => {
      mine.answeredAt = Date.now();
      mute.hidden = hangup.hidden = false;
      head.textContent = "In call 0:00";
      mine.ticker = setInterval(() => { head.textContent = "In call " + clock(mine.answeredAt) + (call.isMuted() ? " (muted)" : ""); }, 1000);
      report(mine.info ? mine.info.answered_url : (id && root.dataset.statusUrl.replace("/0.json", "/" + id + "/answered")), {});
    });
    call.on("cancel", () => { if (live === mine) close("Missed call from " + who(mine.info, from) + " (or it was answered on another phone).", true); });
    call.on("disconnect", () => {
      if (live !== mine) return;
      const seconds = mine.answeredAt ? Math.floor((Date.now() - mine.answeredAt) / 1000) : 0;
      report(mine.info ? mine.info.end_url : (id && root.dataset.statusUrl.replace("/0.json", "/" + id + "/end")), { answered: "1", seconds: String(seconds) });
      close("Call with " + who(mine.info, from) + " ended (" + clock(mine.answeredAt || Date.now()) + "). Add a note in the call log.", true);
    });
    call.on("error", e => { if (live === mine) close(explain(e)); });
  }

  /* ---- desktop notifications: the browser only lets a page ask after a click ---- */
  const ask = document.getElementById("phone-notify"), askState = document.getElementById("phone-notify-state");
  function showNotifyState() {
    if (!ask) return;
    if (!window.Notification) { askState.textContent = "This browser has no desktop notifications."; return; }
    ask.hidden = Notification.permission !== "default";
    askState.textContent = Notification.permission === "granted" ? "Desktop notifications are on in this browser."
      : Notification.permission === "denied" ? "Notifications are blocked for this site in your browser settings." : "";
  }
  if (ask) {
    ask.addEventListener("click", () => Notification.requestPermission().then(showNotifyState));
    showNotifyState();
  }

  window.crmPhone = { request, explain, device: getDevice, busy: () => !!live };
  if (window.isSecureContext && window.Twilio) getDevice().catch(() => { /* shown when a call is tried */ });
})();
