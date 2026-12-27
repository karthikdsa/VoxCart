// Standalone offline contract test for the Streamlit component.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("../voxcart/rtc.js", import.meta.url));
const { default: render } = await import("data:text/javascript;base64," + source.toString("base64"));
const elements = new Map(), events = [], sent = [];
const root = {
  querySelector(id) {
    if (!elements.has(id)) elements.set(id, { textContent: "", currentTime: 0 });
    return elements.get(id);
  }
};
const get = id => root.querySelector("#" + id);
globalThis.window = { isSecureContext: true };
globalThis.cancelAnimationFrame = () => {};
const track = { enabled: true, stop() { this.closed = true; } };
const mediaDevices = {
  async getUserMedia() {
    return { getAudioTracks: () => [track], getTracks: () => [track] };
  }
};
Object.defineProperty(globalThis, "navigator", { value: { mediaDevices } });
let socket;
globalThis.WebSocket = class {
  static OPEN = 1;
  constructor() { socket = this; this.readyState = 1; }
  send(data) { sent.push(JSON.parse(data)); }
  close() { this.readyState = 3; }
};
globalThis.RTCPeerConnection = class {
  addTrack() {}
  createDataChannel() {}
  createOffer() { return { sdp: "test" }; }
  setLocalDescription(sdp) { this.localDescription = sdp; }
  close() {}
};

const cleanup = render({
  parentElement: root,
  data: { ticket: "sample", url: "ws://127.0.0.1:8766" },
  setTriggerValue: (...args) => events.push(args)
});
await get("start").onclick();
socket.onopen();
assert.equal(sent[0].ticket, "sample");
get("mute").onclick();
assert.equal(track.enabled, false);
get("mute").onclick();
assert.equal(track.enabled, true);
const receive = (kind, text) => socket.onmessage({ data: JSON.stringify({ kind, text }) });
receive("partial", "test");
assert.equal(get("customer").textContent, "test");
receive("final", "look up my order");
receive("result", "Order status");
receive("speaking");
get("remote").currentTime = 1.5;
receive("listening");
assert.ok(get("remote").muted);
assert.equal(sent.at(-1).played_ms, 1500);
socket.onclose();
assert.ok(track.closed);
assert.equal(events.length, 1);
assert.equal(get("start").textContent, "Reconnect");
mediaDevices.getUserMedia = async () => { throw new DOMException("Denied", "NotAllowedError"); };
await get("start").onclick();
assert.match(get("status").textContent, /denied/);
cleanup();
console.log("Mock browser checks passed");
