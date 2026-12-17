import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm, rmdir } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { GET, POST } from "../src/app/local-demo-accounts/route.ts";

const host = "localhost:8080";
const priorPath = process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE;
let directory;
let fixture;

before(async () => {
  directory = await mkdtemp(join(tmpdir(), "wenshu-demo-route-"));
  fixture = join(directory, "accounts.json");
  await writeFile(fixture, JSON.stringify({
    hotline_operator: "fake-operator",
    policy_admin: "fake-uploader",
    policy_reviewer: "fake-reviewer",
    OTHER_USER: "fake-non-demo",
  }));
});

after(async () => {
  if (priorPath === undefined) delete process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE;
  else process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = priorPath;
  if (directory) await rm(fixture, { force: true });
  if (directory) await rmdir(directory);
});

function send(username, headers = {}) {
  return new Request("http://" + host + "/local-demo-accounts", {
    method: "POST",
    headers: { host, origin: "http://" + host, "content-type": "application/json", ...headers },
    body: JSON.stringify({ username }),
  });
}

test("standard deployment keeps the local account route disabled", async () => {
  delete process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE;
  const response = await POST(send("policy_admin"));
  assert.equal(response.status, 404);
  assert.equal(response.headers.get("cache-control"), "no-store");
});

test("a local probe returns enabled without credential fields", async () => {
  process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = fixture;
  const response = await GET(new Request("http://" + host + "/local-demo-accounts", { headers: { host } }));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { enabled: true });
  assert.equal(response.headers.get("cache-control"), "no-store");
});

test("POST refuses a forged host, different origin, and non-demo username", async () => {
  process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = fixture;
  for (const request of [
    send("policy_admin", { host: "remote.example:8080" }),
    send("policy_admin", { origin: "https://remote.example" }),
    send("policy_admin", { origin: "null" }),
    send("policy_admin", { "content-type": "text/plain" }),
    send("OTHER_USER"),
  ]) {
    const response = await POST(request);
    assert.ok(response.status >= 400);
    assert.doesNotMatch(await response.text(), /fake-/);
    assert.equal(response.headers.get("cache-control"), "no-store");
  }
});

test("same-origin selects only the requested demo credentials", async () => {
  process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = fixture;
  const response = await POST(send("policy_admin"));
  assert.deepEqual(await response.json(), { username: "policy_admin", password: "fake-uploader" });
  assert.equal(response.headers.get("cache-control"), "no-store");
});

test("unavailable local file returns an error without exposing the path", async () => {
  process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = join(directory, "not-found.json");
  const response = await POST(send("policy_reviewer"));
  assert.equal(response.status, 503);
  assert.doesNotMatch(await response.text(), /not-found/);
});

test("hotline preview allows only loopback with the matching origin", async () => {
  process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE = fixture;
  for (const host of ["127.0.0.1:12345", "localhost:12345"]) {
    const ok = await POST(send("hotline_operator", { host, origin: "http://" + host }));
    assert.equal(ok.status, 200);
    assert.equal((await POST(send("hotline_operator", { host }))).status, 403);
  }
  assert.equal((await GET(new Request("http://example.net:12345/", {
    headers: { host: "example.net:12345" },
  }))).status, 404);
});
