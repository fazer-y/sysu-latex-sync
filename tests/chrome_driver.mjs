// Starts only an isolated headless browser for the explicit integration test.
import {createRequire} from "node:module";
const [playwrightEntry, executablePath, profile, extension, fixture] = process.argv.slice(2);
const {chromium} = createRequire(import.meta.url)(playwrightEntry);
const context = await chromium.launchPersistentContext(profile, {executablePath, headless: true,
  chromiumSandbox: true, args: ["--disable-extensions-except=" + extension, "--load-extension=" + extension]});
try {
  const page = await context.newPage();
  await page.goto(fixture + "/fixture-sign-in");
  await page.close();
  const worker = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker", {timeout: 20000});
  if (!worker.url().startsWith("chrome-extension://")) throw new Error("Missing test extension.");
  console.log("BACKGROUND_READY");
  process.stdin.resume();
  await new Promise(resolve => process.stdin.on("end", resolve));
} finally {
  await context.close();
}
