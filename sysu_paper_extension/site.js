// Project-limited HTTPS operations. The browser supplies its own site session.
const origin = "https://latex.sysu.edu.cn";
const objectId = /^[a-f0-9]{24}$/;

export class SiteError extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}

function decodeHtml(value) {
  const named = {amp: "&", quot: '"', apos: "'", lt: "<", gt: ">"};
  return value.replace(/&(amp|quot|apos|lt|gt|#x[\da-f]+|#\d+);/gi, (_, key) => {
    const lower = key.toLowerCase();
    if (Object.hasOwn(named, lower)) return named[lower];
    const hex = lower.startsWith("#x");
    const cp = Number.parseInt(lower.slice(hex ? 2 : 1), hex ? 16 : 10);
    return cp >= 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : "";
  });
}

function metadata(html) {
  const result = new Map();
  for (const [tag] of html.matchAll(/<meta\b[^>]*>/gi)) {
    const attributes = {};
    for (const match of tag.matchAll(/\b(name|content)\s*=\s*(["'])(.*?)\2/gis)) {
      attributes[match[1].toLowerCase()] = decodeHtml(match[3]);
    }
    if (attributes.name) result.set(attributes.name, attributes.content || "");
  }
  return result;
}

function decodeWireText(value) {
  if (typeof value !== "string" || !value) return value ?? "";
  let hasHighByte = false;
  const bytes = new Uint8Array(value.length);
  for (let i = 0; i < value.length; i++) {
    const code = value.charCodeAt(i);
    if (code > 0xff) return value;
    if (code >= 0x80) hasHighByte = true;
    bytes[i] = code;
  }
  if (!hasHighByte) return value;
  try {
    return new TextDecoder("utf-8", {fatal: true}).decode(bytes);
  } catch {
    return value;
  }
}

function collectDocs(folder, prefix = "", out = []) {
  if (!folder || typeof folder !== "object") return out;
  for (const doc of folder.docs || []) {
    if (doc && objectId.test(doc._id) && typeof doc.name === "string") {
      out.push({id: doc._id, path: prefix + doc.name});
    }
  }
  for (const child of folder.folders || []) {
    if (child && typeof child.name === "string") {
      collectDocs(child, prefix + child.name + "/", out);
    }
  }
  return out;
}

function locateSpan(lines, offset, length) {
  const safeOffset = Math.max(0, Number.isFinite(offset) ? offset : 0);
  const safeLen = Math.max(0, Number.isFinite(length) ? length : 0);
  const findPos = target => {
    let pos = 0;
    for (let i = 0; i < lines.length; i++) {
      const lineLen = lines[i].length;
      if (target <= pos + lineLen) return {line: i + 1, col: target - pos + 1};
      pos += lineLen + 1; // '\n'
    }
    const lastIdx = Math.max(0, lines.length - 1);
    return {line: lastIdx + 1, col: (lines[lastIdx]?.length ?? 0) + 1};
  };
  const start = findPos(safeOffset);
  const end = safeLen > 0 ? findPos(safeOffset + safeLen) : start;
  const startLineIdx = start.line - 1;
  const endLineIdx = Math.min(end.line - 1, startLineIdx + 2);
  let context;
  if (startLineIdx === endLineIdx) {
    const lineText = lines[startLineIdx] ?? "";
    if (lineText.length <= 360) {
      context = lineText;
    } else {
      const from = Math.max(0, start.col - 1 - 160);
      const to = Math.min(lineText.length, end.col - 1 + 160);
      context = (from > 0 ? "..." : "") + lineText.slice(from, to) + (to < lineText.length ? "..." : "");
    }
  } else {
    context = lines.slice(startLineIdx, endLineIdx + 1).join("\n").slice(0, 400);
  }
  return {
    start_line: start.line,
    start_col: start.col,
    end_line: end.line,
    end_col: end.col,
    context
  };
}

function findDocByPath(folder, targetPath, prefix = "") {
  if (!folder || typeof folder !== "object") return null;
  for (const doc of folder.docs || []) {
    if (doc && objectId.test(doc._id) && typeof doc.name === "string" && (prefix + doc.name) === targetPath) {
      return doc._id;
    }
  }
  for (const child of folder.folders || []) {
    if (child && typeof child.name === "string") {
      const found = findDocByPath(child, targetPath, prefix + child.name + "/");
      if (found) return found;
    }
  }
  return null;
}

function splitLineTokens(text) {
  const parts = text.split("\n");
  return parts.map((line, i) => (i < parts.length - 1 ? line + "\n" : line));
}

function trimHunk(offset, delText, insText) {
  let start = 0;
  const maxPrefix = Math.min(delText.length, insText.length);
  while (start < maxPrefix && delText.charCodeAt(start) === insText.charCodeAt(start)) start++;
  let delEnd = delText.length;
  let insEnd = insText.length;
  while (delEnd > start && insEnd > start && delText.charCodeAt(delEnd - 1) === insText.charCodeAt(insEnd - 1)) {
    delEnd--;
    insEnd--;
  }
  return {
    offset: offset + start,
    del: delText.slice(start, delEnd),
    ins: insText.slice(start, insEnd)
  };
}

function applyOpsLocally(text, ops) {
  let current = text;
  for (const op of ops) {
    if (typeof op.d === "string") {
      if (current.slice(op.p, op.p + op.d.length) !== op.d) {
        throw new SiteError("ot_error", "Local OT verification failed on delete.");
      }
      current = current.slice(0, op.p) + current.slice(op.p + op.d.length);
    }
    if (typeof op.i === "string") {
      current = current.slice(0, op.p) + op.i + current.slice(op.p);
    }
  }
  return current;
}

function computeOtOps(oldText, newText) {
  if (oldText === newText) return [];
  const oldTokens = splitLineTokens(oldText);
  const newTokens = splitLineTokens(newText);
  let prefix = 0;
  while (prefix < oldTokens.length && prefix < newTokens.length && oldTokens[prefix] === newTokens[prefix]) {
    prefix++;
  }
  let suffix = 0;
  while (
    suffix < (oldTokens.length - prefix) &&
    suffix < (newTokens.length - prefix) &&
    oldTokens[oldTokens.length - 1 - suffix] === newTokens[newTokens.length - 1 - suffix]
  ) {
    suffix++;
  }
  let baseOffset = 0;
  for (let i = 0; i < prefix; i++) baseOffset += oldTokens[i].length;

  const a = oldTokens.slice(prefix, oldTokens.length - suffix);
  const b = newTokens.slice(prefix, newTokens.length - suffix);
  const hunks = [];

  if (a.length * b.length <= 2500000) {
    const n = a.length;
    const m = b.length;
    const dp = new Int32Array((n + 1) * (m + 1));
    const stride = m + 1;
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        if (a[i] === b[j]) {
          dp[i * stride + j] = dp[(i + 1) * stride + (j + 1)] + 1;
        } else {
          const down = dp[(i + 1) * stride + j];
          const right = dp[i * stride + (j + 1)];
          dp[i * stride + j] = down >= right ? down : right;
        }
      }
    }
    let i = 0, j = 0, pos = baseOffset;
    let curOffset = pos, delBuf = "", insBuf = "";
    const flush = () => {
      if (delBuf || insBuf) {
        const trimmed = trimHunk(curOffset, delBuf, insBuf);
        if (trimmed.del || trimmed.ins) hunks.push(trimmed);
        delBuf = "";
        insBuf = "";
      }
    };
    while (i < n || j < m) {
      if (i < n && j < m && a[i] === b[j]) {
        flush();
        pos += a[i].length;
        i++;
        j++;
      } else if (i < n && (j === m || dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)])) {
        if (!delBuf && !insBuf) curOffset = pos;
        delBuf += a[i];
        pos += a[i].length;
        i++;
      } else {
        if (!delBuf && !insBuf) curOffset = pos;
        insBuf += b[j];
        j++;
      }
    }
    flush();
  } else {
    const trimmed = trimHunk(baseOffset, a.join(""), b.join(""));
    if (trimmed.del || trimmed.ins) hunks.push(trimmed);
  }

  // Emit from highest offset to lowest so earlier offsets never shift.
  hunks.sort((x, y) => y.offset - x.offset);
  const ops = [];
  for (const h of hunks) {
    if (h.del) ops.push({p: h.offset, d: h.del});
    if (h.ins) ops.push({p: h.offset, i: h.ins});
  }
  if (applyOpsLocally(oldText, ops) !== newText) {
    throw new SiteError("ot_error", "Computed OT operations failed local self-check.");
  }
  return ops;
}

