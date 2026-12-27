/* AI agent: hear a phone call while it goes on. The caller service sends a copy of both sides' sound; nothing is
   recorded and your microphone stays off. AgentListen.toggle(call) is behind the Listen button of the live view, and
   AgentListen.follow(call) is told about every running call: once you listen, the next call is heard too.
   "Always listen" (a box on the AI agent page, remembered in this browser) listens from the moment the page opens; a
   browser plays sound only after you clicked or typed on the page once, so it asks for that click. */
(function () {
  "use strict";
  const RATES = [8000, 24000];              // the first byte of a piece: 0 the person, 1 the agent
  const DELAY = 0.15, BEHIND = 1;           // seconds: held back against gaps; further behind than this, catch up
  const KEY = "agent-listen-always", box = document.querySelector('[data-el="always"]');
  const hint = document.querySelector('[data-el="always-hint"]');
  let wanted = false, audio = null, now = null, paint = () => {};

  /* Twilio sends no sound before they pick up: while it rings, play the ringing tone of a UK or Irish phone here. */
  let ringer = null;
  function ring(on, id) {
    if (!on && ringer && id !== undefined && ringer.id !== id) return;      // another call is ringing
    if (on && !ringer && audio) {
      const gain = audio.createGain(), a = audio.createOscillator(), b = audio.createOscillator();
      a.frequency.value = 400; b.frequency.value = 450;
      gain.gain.value = 0;
      a.connect(gain); b.connect(gain); gain.connect(audio.destination);
      const t = audio.currentTime + 0.05;
      for (let i = 0; i < 40; i++) {                                   // 2 minutes: brr-brr, two seconds quiet
        const s = t + i * 3;
        [[s, s + 0.4], [s + 0.6, s + 1]].forEach(([on, off]) => {
          gain.gain.setValueAtTime(0.08, on); gain.gain.setValueAtTime(0, off);
        });
      }
      a.start(t); b.start(t); a.stop(t + 120); b.stop(t + 120);
      ringer = { id: id, stop() { try { a.stop(); b.stop(); } catch (e) { /* over */ } gain.disconnect(); } };
    } else if (!on && ringer) { ringer.stop(); ringer = null; }
  }

  function remembered() { try { return localStorage.getItem(KEY) === "1"; } catch (e) { return false; } }
  function remember(on) { try { if (on) localStorage.setItem(KEY, "1"); else localStorage.removeItem(KEY); } catch (e) { /* private window */ } }

  /* Sound needs a click on the page first: until then, say so. */
  function wake() {
    audio = audio || new AudioContext();
    const ready = () => { if (hint) hint.hidden = audio.state === "running" || !wanted; };
    audio.resume().then(ready, ready);
    audio.onstatechange = ready;
    ready();
  }
  ["pointerdown", "keydown"].forEach(e => document.addEventListener(e, () => { if (wanted && audio && audio.state !== "running") audio.resume(); }));

  function address(t) {
    if (t.ws_url) return t.ws_url;
    if (["localhost", "127.0.0.1"].includes(location.hostname)) return `ws://${location.hostname}:${t.ws_port}/agent-audio`;
    return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/agent-audio`;
  }

  function play(c, buffer) {
    const side = new Uint8Array(buffer, 0, 1)[0], pcm = new Int16Array(buffer, 2);
    if (!pcm.length || side > 1) return;
    if (side === 0 && c.at[0] > audio.currentTime + BEHIND) return;        // the agent's speech arrives ahead of time, theirs never should
    const sound = audio.createBuffer(1, pcm.length, RATES[side]), data = sound.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) data[i] = pcm[i] / 32768;
    const source = audio.createBufferSource();
    source.buffer = sound;
    source.connect(audio.destination);
    if (c.at[side] < audio.currentTime) c.at[side] = audio.currentTime + DELAY;
    source.start(c.at[side]);
    c.at[side] += sound.duration;
    c.playing[side].add(source);
    source.onended = () => c.playing[side].delete(source);
  }

  function silence(c, side) {
    c.playing[side].forEach(s => { try { s.stop(); } catch (e) { /* not started yet */ } });
    c.playing[side].clear();
    c.at[side] = 0;
  }

  function end(c, problem) {
    if (now !== c) return;
    now = null;
    if (c.ws && c.ws.readyState <= WebSocket.OPEN) c.ws.close();
    if (problem) { wanted = false; [0, 1].forEach(side => silence(c, side)); }
    paint(c.id, problem || "");
  }

  async function connect(call) {
    const c = now = { id: call.id, at: [0, 0], playing: [new Set(), new Set()], ws: null };
    paint(c.id, "");
    try {
      const resp = await fetch(call.listen_url, { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": document.querySelector("meta[name=csrf]").content } });
      let t = {};
      try { t = await resp.json(); } catch (e) { /* not JSON: handled below */ }
      if (!resp.ok) throw new Error(t.error || "The server did not answer (" + resp.status + ").");
      if (now !== c) return;
      c.ws = new WebSocket(address(t));
      c.ws.binaryType = "arraybuffer";
      c.ws.onopen = () => c.ws.send(JSON.stringify({ listen: t.id, ticket: t.ticket }));
      c.ws.onmessage = e => {
        if (now !== c) return;
        if (typeof e.data !== "string") { play(c, e.data); return; }
        const m = JSON.parse(e.data);
        if (m.type === "listening") { c.ready = true; paint(c.id, ""); }
        else if (m.type === "clear") silence(c, 1);
        else if (m.type === "over") end(c);                                 // what was already sent is still played
        else if (m.type === "error") end(c, m.text);
      };
      c.ws.onclose = () => end(c, c.ready ? "The sound was cut off. Press Listen to try again." : "Could not reach the sound of this call.");
    } catch (e) { end(c, e.message || String(e)); }
  }

  window.AgentListen = {
    onchange(fn) { paint = fn; },
    state(id) { return !wanted ? "off" : now && now.id === id && now.ready ? "on" : "soon"; },
    toggle(call) {
      wanted = !wanted;
      this.heard = null;
      if (!wanted && box && box.checked) { box.checked = false; remember(false); if (hint) hint.hidden = true; }
      if (!wanted) {
        ring(false);
        const c = now;
        if (c) { end(c); [0, 1].forEach(side => silence(c, side)); }
        paint(call.id, "");
        return;
      }
      audio = audio || new AudioContext();                                  // a click is what lets a browser play sound
      audio.resume();
      paint(call.id, "");
      this.follow(call);
    },
    follow(call) {
      ring(wanted && call.state === "ringing" && !!call.listen_url, call.id);
      if (wanted && !now && call.state === "talking" && call.listen_url && this.heard !== call.id) {
        this.heard = call.id;                                               // once per call: after "over" the page may still say "talking"
        connect(call);
      }
    },
  };

  if (box) {
    box.checked = remembered();
    if (box.checked) { wanted = true; wake(); }
    box.addEventListener("change", () => {
      remember(box.checked);
      wanted = box.checked;
      window.AgentListen.heard = null;
      if (wanted) wake();
      else {
        ring(false);
        if (hint) hint.hidden = true;
        const c = now;
        if (c) { end(c); [0, 1].forEach(side => silence(c, side)); }
      }
      if (now || !wanted) paint(now ? now.id : 0, "");
    });
  }
})();
