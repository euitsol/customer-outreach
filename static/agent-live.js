/* AI agent: who is on the phone and what is said, as it happens. The page asks every second or two while a call
   runs (every three otherwise, not at all in a hidden tab), and renews its lists when something changed. */
(function () {
  "use strict";
  const root = document.getElementById("live");
  if (!root) return;
  const note = root.querySelector('[data-el="note"]'), box = root.querySelector('[data-el="calls"]');
  const only = Number(root.dataset.only || 0), idle = note.textContent;
  const cards = {};                 // conversation id -> {el, talk, count, last}
  let watching = only, stamp = null, timer = null;

  function make(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  }

  function clock(s) { return s === null ? "" : Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }

  function card(c) {
    const el = make("div", "live-call"), head = make("div", "live-head"), talk = make("div", "agent-talk");
    const k = { el: el, dot: make("span", "live-dot"), state: make("span", "small"), talk: talk, foot: make("div", "row small mt1"), lines: [] };
    head.append(k.dot, make("b", "", c.who), k.state);
    el.append(head, make("div", "small muted", [c.phone !== c.who ? c.phone : "", c.company && (c.own_phone || !c.phone ? "playing " + c.company : c.company),
      c.script, c.talker + " talks", c.started_by && "started by " + c.started_by, c.own_phone ? "rehearsal" : ""].filter(Boolean).join(" · ")), talk, k.foot);
    if (c.listen_url && window.AgentListen) {
      k.listen = make("button", "btn btn-sm", "Listen");
      k.listen.type = "button";
      k.listen.addEventListener("click", () => AgentListen.toggle(k.call));
      k.heard = make("span", "small muted");
      k.foot.append(k.listen, k.heard);
    }
    if (c.hangup_url && !only) {
      k.stop = make("button", "btn btn-sm btn-solid-danger", "Hang up");
      k.stop.type = "button";
      k.stop.addEventListener("click", async () => {
        k.stop.disabled = true;
        const resp = await fetch(c.hangup_url, { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": document.querySelector("meta[name=csrf]").content }, body: new URLSearchParams({ stop: "1" }) });
        if (!resp.ok) { k.stop.disabled = false; k.stop.textContent = "Could not hang up, try again"; }
      });
      k.foot.append(k.stop);
    }
    if (!only) { const a = make("a", "", "Open the conversation"); a.href = c.url; k.foot.append(a); }
    box.prepend(el);
    return k;
  }

  function show(c) {
    const k = cards[c.id] || (cards[c.id] = card(c));
    const names = { ringing: "Ringing…", talking: "On the phone " + clock(c.seconds), over: "Call over: " + (c.outcome || c.error || "ended") + (c.seconds ? " (" + clock(c.seconds) + ")" : "") };
    k.state.textContent = c.phone || c.state !== "talking" ? names[c.state] : "Talking " + clock(c.seconds);
    k.dot.classList.toggle("on", c.state !== "over");
    if (k.stop) k.stop.hidden = c.state === "over";
    k.call = c;
    if (k.listen) {
      k.listen.hidden = k.heard.hidden = c.state === "over";
      AgentListen.follow(c);
      sound(c.id);
    }
    const words = c.transcript.map(t => [t.who === "agent" ? "agent" : "person", t.who === "agent" ? (c.talker === "Claude" ? "Claude" : "Agent") : "Them", t.text]);
    if (c.state === "over") c.did.forEach(d => words.push(["action", "", d]));
    const atEnd = k.talk.scrollHeight - k.talk.scrollTop - k.talk.clientHeight < 40;      // don't pull someone who is reading back
    words.forEach((w, i) => {
      if (k.lines[i] && k.lines[i].key === w.join("|")) return;
      const div = make("div", "said " + w[0]);
      if (w[1]) div.append(make("b", "", w[1]));
      div.append(w[2]);
      if (k.lines[i]) k.lines[i].el.replaceWith(div); else k.talk.append(div);
      k.lines[i] = { key: w.join("|"), el: div };
    });
    if (atEnd) k.talk.scrollTop = k.talk.scrollHeight;
  }

  /* The Listen button of one call; `problem` says why there is no sound. */
  function sound(id, problem) {
    const k = cards[id];
    if (!k || !k.listen) return;
    const state = AgentListen.state(id);
    k.listen.textContent = state === "off" ? "Listen" : "Stop listening";
    if (problem) k.heard.textContent = problem;
    else if (state !== "off") k.heard.textContent = state === "on" ? "You hear both sides. They can't hear you." : k.call.state === "ringing" ? "The sound starts when they pick up." : "Connecting the sound…";
    else if (problem === "") k.heard.textContent = "";
  }
  if (window.AgentListen) AgentListen.onchange(sound);

  /* Planned calls and past conversations: take the fresh lists out of the same page; what is typed in forms stays. */
  async function renew() {
    const list = document.getElementById("planned-list");
    if (list && list.querySelector("details.change-time[open], .plan-check:checked")) return false;   // being typed in or ticked: later
    const resp = await fetch(location.href, { credentials: "same-origin" });
    if (!resp.ok) return false;
    const fresh = new DOMParser().parseFromString(await resp.text(), "text/html");
    ["approvals", "planned-list", "past"].forEach(id => {
      const now = document.getElementById(id), then = fresh.getElementById(id);
      if (now && then) now.replaceWith(document.importNode(then, true));
    });
    return true;
  }

  async function ask() {
    clearTimeout(timer);
    let wait = 3000;
    if (!document.hidden) {
      try {
        const resp = await fetch(root.dataset.url + (watching ? "?also=" + watching : ""), { credentials: "same-origin" });
        if (resp.redirected || !resp.ok) throw new Error();
        const got = await resp.json(), calls = got.calls.filter(c => !only || c.id === only);
        const running = calls.filter(c => c.state !== "over");
        if (only && calls.length && !running.length) { location.reload(); return; }
        Object.keys(cards).forEach(id => { if (!calls.some(c => String(c.id) === id)) { cards[id].el.remove(); delete cards[id]; } });
        calls.slice().reverse().forEach(c => { if (c.state !== "over" || cards[c.id]) show(c); });
        if (running.length && !only) watching = running[0].id;
        note.textContent = running.length ? "" : only ? note.textContent : idle;
        if (only && calls.some(c => c.transcript.length)) note.textContent = "";
        if (stamp === null || stamp === got.stamp || only || await renew()) stamp = got.stamp;
        wait = running.length ? 1500 : 3000;
      } catch (e) { note.textContent = "The live view lost its connection; trying again…"; }
    }
    timer = setTimeout(ask, wait);
  }

  /* Ticking planned calls for the bar above the list ("They all said yes", "Remove"). */
  const bar = document.getElementById("plan-bulk");
  function ticked() {
    const all = [...document.querySelectorAll(".plan-check")], on = all.filter(c => c.checked);
    bar.querySelector('[data-el="plan-count"]').textContent = on.length;
    bar.classList.toggle("hidden", !on.length);
    bar.querySelector('[data-el="plan-yes"]').disabled = !on.some(c => c.dataset.waiting === "1");
    const master = document.querySelector(".plan-check-all");
    if (master) { master.checked = on.length && on.length === all.length; master.indeterminate = on.length && on.length < all.length; }
  }
  if (bar) {
    document.addEventListener("change", e => {
      if (e.target.classList.contains("plan-check-all")) document.querySelectorAll(".plan-check").forEach(c => { c.checked = e.target.checked; });
      if (e.target.classList.contains("plan-check-all") || e.target.classList.contains("plan-check")) ticked();
    });
    bar.querySelector('[data-el="plan-clear"]').addEventListener("click", e => {
      e.preventDefault();
      document.querySelectorAll(".plan-check").forEach(c => { c.checked = false; });
      ticked();
    });
  }

  document.addEventListener("ai-call-started", ask);        // agent.js: started on this very page
  document.addEventListener("visibilitychange", () => { if (!document.hidden) ask(); });
  ask();
})();
