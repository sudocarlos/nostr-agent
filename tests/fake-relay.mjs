// A relay that misbehaves in ways `nak serve` cannot. Usage: node fake-relay.mjs <port> <events.jsonl> <mode>
// Modes: silent (never answers), cap (serves 3 events per request), refuse (rejects every login but serves everyone),
// hide (leaves out kind 1059 before login, and is late with the first four login challenges)
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";

const [port, file, mode] = process.argv.slice(2);
let connections = 0;

function frame(value) {
  const body = Buffer.from(JSON.stringify(value));
  const header = Buffer.from([0x81, 126, body.length >> 8, body.length & 255]);
  return Buffer.concat([body.length < 126 ? Buffer.from([0x81, body.length]) : header, body]);
}

function matches(filter, event) {
  return (!filter.kinds || filter.kinds.includes(event.kind))
    && (!filter.authors || filter.authors.includes(event.pubkey))
    && (!filter["#p"] || event.tags.some(([name, value]) => name === "p" && filter["#p"].includes(value)))
    && event.created_at >= (filter.since ?? 0) && event.created_at <= (filter.until ?? Infinity);
}

http.createServer((_, res) => res.end("ok")).on("upgrade", (req, socket) => {
  const accept = crypto.createHash("sha1").update(`${req.headers["sec-websocket-key"]}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`).digest("base64");
  socket.on("error", () => {});
  socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
  let loggedIn = false;
  const challenge = () => socket.write(frame(["AUTH", "challenge"]));
  if (mode === "refuse") challenge();
  if (mode === "hide") setTimeout(challenge, connections++ < 4 ? 1000 : 0);

  function handle([type, id, filter]) {
    if (mode === "silent") return;
    if (type === "AUTH") {
      loggedIn = mode !== "refuse";
      socket.write(frame(["OK", id.id, loggedIn, loggedIn ? "" : "restricted: members only"]));
    }
    if (type !== "REQ") return;
    const events = fs.readFileSync(file, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line))
      .filter((event) => matches(filter, event) && (mode !== "hide" || loggedIn || event.kind !== 1059))
      .sort((a, b) => b.created_at - a.created_at);
    for (const event of mode === "cap" ? events.slice(0, 3) : events) socket.write(frame(["EVENT", id, event]));
    socket.write(frame(["EOSE", id]));
  }

  let buffer = Buffer.alloc(0);
  socket.on("data", (data) => {
    buffer = Buffer.concat([buffer, data]);
    while (buffer.length >= 6) {
      let length = buffer[1] & 127;
      const start = length === 126 ? 8 : 6;
      if (length === 126) length = buffer.readUInt16BE(2);
      if (buffer.length < start + length) return;
      const mask = buffer.subarray(start - 4, start);
      const body = Buffer.from(buffer.subarray(start, start + length)).map((byte, i) => byte ^ mask[i % 4]);
      const opcode = buffer[0] & 15;
      buffer = buffer.subarray(start + length);
      if (opcode === 8) socket.end();
      if (opcode === 1) handle(JSON.parse(body.toString()));
    }
  });
}).listen(Number(port), "127.0.0.1");