function formatUser(user) {
  if (!user || typeof user !== "object") return null;
  const fullName = [user.first_name, user.last_name].filter(Boolean).join(" ").trim();
  return {
    id: user._id || user.id || null,
    name: fullName || user.email || user._id || user.id || null,
    email: user.email || null
  };
}

function socketPackets(text) {
  if (!text.startsWith("\ufffd")) return [text];
  const packets = [];
  let at = 0;
  while (text[at] === "\ufffd") {
    const end = text.indexOf("\ufffd", at + 1);
    if (end === -1) break;
    const length = Number(text.slice(at + 1, end));
    if (!Number.isSafeInteger(length) || length <= 0 || end + 1 + length > text.length) break;
    at = end + 1;
    packets.push(text.slice(at, at + length));
    at += length;
  }
  return packets;
}

export function schoolClient(project, signal, fetchImpl = fetch) {
  if (!objectId.test(project)) throw new SiteError("invalid_project", "Invalid project ID.");
  const projectPath = "/project/" + project;

  async function request(path, options = {}) {
    const timeoutMs = options.timeoutMs ?? 120000;
    const {timeoutMs: _ignored, ...fetchOptions} = options;
    const response = await fetchImpl(origin + path, {
      credentials: "include", cache: "no-store", redirect: "manual", ...fetchOptions,
      signal: AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)])
    });
    if (response.status === 401) {
      throw new SiteError("authorization_required", "The school returned HTTP 401.");
    }
    if (response.type === "opaqueredirect" ||
        (response.status >= 300 && response.status < 400)) {
      throw new SiteError("authorization_required", "The school redirected the request to sign-in.");
    }
    if (response.status === 403) throw new SiteError("permission_denied", "The school returned HTTP 403.");
    if (response.status === 429) throw new SiteError("rate_limited", "The school returned HTTP 429.");
    if (!response.ok) throw new SiteError("service_error", "School HTTP status " + response.status);
    return response;
  }

  async function readJson(response) {
    if (response.headers.get("content-type")?.includes("text/html")) {
      throw new SiteError("authorization_required", "The school returned an HTML page instead of JSON.");
    }
    try {
      return await response.json();
    } catch {
      throw new SiteError("unexpected_response", "The school did not return valid JSON.");
    }
  }

  async function projectPage() {
    const html = await (await request(projectPath)).text();
    const meta = metadata(html);
    const csrf = meta.get("ol-csrfToken");
    let model;
    if (meta.get("ol-project")) {
      try { model = JSON.parse(meta.get("ol-project")); } catch { /* A different server layout may use the socket. */ }
    }
    const pageId = meta.get("ol-project_id") || meta.get("ol-projectId") || model?._id || model?.id;
    if (pageId && pageId !== project) throw new SiteError("wrong_project", "Project identity did not match.");
    if (!csrf || (!pageId && !/\bid=["']ide-root["']/.test(html))) {
      const signin = /type\s*=\s*["']password["']|<title>[^<]*(登录|sign in|log in)/i.test(html);
      throw new SiteError(signin ? "authorization_required" : "unsupported_project_page",
        "The response did not identify an authenticated project editor.");
    }
    return {csrf, root: model?.rootFolder?.[0]};
  }

  // Open a temporary Socket.IO v0.9 xhr-polling session joined to this project.
  async function withProjectSocket(handler) {
    const query = "?projectId=" + project + "&t=";
    const handshake = await (await request("/socket.io/1/" + query + Date.now())).text();
    const sid = handshake.split(":")[0];
    if (!/^[A-Za-z0-9_-]+$/.test(sid) || !handshake.includes("xhr-polling")) {
      throw new SiteError("unsupported_project_tree", "The project did not offer a compatible file tree.");
    }
    const poll = "/socket.io/1/xhr-polling/" + encodeURIComponent(sid) + query;
    const post = (body, timeoutMs = 15000) => request(poll + Date.now(), {
      method: "POST", timeoutMs, headers: {"Content-Type": "text/plain;charset=UTF-8"}, body
    });
    let nextAckId = 0;
    const pendingPackets = [];

    async function readPackets(timeoutMs) {
      if (pendingPackets.length) return pendingPackets.splice(0);
      const text = await (await request(poll + Date.now(), timeoutMs ? {timeoutMs} : {})).text();
      return socketPackets(text);
    }

    async function emitWithAck(eventName, args, maxPolls = 12) {
      const ackId = ++nextAckId;
      await post("5:" + ackId + "+::" + JSON.stringify({name: eventName, args}));
      const prefix = "6:::" + ackId;
      for (let attempt = 0; attempt < maxPolls; attempt++) {
        const packets = await readPackets();
        for (let i = 0; i < packets.length; i++) {
          const packet = packets[i];
          if (packet.startsWith("2::")) {
            await post("2::");
            continue;
          }
          if (packet === prefix) {
            pendingPackets.push(...packets.slice(i + 1));
            return [];
          }
          if (packet.startsWith(prefix + "+")) {
            pendingPackets.push(...packets.slice(i + 1));
            try {
              return JSON.parse(packet.slice(prefix.length + 1));
            } catch {
              throw new SiteError("unexpected_response", "Invalid Socket.IO ACK payload for " + eventName);
            }
          }
        }
      }
      throw new SiteError("transport_timeout", "Timed out waiting for " + eventName + " response.");
    }

    try {
      let projectModel = null;
      let sawConnectionAccepted = false;
      for (let attempt = 0; attempt < 6 && !projectModel; attempt++) {
        const packets = await readPackets();
        for (const packet of packets) {
          if (packet.startsWith("2::")) {
            await post("2::");
            continue;
          }
          if (!packet.startsWith("5:::")) continue;
          let event;
          try { event = JSON.parse(packet.slice(4)); } catch { continue; }
          if (event.name === "connectionAccepted") {
            sawConnectionAccepted = true;
            continue;
          }
          const model = event?.args?.[0]?.project;
          if (event.name !== "joinProjectResponse" || !model) continue;
          const joinedId = model._id || model.id;
          if (joinedId && joinedId !== project) throw new SiteError("wrong_project", "Joined project did not match.");
          projectModel = model;
          break;
        }
        if (!projectModel && sawConnectionAccepted && attempt >= 1) {
          const ack = await emitWithAck("joinProject", [{project_id: project}]);
          const candidate = ack?.[1]?.project || ack?.[1];
          if (candidate && candidate.rootFolder) projectModel = candidate;
        }
      }
      if (!projectModel || !objectId.test(projectModel.rootFolder?.[0]?._id)) {
        throw new SiteError("unsupported_project_tree", "The school did not return the project's folder IDs.");
      }
      return await handler({projectModel, emitWithAck, post, readPackets, nextId: () => ++nextAckId});
    } finally {
      if (!signal.aborted) await post("0::", 5000).catch(() => {});
    }
  }

  // Some Overleaf CE versions supply the folder IDs only in the normal joinProjectResponse.
  async function rootFromProjectConnection() {
    return await withProjectSocket(async ({projectModel}) => projectModel.rootFolder[0]);
  }

  async function review(filterPath, consume) {
    let threads = {};
    let threadsSupported = true;
    try {
      const reply = await request(projectPath + "/threads", {headers: {Accept: "application/json"}});
      const parsed = await readJson(reply);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) threads = parsed;
    } catch (error) {
      if (error instanceof SiteError && error.status === "service_error" && error.message.includes("404")) {
        threadsSupported = false;
      } else {
        throw error;
      }
    }

    const socketData = await withProjectSocket(async ({projectModel, emitWithAck, post}) => {
      const users = {};
      for (const person of [projectModel.owner, ...(projectModel.members || [])]) {
        const formatted = formatUser(person);
        if (formatted?.id) users[formatted.id] = formatted;
      }
      let docs = collectDocs(projectModel.rootFolder[0]);
      if (filterPath) {
        const target = filterPath.replace(/^\/+/, "");
        docs = docs.filter(doc => doc.path === target);
      }
      const commentAnchors = [];
      const changes = [];
      const docErrors = [];
      for (const doc of docs) {
        try {
          const ack = await emitWithAck("joinDoc", [doc.id, {encodeRanges: true}]);
          const err = ack?.[0];
          if (err) {
            docErrors.push({file: doc.path, error: String(err)});
            continue;
          }
          const rawLines = Array.isArray(ack?.[1]) ? ack[1] : [];
          const lines = rawLines.map(decodeWireText);
          const ranges = [ack?.[4], ack?.[3]].find(
            item => item && typeof item === "object" && !Array.isArray(item) && ("comments" in item || "changes" in item)
          ) || {};
          for (const item of ranges.comments || []) {
            const op = item?.op || {};
            const quote = decodeWireText(op.c || "");
            const loc = locateSpan(lines, op.p, quote.length);
            commentAnchors.push({
              id: item.id || null,
              thread_id: op.t || null,
              doc_id: doc.id,
              file: doc.path,
              offset: op.p ?? 0,
              quote,
              ...loc
            });
          }
          for (const item of ranges.changes || []) {
            const op = item?.op || {};
            const isInsert = typeof op.i === "string";
            const text = decodeWireText(isInsert ? op.i : (op.d || ""));
            const loc = locateSpan(lines, op.p, isInsert ? text.length : 0);
            const meta = item?.metadata || {};
            changes.push({
              id: item.id || null,
              file: doc.path,
              type: isInsert ? "insert" : "delete",
              offset: op.p ?? 0,
              text,
              user_id: meta.user_id || null,
              timestamp: meta.ts ?? null,
              ...loc
            });
          }
        } finally {
          await post("5:::{\"name\":\"leaveDoc\",\"args\":[\"" + doc.id + "\"]}").catch(() => {});
        }
      }
      return {users, scanned_docs: docs.map(d => d.path), comment_anchors: commentAnchors, changes, doc_errors: docErrors};
    });

    const payload = {
      threads_supported: threadsSupported,
      threads,
      ...socketData
    };
    const encoded = new TextEncoder().encode(JSON.stringify(payload));
    return await streamBytes(encoded, consume);
  }

  async function patchExistingDoc(docId, newText, emitWithAck, post, readPackets, nextId, state) {
    const ack = await emitWithAck("joinDoc", [docId, {encodeRanges: true}]);
    if (ack?.[0]) throw new SiteError("ot_error", "joinDoc failed: " + String(ack[0]));
    const rawLines = Array.isArray(ack?.[1]) ? ack[1] : [];
    const version = ack?.[2];
    if (typeof version !== "number") throw new SiteError("ot_error", "Missing document version from joinDoc.");
    const ranges = [ack?.[4], ack?.[3]].find(
      item => item && typeof item === "object" && !Array.isArray(item) && ("comments" in item || "changes" in item)
    ) || {};
    state.hasAnnotations = Boolean((ranges.comments && ranges.comments.length) || (ranges.changes && ranges.changes.length));
    const oldText = rawLines.map(decodeWireText).join("\n");
    const ops = computeOtOps(oldText, newText);
    try {
      if (ops.length === 0) return true;
      const deadline = Date.now() + 20000;
      const seen = [];
      const ackId = nextId();
      const ackPrefix = "6:::" + ackId;
      // Keep a concurrent GET poll open while posting applyOtUpdate with Socket.IO ACK callback.
      let pollPromise = readPackets(20000);
      const postReply = await post("5:" + ackId + "+::" + JSON.stringify({
        name: "applyOtUpdate",
        args: [docId, {doc: docId, op: ops, v: version}]
      }), 15000);
      const postBody = (await postReply.text()).trim();
      seen.push("post=" + postReply.status + ":" + postBody.slice(0, 40));

      while (Date.now() < deadline) {
        let packets;
        try {
          packets = await pollPromise;
        } catch (err) {
          if (err?.name === "TimeoutError" || err?.name === "AbortError") break;
          throw err;
        }
        for (const packet of packets) {
          if (packet.startsWith("2::")) {
            await post("2::", 5000);
            seen.push("2::");
            continue;
          }
          if (packet.startsWith("0::") || packet.startsWith("7:::")) {
            throw new SiteError("ot_error", "Socket closed/errored during OT update: " + packet.slice(0, 160) + " (" + seen.join(", ") + ")");
          }
          if (packet === ackPrefix) {
            seen.push("ack:ok");
            continue;
          }
          if (packet.startsWith(ackPrefix + "+")) {
            let ackArgs;
            try { ackArgs = JSON.parse(packet.slice(ackPrefix.length + 1)); } catch { ackArgs = [packet]; }
            if (Array.isArray(ackArgs) && ackArgs[0]) {
              throw new SiteError("ot_error", "applyOtUpdate callback error: " + JSON.stringify(ackArgs));
            }
            seen.push("ack:" + JSON.stringify(ackArgs));
            continue;
          }
          if (!packet.startsWith("5:::")) {
            seen.push(packet.slice(0, 80));
            continue;
          }
          let event;
          try { event = JSON.parse(packet.slice(4)); } catch { seen.push(packet.slice(0, 80)); continue; }
          seen.push("5:" + (event.name || "?"));
          if (event.name === "otUpdateApplied") {
            const info = event.args?.[0];
            if (!info || !info.doc || info.doc === docId) return true;
          }
          if (event.name === "otUpdateError" || event.name === "forceDisconnect" || event.name === "connectionRejected") {
            throw new SiteError("ot_error", "Overleaf rejected OT update (" + event.name + "): " + JSON.stringify(event.args || []));
          }
        }
        const remaining = deadline - Date.now();
        if (remaining <= 500) break;
        pollPromise = readPackets(Math.max(2000, remaining));
      }
      throw new SiteError("ot_error", "Timed out waiting for otUpdateApplied (seen: " + seen.join(", ") + ")");
    } finally {
      await post("5:::{\"name\":\"leaveDoc\",\"args\":[\"" + docId + "\"]}", 5000).catch(() => {});
    }
  }

  async function tryOtUpload(name, body) {
    let newText;
    try {
      const rawBytes = new Uint8Array(await body.arrayBuffer());
      newText = new TextDecoder("utf-8", {fatal: true}).decode(rawBytes);
    } catch {
      return false; // Binary file -> use regular multipart upload.
    }
    const state = {hasAnnotations: false};
    try {
      return await withProjectSocket(async ({projectModel, emitWithAck, post, readPackets, nextId}) => {
        const docId = findDocByPath(projectModel.rootFolder[0], name);
        if (!docId) return false; // New file or non-doc file -> use regular multipart upload.
        return await patchExistingDoc(docId, newText, emitWithAck, post, readPackets, nextId, state);
      });
    } catch (error) {
      // Never silently overwrite a document that has active comments or tracked changes via full-file upload.
      if (state.hasAnnotations) throw error;
      if (error instanceof SiteError && ["authorization_required", "permission_denied", "wrong_project", "rate_limited"].includes(error.status)) {
        throw error;
      }
      return false;
    }
  }

  async function upload(name, body) {
    const parts = typeof name === "string" ? name.split("/") : [];
    if (!parts.length || parts.some(p => !p || p === "." || p === ".." || /[\\:\0]/.test(p))) {
      throw new SiteError("invalid_path", "A project-relative file path is required.");
    }
    // Prefer minimal-diff OT update for existing text documents so inline review comments stay anchored.
    if (await tryOtUpload(name, body)) return;

    const filename = parts.pop();
    const page = await projectPage();
    let folder = page.root || await rootFromProjectConnection();
    if (!objectId.test(folder._id)) throw new SiteError("unsupported_project_tree", "Invalid root folder metadata.");
    for (const component of parts) {
      const next = (folder.folders || []).find(child => child.name === component);
      if (next) {
        folder = next;
      } else {
        const reply = await request(projectPath + "/folder", {method: "POST",
          headers: {"Content-Type": "application/json", "X-Csrf-Token": page.csrf},
          body: JSON.stringify({parent_folder_id: folder._id, name: component})});
        const created = await readJson(reply);
        folder = {_id: created._id, folders: []};
      }
      if (!objectId.test(folder._id)) throw new SiteError("unsupported_project_tree", "Invalid folder metadata.");
    }
    const form = new FormData();
    form.append("targetFolderId", folder._id);
    form.append("name", filename);
    form.append("type", body.type || "application/octet-stream");
    form.append("qqfile", body, filename);
    const reply = await request(projectPath + "/upload?folder_id=" + folder._id, {
      method: "POST", headers: {"X-Csrf-Token": page.csrf}, body: form
    });
    const receipt = await readJson(reply);
    if (receipt.success === false || (receipt.success !== true && !objectId.test(receipt.entity_id || ""))) {
      throw new SiteError("upload_unconfirmed", "The school did not acknowledge the file.");
    }
  }

  async function postJsonAllowEmpty(path, csrf, payload) {
    const reply = await request(path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Csrf-Token": csrf
      },
      body: JSON.stringify(payload ?? {})
    });
    if (reply.status === 204) return {};
    const text = await reply.text();
    if (!text.trim()) return {};
    if (reply.headers.get("content-type")?.includes("text/html")) {
      throw new SiteError("authorization_required", "The school returned an HTML page instead of JSON.");
    }
    try {
      return JSON.parse(text);
    } catch {
      return {raw: text.slice(0, 200)};
    }
  }

  async function findDocIdForThread(threadId) {
    return await withProjectSocket(async ({projectModel, emitWithAck, post}) => {
      const docs = collectDocs(projectModel.rootFolder[0]);
      for (const doc of docs) {
        try {
          const ack = await emitWithAck("joinDoc", [doc.id, {encodeRanges: true}]);
          if (ack?.[0]) continue;
          const ranges = [ack?.[4], ack?.[3]].find(
            item => item && typeof item === "object" && !Array.isArray(item) && ("comments" in item || "changes" in item)
          ) || {};
          if ((ranges.comments || []).some(item => item?.op?.t === threadId)) {
            return doc.id;
          }
        } finally {
          await post("5:::{\"name\":\"leaveDoc\",\"args\":[\"" + doc.id + "\"]}").catch(() => {});
        }
      }
      return null;
    });
  }

  async function commentAction(rawArgs, consume) {
    let args;
    try {
      args = JSON.parse(rawArgs || "{}");
    } catch {
      throw new SiteError("invalid_request", "Invalid comment action arguments.");
    }
    const action = args.action;
    const threadId = args.thread_id;
    if (typeof threadId !== "string" || !/^[A-Za-z0-9_-]{6,64}$/.test(threadId)) {
      throw new SiteError("invalid_request", "Invalid comment thread ID.");
    }
    const page = await projectPage();
    let result;
    if (action === "reply") {
      if (typeof args.content !== "string" || !args.content.trim()) {
        throw new SiteError("invalid_request", "Reply content cannot be empty.");
      }
      const receipt = await postJsonAllowEmpty(
        projectPath + "/thread/" + encodeURIComponent(threadId) + "/messages",
        page.csrf,
        {content: args.content}
      );
      result = {status: "replied", thread_id: threadId, receipt};
    } else if (action === "resolve" || action === "reopen") {
      let docId = (typeof args.doc_id === "string" && objectId.test(args.doc_id)) ? args.doc_id : null;
      if (!docId) docId = await findDocIdForThread(threadId);
      let receipt;
      let usedDocScoped = false;
      if (docId) {
        try {
          receipt = await postJsonAllowEmpty(
            projectPath + "/doc/" + docId + "/thread/" + encodeURIComponent(threadId) + "/" + action,
            page.csrf,
            {}
          );
          usedDocScoped = true;
        } catch (error) {
          if (!(error instanceof SiteError && error.status === "service_error" && error.message.includes("404"))) {
            throw error;
          }
        }
      }
      if (!usedDocScoped) {
        receipt = await postJsonAllowEmpty(
          projectPath + "/thread/" + encodeURIComponent(threadId) + "/" + action,
          page.csrf,
          {}
        );
      }
      result = {status: action === "resolve" ? "resolved" : "reopened", thread_id: threadId, doc_id: docId, receipt};
    } else {
      throw new SiteError("invalid_request", "Unsupported comment action.");
    }
    const encoded = new TextEncoder().encode(JSON.stringify(result));
    return await streamBytes(encoded, consume);
  }

  async function streamBytes(bytes, consume) {
    let total = 0;
    for (let at = 0; at < bytes.length; at += 128 * 1024) {
      const chunk = bytes.subarray(at, at + 128 * 1024);
      await consume(chunk);
      total += chunk.length;
    }
    return total;
  }

  async function downloadPath(fullPath, accept, consume) {
    const reply = await request(fullPath, {headers: {Accept: accept}});
    if (reply.headers.get("content-type")?.includes("text/html")) {
      throw new SiteError("authorization_required", "The school returned an HTML page instead of project data.");
    }
    const reader = reply.body.getReader();
    let total = 0;
    while (true) {
      const {done, value} = await reader.read();
      if (done) return total;
      total += await streamBytes(value, consume);
    }
  }

  async function compile(consume) {
    const page = await projectPage();
    const reply = await request(projectPath + "/compile", {
      method: "POST",
      timeoutMs: 300000,
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Csrf-Token": page.csrf
      },
      body: JSON.stringify({draft: false, check: "silent", incrementalCompilesEnabled: true})
    });
    const receipt = await readJson(reply);
    const encoded = new TextEncoder().encode(JSON.stringify(receipt));
    return await streamBytes(encoded, consume);
  }

  async function output(outputUrl, consume) {
    if (typeof outputUrl !== "string" || !outputUrl.startsWith("/")) {
      throw new SiteError("invalid_path", "Expected a project-relative output URL.");
    }
    let parsed;
    try {
      parsed = new URL(outputUrl, origin);
    } catch {
      throw new SiteError("invalid_path", "Invalid output URL.");
    }
    const validOutput = new RegExp(
      "^" + projectPath + "/(?:user/[a-f0-9]{24}/)?(?:build/[A-Za-z0-9._-]+/)?output/[A-Za-z0-9._-]+$"
    );
    if (parsed.origin !== origin || !validOutput.test(parsed.pathname)) {
      throw new SiteError("invalid_path", "Output URL is outside this project's build output.");
    }
    const accept = parsed.pathname.endsWith(".pdf") ? "application/pdf" : "text/plain,*/*";
    return await downloadPath(parsed.pathname + parsed.search, accept, consume);
  }

  return {
    check: projectPage,
    snapshot: consume => downloadPath(projectPath + "/download/zip", "application/zip", consume),
    entities: consume => downloadPath(projectPath + "/entities", "application/json", consume),
    compile,
    output,
    review,
    commentAction,
    upload
  };
}
