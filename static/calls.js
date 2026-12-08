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

  /* the Twilio device, server requests and error wording are shared with phone.js (incoming calls) */
  const phone = window.crmPhone;
  if (!phone) { say("The calling component did not load. Reload the page.", "bad"); return; }
  const request = phone.request, explain = phone.explain, getDevice = phone.device;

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
    if (phone.busy()) { say("Finish the call you are on first.", "bad"); return; }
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
