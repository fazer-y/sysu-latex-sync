// CI adapter for the Chrome port. The actual CLI, native host, worker, multipart
// requests and ZIP readbacks run unchanged against the local test server.
import {spawn} from "node:child_process";
import path from "node:path";
import {fileURLToPath} from "node:url";

const [python, extension, fixture] = process.argv.slice(2);
const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const listeners = () => {
  const callbacks = [];
  return {addListener(fn) { callbacks.push(fn); }, emit(...args) { callbacks.forEach(fn => fn(...args)); }};
};
const realFetch = globalThis.fetch;
globalThis.fetch = (url, options) => {
  const target = new URL(url);
  if (target.origin !== "https://latex.sysu.edu.cn" || options.credentials !== "include") {
    throw new Error("Unexpected site or missing browser credentials mode.");
  }
  const headers = new Headers(options.headers);
  headers.set("X-Fixture-Session", "unit-test");
  return realFetch(fixture + target.pathname + target.search, {...options, headers});
};
let child;
globalThis.chrome = {
  alarms: {create() {}, onAlarm: listeners()},
  runtime: {
    onInstalled: listeners(), onStartup: listeners(),
    connectNative(name) {
      if (name !== "edu.sysu.paper_sync") throw new Error("Unexpected native host");
      child = spawn(python, ["-c", "from paper_bridge import host_main; raise SystemExit(host_main())",
        "chrome-extension://" + extension + "/"], {cwd: root, windowsHide: true, stdio: ["pipe","pipe","inherit"]});
      const onMessage = listeners(), onDisconnect = listeners();
      let buffer = Buffer.alloc(0);
      child.stdout.on("data", bytes => {
        buffer = Buffer.concat([buffer, bytes]);
        while (buffer.length >= 4 && buffer.length >= 4 + buffer.readUInt32LE()) {
          const n = buffer.readUInt32LE();
          const frame = JSON.parse(buffer.subarray(4, n + 4).toString());
          buffer = buffer.subarray(n + 4);
          onMessage.emit(frame);
        }
      });
      child.on("exit", () => { onDisconnect.emit(); });
      return {onMessage, onDisconnect, postMessage(frame) {
        const data = Buffer.from(JSON.stringify(frame));
        const size = Buffer.alloc(4);
        size.writeUInt32LE(data.length);
        child.stdin.write(Buffer.concat([size,data]));
      }};
    }
  }
};
await import("../sysu_paper_extension/background.js");
process.stdin.resume();
process.stdin.on("end", () => { child?.stdin.end(); });
