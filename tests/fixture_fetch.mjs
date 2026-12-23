// This module is preloaded by the isolated independent-client integration test only.
const fixture = new URL(process.env.PAPER_SYNC_TEST_ORIGIN);
if (fixture.hostname !== "127.0.0.1" || fixture.protocol !== "http:") throw new Error("Use a loopback fixture.");
const realFetch = globalThis.fetch;
globalThis.fetch = (url, options) => {
  const school = new URL(url);
  if (school.origin !== "https://latex.sysu.edu.cn" || options.redirect !== "manual") {
    throw new Error("Unexpected request destination");
  }
  return realFetch(new URL(school.pathname + school.search, fixture), options);
};
