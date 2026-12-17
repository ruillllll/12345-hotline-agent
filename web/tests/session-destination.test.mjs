import assert from "node:assert/strict";
import { test } from "node:test";
import { destinationForUser } from "../src/lib/session-destination.ts";

test("the three local identities open their own pages after login", () => {
  assert.equal(destinationForUser({ username: "hotline_operator", role: "student" }), "/hotline/qa");
  assert.equal(destinationForUser({ username: "policy_admin", role: "gov12345" }), "/hotline/policies/upload");
  assert.equal(destinationForUser({ username: "policy_reviewer", role: "gov12345" }), "/hotline/policies/review");
});

test("general accounts keep their existing entry points", () => {
  assert.equal(destinationForUser({ username: "student", role: "student" }), null);
  assert.equal(destinationForUser({ username: "admin", role: "admin" }), null);
  assert.equal(destinationForUser({ username: "policy_reviewer", role: "student" }), null);
});

test("unmapped government accounts keep the general hotline workbench", () => {
  assert.equal(destinationForUser({ username: "other_operator", role: "gov12345" }), "/hotline");
});

