import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readReplay } from "../traffic/replay.mjs";
import { encodeRecording, openRecording, readRecording } from "../recording/codec.mjs";
import fingerprints from "../recording/fingerprints.mjs";

const fixture = name => readReplay(new URL("../sumo/", import.meta.url), name);
const hash = value => createHash("sha256").update(JSON.stringify(value)).digest("hex");
const meta = await fixture("meta");

for (const key of meta.keys) {
  test(`NMMREC restores every archived field for ${key}, including sparse minute boundaries`, async () => {
    const source = await fixture(key);
    const expected = hash(source);
    // The browser adds its own derived fields while drawing. Never put them into the recording.
    Object.assign(source.taxis[0], { full: { ts: [1] }, pooled: true, names: "test" });
    const { file, digest } = await encodeRecording(meta, key, source);
    assert.equal(digest, fingerprints[key]);
    const reader = await openRecording(file);
    assert.equal(reader.header.roadSHA256, hash(meta.edges));
    const minute = await reader.minute(5);
    assert.equal(minute.start, 300);
    const active = source.taxis.find(tx => tx.kf[0][0] < 300 && tx.kf.at(-1)[0] > 360);
    const row = minute.rows.find(r => r[0] === active.id);
    const prior = active.kf.findLast(([t]) => t < 300);
    assert.deepEqual(row.slice(1, 4), [prior[0], prior[1], Math.round(prior[2] * 10)]);
    assert.throws(() => reader.minute(-1), /재생 범위/);
    const { header, events, run } = await readRecording(file, meta);
    assert.equal(header.seed, meta.seed);
    assert.equal(header.scenario, key);
    assert.equal(hash(run), expected);
    assert.equal(events.length, 4 * source.parties.length);
    assert.ok(events.every(([t], i) => !i || t >= events[i - 1][0]));
    const board = events.find(e => e[1] === "board");
    assert.equal(board[0], source.parties[board[2]][4]);
    assert.equal(board[0], source.taxis[board[3]].t[2]);
    assert.equal(board[4], source.taxis[board[3]].z);
  });
}

test("invalid or incompatible files never replace the viewer's active scenario", async () => {
  await assert.rejects(encodeRecording(meta, "C_60", null), /시나리오/);
  await assert.rejects(openRecording(new Blob(["not a recording"])), /버전 1/);
  const { file } = await encodeRecording(meta, "C_nyc", await fixture("C_nyc"));
  await assert.rejects(openRecording(file.slice(0, -1)), /길이/);
  await assert.rejects(readRecording(file, { ...meta, seed: 8 }), /맞지 않습니다/);
  const bytes = new Uint8Array(await file.arrayBuffer());
  const offset = new TextDecoder().decode(bytes.subarray(0, 100)).indexOf("C_nyc");
  assert.ok(offset > 0);
  bytes[offset] = 66; // B_nyc is a known name, but the rest of the header doesn't match it.
  await assert.rejects(openRecording(new Blob([bytes])), /등록/);
  bytes[offset] = 67;
  bytes[bytes.length - 8] ^= 0xff;
  const damaged = await openRecording(new Blob([bytes]));
  await assert.rejects(damaged.minute(damaged.header.hashes.length - 2));
});
