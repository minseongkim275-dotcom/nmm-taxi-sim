// JSON is a subset of YAML 1.2. Keep both the CLI and the static viewer dependency-free.
import { readFile, writeFile } from "node:fs/promises";
import assert from "node:assert/strict";

const input = new URL("../params/registry.yaml", import.meta.url);
const output = new URL("../params/registry.js", import.meta.url);
const entries = JSON.parse(await readFile(input, "utf8"));
const keys = new Set();
for (const e of entries) {
  assert(/^[a-z][a-z0-9_]*$/.test(e.key) && !keys.has(e.key), `Invalid or duplicate key: ${e.key}`);
  keys.add(e.key);
  for (const field of ["label", "unit", "source", "owner", "updated"]) {
    assert(typeof e[field] === "string" && e[field].trim(), `${e.key} needs ${field}`);
  }
  assert(["assumed", "measured", "calibrated"].includes(e.status), e.key);
  assert(["low", "medium", "high"].includes(e.confidence), e.key);
  assert(Number.isFinite(e.min) && Number.isFinite(e.max) && e.min <= e.max, e.key);
  assert(typeof e.integer === "boolean", e.key);
  const values = Array.isArray(e.value) ? e.value : [e.value];
  assert(values.length && values.every(v => Number.isFinite(v) && v >= e.min && v <= e.max &&
    (!e.integer || Number.isInteger(v))), `Invalid default: ${e.key}`);
}

const source = `// Generated from params/registry.yaml by node scripts/build-registry.mjs
(function (root) {
  const entries = [
${entries.map(e => "    " + JSON.stringify(e)).join(",\n")}
  ];
  for (const entry of entries) {
    if (Array.isArray(entry.value)) Object.freeze(entry.value);
    Object.freeze(entry);
  }
  const defaults = Object.fromEntries(entries.map(e => [e.key, e.value]));
  root.NmmParams = Object.freeze({
    entries: Object.freeze(entries), defaults: Object.freeze(defaults)
  });
})(globalThis);
`;
if (process.argv.includes("--check")) {
  if (source !== await readFile(output, "utf8")) throw new Error("Run node scripts/build-registry.mjs");
} else {
  await writeFile(output, source);
}
