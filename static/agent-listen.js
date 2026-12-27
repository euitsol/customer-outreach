/* AI agent: hear a phone call while it goes on. The caller service sends a copy of both sides' sound; nothing is
   recorded and your microphone stays off. AgentListen.toggle(call) is behind the Listen button of the live view, and
   AgentListen.follow(call) is told about every running call: once you listen, the next call is heard too. */
(function () {
  "use strict";
  const RATES = [8000, 24000];              // the first byte of a piece: 0 the person, 1 the agent
  const DELAY = 0.15, BEHIND = 1;           // seconds: held back against gaps; further behind than this, catch up
  let wanted = false, audio = null, now = null, paint = () => {};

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
      if (!wanted) {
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
      if (wanted && !now && call.state === "talking" && call.listen_url && this.heard !== call.id) {
        this.heard = call.id;                                               // once per call: after "over" the page may still say "talking"
        connect(call);
      }
    },
  };
})();
