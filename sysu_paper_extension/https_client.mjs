// Independent mode uses only the session established in this client's own olcli configuration.
import {open, readFile} from "node:fs/promises";
import {dirname, join} from "node:path";
import {pathToFileURL} from "node:url";
import {schoolClient, SiteError} from "./site.js";

async function run() {
  const [entry, op, project, path, name, mime] = process.argv.slice(2);
  const config = await import(pathToFileURL(join(dirname(entry), "config.js")).href);
  const sessionName = config.getSessionCookieName();
  let session = config.getSessionCookie();
  if (sessionName !== "overleaf.sid" || !session) {
    throw new SiteError("authorization_required", "This client needs its own school sign-in.");
  }
  const authenticatedFetch = async (url, options) => {
    if (new URL(url).origin !== "https://latex.sysu.edu.cn" || options.redirect !== "manual") {
      throw new SiteError("invalid_origin", "Unexpected destination.");
    }
    const headers = new Headers(options.headers);
    headers.set("Cookie", sessionName + "=" + session);
    const response = await fetch(url, {...options, headers});
    for (const value of response.headers.getSetCookie()) {
      const pair = value.split(";", 1)[0];
      if (pair.startsWith(sessionName + "=")) session = pair.slice(sessionName.length + 1);
    }
    return response;
  };
  const client = schoolClient(project, new AbortController().signal, authenticatedFetch);
  if (op === "check") await client.check();
  else if (op === "snapshot" || op === "entities" || op === "compile") {
    const file = await open(path, "w");
    try { await client[op](block => file.writeFile(block)); }
    finally { await file.close(); }
  } else if (op === "output") {
    const file = await open(path, "w");
    try { await client.output(name, block => file.writeFile(block)); }
    finally { await file.close(); }
  } else if (op === "review") {
    const file = await open(path, "w");
    try { await client.review(name || "", block => file.writeFile(block)); }
    finally { await file.close(); }
  } else if (op === "comment_action") {
    const file = await open(path, "w");
    try { await client.commentAction(name || "{}", block => file.writeFile(block)); }
    finally { await file.close(); }
  } else if (op === "upload") {
    const data = await readFile(path);
    await client.upload(name, new Blob([data], {type: mime}));
  } else {
    throw new SiteError("invalid_operation", "Unsupported operation.");
  }
}
try {
  await run();
  console.log(JSON.stringify({status: "ok"}));
} catch (error) {
  const known = error instanceof SiteError;
  console.log(JSON.stringify({status: known ? error.status : "transport_error",
    detail: known ? error.message : "The independent HTTPS client could not complete the project request."}));
  process.exitCode = 1;
}
