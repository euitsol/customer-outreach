/* AI agent page: a test conversation. The panel approves it and gives a one-time ticket; the browser takes that
   to the caller service, then sends the microphone and plays the agent's voice. */
(function () {
  "use strict";
  const root = document.getElementById("agent");
  if (!root) return;
  const el = name => root.querySelector(`[data-el="${name}"]`);
  const script = el("script"), company = el("company"), companies = el("companies"), chosen = el("chosen");
  const status = el("status"), startBtn = el("start"), hangupBtn = el("hangup"), muteBtn = el("mute");
  const talk = el("talk"), result = el("result");
  const SPEECH_RATE = 24000, LOUD = 0.015;
  const hint = chosen.textContent;

  let companyId = "";
  let now = null;             // the conversation: {ws, audio, stream, playing, playAt, muted, since, ticker, waits, lastLoud, waiting}

  function say(text, kind) {
    status.textContent = text;
    status.className = "dial-status mt2" + (kind ? " " + kind : "");
  }

  async function request(url, fields) {
    const opts = { credentials: "same-origin" };
    if (fields) {
      opts.method = "POST";
      opts.headers = { "X-CSRF-Token": document.querySelector("meta[name=csrf]").content };
      opts.body = new URLSearchParams(fields);
    }
    const resp = await fetch(url, opts);
    let data = {};
    try { data = await resp.json(); } catch (e) { /* not JSON: handled below */ }
    if (!resp.ok) throw new Error(data.error || (resp.status === 401 ? "You are signed out. Reload the page and sign in." : "The server did not answer (" + resp.status + ")."));
    return data;
  }

  /* where the caller service is: through the proxy, or its own port on your own computer */
  function address() {
    if (root.dataset.wsUrl) return root.dataset.wsUrl;
    if (["localhost", "127.0.0.1"].includes(location.hostname)) return `ws://${location.hostname}:${root.dataset.wsPort}/agent-audio`;
    return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/agent-audio`;
  }

  /* A company whose website was never checked is checked first: `send(anyway)` is asked again when that is done. */
  async function withReport(send, still) {
    let answer = await send(false);
    if (!answer.checking) return answer;
    for (let i = 0; i < 80 && still(); i++) {
      say("Checking the website first, about a minute…", "busy");
      await new Promise(r => setTimeout(r, 3000));
      if (still() && (await request(root.dataset.websiteUrl, { company_id: answer.checking })).ready) break;
    }
    return still() ? send(true) : null;
  }

  /* "Cork, Ireland · Mon 12:24 there" */
  function there(w) {
    if (!w) return "";
    return [w.place, w.time && w.time + " there"].filter(Boolean).join(" · ");
  }

  function explain(e) {
    if (e.name === "NotAllowedError") return "The browser blocked the microphone. Allow microphone access for this site and try again.";
    if (e.name === "NotFoundError") return "No microphone was found on this computer.";
    return e.message || String(e);
  }

  function busy(on) {
    startBtn.hidden = on; hangupBtn.hidden = !on; muteBtn.hidden = true;
    script.disabled = company.disabled = on;
    if (on) companies.hidden = true;
  }

  /* ---- the agent's voice ---- */
  function play(c, buffer) {
    const pcm = new Int16Array(buffer);
    if (!pcm.length) return;
    const ms = Math.round(performance.now() - c.lastLoud);
    if (c.greeted && c.waiting && ms > 150) {            // first sound after you stopped talking; sooner is background noise
      c.waits.push(ms);
      c.ws.send(JSON.stringify({ type: "delay", ms: ms }));
    }
    c.waiting = false; c.greeted = true;
    const sound = c.audio.createBuffer(1, pcm.length, SPEECH_RATE), data = sound.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) data[i] = pcm[i] / 32768;
    const source = c.audio.createBufferSource();
    source.buffer = sound;
    source.connect(c.audio.destination);
    c.playAt = Math.max(c.playAt, c.audio.currentTime + 0.03);
    source.start(c.playAt);
    c.playAt += sound.duration;
    c.playing.add(source);
    source.onended = () => c.playing.delete(source);
  }

  function silence(c) {
    c.playing.forEach(s => { try { s.stop(); } catch (e) { /* not started yet */ } });
    c.playing.clear();
    c.playAt = 0;
  }

  /* ---- your voice ---- */
  function heard(c, buffer) {
    if (c.ws.readyState !== WebSocket.OPEN || !c.ready) return;
    if (c.muted) buffer = new ArrayBuffer(buffer.byteLength);
    const pcm = new Int16Array(buffer);
    let sum = 0;
    for (let i = 0; i < pcm.length; i++) sum += pcm[i] * pcm[i];
    if (Math.sqrt(sum / pcm.length) / 32768 > LOUD && !c.playing.size) { c.lastLoud = performance.now(); c.waiting = true; }
    c.ws.send(buffer);
  }

  /* ---- the conversation as text ---- */
  function line(cls, who, text) {
    const div = document.createElement("div");
    div.className = "said " + cls;
    if (who) { const b = document.createElement("b"); b.textContent = who; div.append(b); }
    div.append(document.createTextNode(text));
    return div;
  }

  function show(c, m) {
    talk.hidden = false;
    if (m.type === "action") talk.append(line("action", "", m.text));
    else {
      const div = line(m.who === "agent" ? "agent" : "person", m.who === "agent" ? "Agent" : "You", m.text);
      if (c.lines[m.n]) c.lines[m.n].replaceWith(div); else talk.append(div);
      c.lines[m.n] = div;
    }
    talk.scrollTop = talk.scrollHeight;
  }

  function stop(c, text, kind) {
    if (now !== c) return;
    now = null;
    clearInterval(c.ticker);
    if (c.stream) c.stream.getTracks().forEach(t => t.stop());
    if (c.ws && c.ws.readyState <= WebSocket.OPEN) c.ws.close();
    silence(c);
    if (c.audio) c.audio.close();
    busy(false);
    muteBtn.textContent = "Mute";
    say(text, kind);
    if (c.url) { result.querySelector("a").href = c.url; result.hidden = false; }
  }

  function tick(c) {
    const s = Math.floor((Date.now() - c.since) / 1000), last = c.waits[c.waits.length - 1];
    say("Talking " + Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") + (c.muted ? " (muted)" : "")
      + (last ? " · last reply took " + (last / 1000).toFixed(1) + " s" : ""), "good");
  }

  function received(c, event) {
    if (now !== c) return;
    if (typeof event.data !== "string") { play(c, event.data); return; }
    const m = JSON.parse(event.data);
    if (m.type === "ready") {
      c.ready = true; c.since = Date.now(); muteBtn.hidden = false;
      tick(c);
      c.ticker = setInterval(() => tick(c), 1000);
    } else if (m.type === "clear") silence(c);
    else if (m.type === "error") { c.closing = true; stop(c, m.text, "bad"); }
    else if (m.type === "ended") {                       // let the goodbye finish
      c.closing = true; c.ready = false;
      const left = Math.max(0, c.playAt - c.audio.currentTime);
      setTimeout(() => stop(c, m.how === "time_limit" ? "The time limit was reached" : "The agent ended the call", "good"), left * 1000 + 200);
    } else if (m.type === "text" || m.type === "action") show(c, m);
  }

  async function start() {
    if (now || ringing) return;
    if (company.value.trim() && !companyId) { say("Pick the company from the list, or empty the box.", "bad"); company.focus(); return; }
    const c = now = { playing: new Set(), playAt: 0, waits: [], lines: {}, muted: false };
    busy(true);
    talk.textContent = ""; talk.hidden = true; result.hidden = true;
    say("Allow the microphone if the browser asks…", "busy");
    try {
      if (!window.isSecureContext) throw new Error("The microphone needs a secure (https) address.");
      c.audio = new AudioContext();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (now !== c) { stream.getTracks().forEach(t => t.stop()); return; }         // hung up while connecting
      c.stream = stream;
      say("Connecting…", "busy");
      await c.audio.audioWorklet.addModule(root.dataset.micUrl);
      const ticket = await withReport(anyway => request(root.dataset.startUrl, { script_id: script.value, company_id: companyId, anyway: anyway ? "1" : "" }), () => now === c);
      if (now !== c || !ticket) return;
      c.url = ticket.url;
      c.ws = new WebSocket(address());
      c.ws.binaryType = "arraybuffer";
      c.ws.onopen = () => c.ws.send(JSON.stringify({ id: ticket.id, ticket: ticket.ticket }));
      c.ws.onmessage = e => received(c, e);
      c.ws.onclose = () => {
        if (!c.closing) stop(c, c.ready ? "The connection was lost" : "Could not reach the AI agent service. Ask whoever runs the server to check the caller container.", "bad");
      };
      const mic = new AudioWorkletNode(c.audio, "agent-mic", { numberOfOutputs: 0 });
      mic.port.onmessage = e => heard(c, e.data);
      c.audio.createMediaStreamSource(c.stream).connect(mic);
    } catch (e) {
      stop(c, explain(e), "bad");
    }
  }

  startBtn.addEventListener("click", start);
  hangupBtn.addEventListener("click", () => { if (now) { now.closing = true; stop(now, "You hung up"); } });
  muteBtn.addEventListener("click", () => {
    if (!now) return;
    now.muted = !now.muted;
    muteBtn.textContent = now.muted ? "Unmute" : "Mute";
  });
  window.addEventListener("beforeunload", e => { if (now) e.preventDefault(); });

  /* ---- a phone call by the agent: the server rings, this page only shows how it stands ---- */
  const whom = el("whom"), ringBtn = el("ring"), ringStop = el("ring-stop"), person = el("person"), people = el("people");
  let personId = "", ringing = null;

  function called(call, text, kind) {
    if (ringing !== call) return;
    ringing = null;
    ringBtn.hidden = false; ringStop.hidden = true; startBtn.disabled = false;
    say(text, kind);
    result.querySelector("a").href = call.url; result.hidden = false;
  }

  async function follow(call) {
    if (ringing !== call) return;
    try {
      const state = await request(call.status_url);
      if (state.final) { called(call, "Call over: " + state.outcome, state.status === "completed" ? "good" : "bad"); return; }
      say((state.status === "in-progress" ? "In call with " : "Ringing ") + call.to, state.status === "in-progress" ? "good" : "busy");
    } catch (e) { /* try again */ }
    setTimeout(() => follow(call), 1500);
  }

  if (whom) {
    const which = () => { el("person-box").hidden = whom.value !== ""; };
    whom.addEventListener("change", which);
    which();
    ringBtn.addEventListener("click", async () => {
      if (now || ringing) return;
      if (!whom.value && !personId) { say("Pick the person from the list first.", "bad"); person.focus(); return; }
      if (whom.value && company.value.trim() && !companyId) { say("Pick the company from the list, or empty the box.", "bad"); company.focus(); return; }
      ringBtn.disabled = true; result.hidden = true; talk.hidden = true;
      say("Placing the call…", "busy");
      try {
        const call = await withReport(anyway => request(root.dataset.phoneUrl, { script_id: script.value, own_phone: whom.value, person_id: whom.value ? "" : personId, company_id: whom.value ? companyId : "", anyway: anyway ? "1" : "" }), () => !now);
        if (!call) return;
        ringing = call;
        document.dispatchEvent(new Event("ai-call-started"));
        ringBtn.hidden = true; ringStop.hidden = false; startBtn.disabled = true;
        follow(call);
      } catch (e) { say(e.message, "bad"); } finally { ringBtn.disabled = false; }
    });
    ringStop.addEventListener("click", async () => {
      if (!ringing) return;
      try { await request(ringing.hangup_url, { stop: "1" }); say("Hanging up…", "busy"); } catch (e) { say(e.message, "bad"); }
    });
    const place = el("there");
    findPeople(person, people, p => {
      personId = String(p.id); person.value = p.name;
      place.textContent = there(p.where) + (p.where.open === false ? " · outside your calling hours, plan the call instead" : "");
      place.style.color = p.where.open === false ? "var(--warn)" : "";
      place.hidden = !place.textContent;
    }, () => { personId = ""; place.hidden = true; });
  }

  /* ---- planning calls to several people ---- */
  const planPerson = document.querySelector('[data-el="plan-person"]');
  if (planPerson) {
    const chosenPeople = document.querySelector('[data-el="plan-people"]');
    findPeople(planPerson, document.querySelector('[data-el="plan-found"]'), p => {
      planPerson.value = "";
      planPerson.focus();
      if (chosenPeople.querySelector(`input[value="${p.id}"]`)) return;
      const chip = document.createElement("span"), field = document.createElement("input"), drop = document.createElement("button");
      chip.className = "pill nodot info";
      chip.append(p.name + (there(p.where) ? " · " + there(p.where) : "") + " ");
      field.type = "hidden"; field.name = "person_ids"; field.value = p.id;
      drop.type = "button"; drop.className = "chip-drop"; drop.textContent = "\u00d7"; drop.setAttribute("aria-label", "Remove " + p.name);
      drop.addEventListener("click", () => chip.remove());
      if (!p.ai_ok) chip.append("(needs a yes) ");
      chip.append(field, drop);
      chosenPeople.append(chip);
    }, () => {}, true);
    planPerson.addEventListener("keydown", e => { if (e.key === "Enter") e.preventDefault(); });
  }

  /* Type a name, pick a person who agreed to phone calls, or with `anyone` also those we still have to ask. */
  function findPeople(input, list, pick, changed, anyone) {
    let find = null;
    input.addEventListener("input", () => {
      changed();
      clearTimeout(find);
      const term = input.value.trim();
      if (term.length < 2) { list.hidden = true; return; }
      find = setTimeout(async () => {
        let found = [];
        try { found = (await request(root.dataset.peopleUrl + "?q=" + encodeURIComponent(term))).people; } catch (e) { return; }
        if (input.value.trim() !== term) return;
        list.textContent = "";
        (found.length ? found : [null]).forEach(p => {
          const li = document.createElement("li"), name = document.createElement("b"), sub = document.createElement("div");
          if (!p) { li.className = "off small"; li.textContent = "No one with a phone number matches."; list.append(li); return; }
          name.textContent = p.name;
          sub.className = "small muted";
          sub.textContent = [p.phone, p.company, there(p.where), p.blocked ? "do not contact" : p.ai_ok ? "" : anyone ? "has not agreed yet" : "no permission for calls recorded"].filter(Boolean).join(" · ");
          li.append(name, sub);
          if (p.blocked || !(p.ai_ok || anyone)) li.className = "off";
          else {
            const choose = () => { list.hidden = true; pick(p); };
            li.tabIndex = 0;
            li.addEventListener("click", choose);
            li.addEventListener("keydown", e => { if (e.key === "Enter") choose(); });
          }
          list.append(li);
        });
        list.hidden = false;
      }, 220);
    });
  }

  /* ---- choosing a company ---- */
  let lookup = null;
  company.addEventListener("input", () => {
    companyId = ""; chosen.textContent = hint;
    clearTimeout(lookup);
    const term = company.value.trim();
    if (term.length < 2) { companies.hidden = true; return; }
    lookup = setTimeout(async () => {
      let found = [];
      try { found = (await request(root.dataset.companiesUrl + "?q=" + encodeURIComponent(term))).companies; } catch (e) { return; }
      if (company.value.trim() !== term) return;
      companies.textContent = "";
      found.forEach(f => {
        const li = document.createElement("li"), name = document.createElement("b"), sub = document.createElement("div");
        const known = f.problems === null ? "website not checked yet" : f.problems + " confirmed problem" + (f.problems === 1 ? "" : "s");
        li.tabIndex = 0;
        name.textContent = f.name;
        sub.className = "small muted";
        sub.textContent = f.site + " · " + known;
        li.append(name, sub);
        const pick = () => { companyId = String(f.id); company.value = f.name; companies.hidden = true; chosen.textContent = f.site + ": " + known + ". " + (f.email ? "Email on file: " + f.email : "No email on file, so the agent may ask for one.") + (there(f.where) ? " " + there(f.where) + "." : ""); };
        li.addEventListener("click", pick);
        li.addEventListener("keydown", e => { if (e.key === "Enter") pick(); });
        companies.append(li);
      });
      if (!found.length) {
        const li = document.createElement("li");
        li.className = "off small";
        li.textContent = "No company with a website matches.";
        companies.append(li);
      }
      companies.hidden = false;
    }, 220);
  });
})();
