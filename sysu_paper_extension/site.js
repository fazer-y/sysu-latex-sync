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

  // Some Overleaf CE versions supply the folder IDs only in the normal joinProjectResponse.
  async function rootFromProjectConnection() {
    const query = "?projectId=" + project + "&t=";
    const handshake = await (await request("/socket.io/1/" + query + Date.now())).text();
    const sid = handshake.split(":")[0];
    if (!/^[A-Za-z0-9_-]+$/.test(sid) || !handshake.includes("xhr-polling")) {
      throw new SiteError("unsupported_project_tree", "The project did not offer a compatible file tree.");
    }
    const poll = "/socket.io/1/xhr-polling/" + encodeURIComponent(sid) + query;
    const post = body => request(poll + Date.now(), {
      method: "POST", headers: {"Content-Type": "text/plain;charset=UTF-8"}, body
    });
    try {
      for (let attempt = 0; attempt < 4; attempt++) {
        const text = await (await request(poll + Date.now())).text();
        for (const packet of socketPackets(text)) {
          if (packet.startsWith("2::")) await post("2::");
          if (!packet.startsWith("5:::")) continue;
          let event;
          try { event = JSON.parse(packet.slice(4)); } catch { continue; }
          const model = event?.args?.[0]?.project;
          if (event.name !== "joinProjectResponse" || !model) continue;
          const joinedId = model._id || model.id;
          if (joinedId && joinedId !== project) throw new SiteError("wrong_project", "Joined project did not match.");
          if (objectId.test(model.rootFolder?.[0]?._id)) return model.rootFolder[0];
        }
      }
      throw new SiteError("unsupported_project_tree", "The school did not return the project's folder IDs.");
    } finally {
      if (!signal.aborted) await post("0::").catch(() => {});
    }
  }

  async function upload(name, body) {
    const parts = typeof name === "string" ? name.split("/") : [];
    if (!parts.length || parts.some(p => !p || p === "." || p === ".." || /[\\:\0]/.test(p))) {
      throw new SiteError("invalid_path", "A project-relative file path is required.");
    }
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
    upload
  };
}
