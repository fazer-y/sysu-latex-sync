import {schoolClient, SiteError} from "./site.js";

const host = "edu.sysu.paper_sync";
const retryAlarm = "reconnect-native-host";
let port;

function toBase64(bytes) {
  let text = "";
  for (let i = 0; i < bytes.length; i += 8192) {
    text += String.fromCharCode(...bytes.subarray(i, i + 8192));
  }
  return btoa(text);
}

function connect() {
  if (port) return;
  const connection = chrome.runtime.connectNative(host);
  port = connection;
  let active;
  function cancel() {
    active?.pending?.reject(new Error("Background request cancelled."));
    active?.abort.abort();
    active = undefined;
  }
  function send(id, message) {
    if (port === connection) connection.postMessage({id, ...message});
  }
  async function execute(job) {
    try {
      const site = schoolClient(job.project, job.abort.signal);
      let size = 0;
      if (job.op === "snapshot" || job.op === "entities" || job.op === "compile") {
        size = await site[job.op](chunk => new Promise((resolve, reject) => {
          job.pending = {resolve, reject};
          send(job.id, {kind: "data", data: toBase64(chunk)});
        }));
      } else if (job.op === "output") {
        size = await site.output(job.name, chunk => new Promise((resolve, reject) => {
          job.pending = {resolve, reject};
          send(job.id, {kind: "data", data: toBase64(chunk)});
        }));
      } else if (job.op === "review") {
        size = await site.review(job.name || "", chunk => new Promise((resolve, reject) => {
          job.pending = {resolve, reject};
          send(job.id, {kind: "data", data: toBase64(chunk)});
        }));
      } else if (job.op === "comment_action") {
        size = await site.commentAction(job.name || "{}", chunk => new Promise((resolve, reject) => {
          job.pending = {resolve, reject};
          send(job.id, {kind: "data", data: toBase64(chunk)});
        }));
      } else if (job.op === "upload") {
        if (job.received !== job.size) throw new SiteError("protocol_error", "Incomplete file.");
        const file = new Blob(job.chunks, {type: job.mime || "application/octet-stream"});
        job.chunks = [];
        await site.upload(job.name, file);
      } else {
        await site.check();
      }
      send(job.id, {kind: "done", size});
    } catch (error) {
      const known = error instanceof SiteError;
      send(job.id, {kind: "error", status: known ? error.status : "transport_error",
        detail: known ? error.message : "The school request stopped before it was verified."});
    } finally {
      if (active === job) active = undefined;
    }
  }
  connection.onMessage.addListener(message => {
    if (message.kind === "cancel") return cancel();
    if (message.kind === "ack" && active?.id === message.id && active.pending) {
      active.pending.resolve();
      active.pending = undefined;
      return;
    }
    if (message.kind === "request") {
      cancel();
      if (!/^[a-f0-9]{32}$/.test(message.id) || !["snapshot","entities","upload","check","compile","output","review","comment_action"].includes(message.op)) return;
      active = {...message, abort: new AbortController(), chunks: [], received: 0, running: false};
      if (active.op !== "upload") {
        active.running = true;
        void execute(active);
      }
      return;
    }
    if (!active || active.id !== message.id || active.op !== "upload" || active.running) return;
    if (message.kind === "data") {
      const bytes = Uint8Array.from(atob(message.data), char => char.charCodeAt(0));
      active.received += bytes.length;
      if (active.received > active.size) {
        send(active.id, {kind: "error", status: "protocol_error", detail: "File exceeded declared length."});
        return cancel();
      }
      active.chunks.push(bytes);
    } else if (message.kind === "end") {
      active.running = true;
      void execute(active);
    }
  });
  connection.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    cancel();
    if (port === connection) port = undefined;
    chrome.alarms.create(retryAlarm, {delayInMinutes: 0.5});
  });
}

chrome.runtime.onInstalled.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === retryAlarm) connect(); });
connect();
