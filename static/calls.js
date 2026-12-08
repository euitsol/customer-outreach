/* Calls page: the softphone. The server approves and logs a call first (POST /calls/start); only then does
   the browser connect to Twilio, which rings the approved number. */
(function () {
  "use strict";
  const root = document.getElementById("dialler");
  if (!root || !root.dataset.ready) return;
  const el = name => root.querySelector(`[data-el="${name}"]`);
  const csrf = () => (document.querySelector("meta[name=csrf]") || {}).content || "";
  const number = el("number"), status = el("status"), who = el("who"), people = el("people");
  const callBtn = el("call"), hangupBtn = el("hangup"), muteBtn = el("mute"), noteForm = el("note");

  let device = null;       // Twilio.Device, created on the first call
  let call = null;         // the live Twilio call
  let row = null;          // what the server logged: {id, to, person, end_url, note_url}
  let personId = root.dataset.personId || "";
  let answeredAt = 0, ticker = null, finished = true;

  function say(text, kind) {
    status.textContent = text;
    status.className = "dial-status" + (kind ? " " + kind : "");
  }

  function clock() {
    const s = Math.floor((Date.now() - answeredAt) / 1000);
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  }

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

  async function getDevice() {
    if (device) return device;
    if (!window.Twilio || !window.Twilio.Device) throw new Error("The calling component did not load. Reload the page.");
    if (!window.isSecureContext) throw new Error("Calls need a secure (https) address; this page is not served over https.");
    const t = await request(root.dataset.tokenUrl);
    device = new window.Twilio.Device(t.token, { closeProtection: true });
    device.on("tokenWillExpire", async () => {
      try { device.updateToken((await request(root.dataset.tokenUrl)).token); } catch (e) { /* the next call asks again */ }
    });
    device.on("error", e => { if (!call) say(explain(e), "bad"); });
    return device;
  }

  function inCall(on) {
    callBtn.hidden = on;
    hangupBtn.hidden = !on;
    muteBtn.hidden = true;
    number.readOnly = on;
    if (on) { noteForm.hidden = true; people.hidden = true; }
  }

  async function finish(reason) {
    if (finished) return;
    finished = true;
    clearInterval(ticker);
    const seconds = answeredAt ? Math.floor((Date.now() - answeredAt) / 1000) : 0;
    const ended = row;
    call = null;
    inCall(false);
    muteBtn.textContent = "Mute";
    if (reason) say(reason, "bad");
    else say(answeredAt ? "Call ended (" + clock() + ")" : "Call ended without an answer", answeredAt ? "good" : "");
    if (!ended) return;
    try {
      await request(ended.end_url, { answered: answeredAt ? "1" : "", seconds: String(seconds), reason: reason || "" });
    } catch (e) { /* Twilio's own update still closes the call in the log */ }
    noteForm.action = ended.note_url;
    noteForm.hidden = false;
    noteForm.querySelector("textarea").focus();
    if (!reason) showOutcome(ended, 4);
  }

  /* The phone network's verdict (busy, no answer, failed) reaches the server a moment after the line drops. */
  function showOutcome(ended, tries) {
    setTimeout(async () => {
      if (!finished || row !== ended) return;                 // a new call has started
      let now = null;
      try { now = await request(ended.status_url); } catch (e) { return; }
      if (now.status === "failed") say("Call failed" + (now.error ? ": " + now.error : ""), "bad");
      else if (now.status === "busy" || now.status === "no-answer") say(now.outcome + ": " + ended.to, "bad");
      else if (tries > 1 && now.status === "canceled") showOutcome(ended, tries - 1);   // Twilio may still correct it
    }, 1200);
  }

  async function start() {
    if (call || !finished) return;
    const value = number.value.trim();
    if (!value) { say("Enter a phone number first.", "bad"); number.focus(); return; }
    finished = false; answeredAt = 0; row = null;
    inCall(true);
    say("Checking the number…", "busy");
    try {
      row = await request(root.dataset.startUrl, { number: value, person_id: personId });
    } catch (e) {
      finished = true; inCall(false); say(e.message, "bad");
      return;
    }
    number.value = row.to;
    who.innerHTML = "";
    if (row.person) { who.append("Calling "); const b = document.createElement("b"); b.textContent = row.person.name; who.append(b); }
    say("Calling " + row.to + "…", "busy");
    try {
      const dev = await getDevice();
      call = await dev.connect({ params: { To: row.to, CallId: String(row.id) } });
    } catch (e) {
      finish(explain(e));
      return;
    }
    if (finished) { call.disconnect(); call = null; return; }          // hung up while connecting
    call.on("ringing", () => say("Ringing " + row.to + "…", "busy"));
    call.on("accept", () => {
      answeredAt = Date.now();
      muteBtn.hidden = false;
      say("In call 0:00", "good");
      ticker = setInterval(() => say("In call " + clock() + (call && call.isMuted() ? " (muted)" : ""), "good"), 1000);
    });
    call.on("disconnect", () => finish());
    call.on("cancel", () => finish());
    call.on("reject", () => finish());
    // 31005: Twilio hung up its side, which is also how a busy or unreachable number ends. Not a fault here.
    call.on("error", e => finish(e && e.code === 31005 ? "" : explain(e)));
  }

  callBtn.addEventListener("click", start);
  hangupBtn.addEventListener("click", () => {
    if (call) call.disconnect();
    else if (device) device.disconnectAll();
    finish();
  });
  muteBtn.addEventListener("click", () => {
    if (!call) return;
    call.mute(!call.isMuted());
    muteBtn.textContent = call.isMuted() ? "Unmute" : "Mute";
  });

  /* keypad: digits go into the number before a call, and down the line (menus, extensions) during one */
  el("keypad").addEventListener("click", e => {
    const key = e.target.closest("[data-key]");
    if (!key) return;
    if (call && answeredAt) { call.sendDigits(key.dataset.key); return; }
    if (number.readOnly) return;
    number.value += key.dataset.key;
    personId = "";
    who.textContent = "";
    number.focus();
  });
  el("keypad").addEventListener("dblclick", e => {            // double-click 0 for "+"
    const key = e.target.closest('[data-key="0"]');
    if (key && !number.readOnly && number.value.endsWith("00")) number.value = number.value.slice(0, -2) + "+";
  });

  /* typing a name looks people up; typing digits is just a number */
  let lookup = null;
  number.addEventListener("input", () => {
    personId = "";
    who.textContent = "";
    clearTimeout(lookup);
    const term = number.value.trim();
    if (term.length < 2 || !/[a-zঀ-৿@]/i.test(term)) { people.hidden = true; return; }
    lookup = setTimeout(async () => {
      let found = [];
      try { found = (await request(root.dataset.peopleUrl + "?q=" + encodeURIComponent(term))).people; } catch (e) { return; }
      if (number.value.trim() !== term) return;
      people.innerHTML = "";
      found.forEach(p => {
        const li = document.createElement("li");
        li.tabIndex = 0;
        const name = document.createElement("b");
        name.textContent = p.name;
        const sub = document.createElement("div");
        sub.className = "small muted";
        sub.textContent = p.phone + (p.company ? " · " + p.company : "") + (p.blocked ? " · do not contact" : "");
        li.append(name, sub);
        if (p.blocked) li.className = "off";
        else {
          const pick = () => {
            number.value = p.phone; personId = String(p.id); people.hidden = true;
            who.innerHTML = ""; who.append("Calling "); const b = document.createElement("b"); b.textContent = p.name; who.append(b);
            callBtn.focus();
          };
          li.addEventListener("click", pick);
          li.addEventListener("keydown", e => { if (e.key === "Enter") pick(); });
        }
        people.append(li);
      });
      if (!found.length) {
        const li = document.createElement("li");
        li.className = "off small";
        li.textContent = "No one with a phone number matches.";
        people.append(li);
      }
      people.hidden = false;
    }, 220);
  });
  number.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); start(); } });

  if (!window.isSecureContext) say("Calls need a secure (https) address.", "bad");
})();
