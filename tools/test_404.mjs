// Behaviour test of the 404.html rewrite rules (node --test tools/test_404.mjs).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const NEW = "https://open-experiments.github.io/open-telco-harness/";
const html = readFileSync(new URL("../404.html", import.meta.url), "utf8");
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
assert.equal(scripts.length, 1, "404.html must have exactly one inline script");
const run404 = new Function("location", scripts[0]);

function visit(pathname, search = "", hash = "") {
  let target;
  run404({ pathname, search, hash, replace(u) { target = u; } });
  if (target !== undefined) {
    assert.equal(new URL(target).host, "open-experiments.github.io", target);
    assert.ok(target.startsWith(NEW), target);
  }
  return target;
}

test("keeps the path, query and hash", () => {
  assert.equal(visit("/otel-telco-blueprints/recipes/x/", "?q=1", "#h"), NEW + "recipes/x/?q=1#h");
});

test("old root and bare prefix go to the new root", () => {
  assert.equal(visit("/otel-telco-blueprints"), NEW);
  assert.equal(visit("/otel-telco-blueprints/"), NEW);
});

test("maps the old PDF name to the new one", () => {
  assert.equal(
    visit("/otel-telco-blueprints/proposal/otel-telco-blueprints-proposal.pdf"),
    NEW + "proposal/open-telco-harness-proposal.pdf",
  );
});

test("a leading slash after the prefix lands on exactly the new root", () => {
  assert.equal(visit("/otel-telco-blueprints//evil.com"), NEW);
  assert.equal(visit("/otel-telco-blueprints///evil.com"), NEW);
});

test("hostile paths never leave the new host", () => {
  for (const p of [
    "/otel-telco-blueprints/../x",
    "/otel-telco-blueprints/./x",
    "/otel-telco-blueprints/a/../../x",
    "/otel-telco-blueprints/%2F%2Fevil",
    "/otel-telco-blueprints/\\evil.com",
    "/otel-telco-blueprints/a//evil.com",
    "/otel-telco-blueprints/x:@evil.com",
  ]) {
    assert.equal(visit(p), NEW, p);
  }
  // Query and hash come after the fixed host and path.
  assert.equal(visit("/otel-telco-blueprints/a/", "?u=//evil.com", "#//evil.com"), NEW + "a/?u=//evil.com#//evil.com");
});

test("paths outside the old project do not redirect", () => {
  for (const p of ["//evil.com", "/other-repo/x", "/otel-telco-blueprintsX/y", "/", "/404.html"]) {
    assert.equal(visit(p), undefined, p);
  }
});

test("only the new host appears in 404.html, with a visible link to the new root", () => {
  const hosts = new Set(html.match(/https?:\/\/[^"\/ ]*/g));
  assert.deepEqual([...hosts], ["https://open-experiments.github.io"]);
  assert.ok(html.includes(`<a href="${NEW}">`));
});
