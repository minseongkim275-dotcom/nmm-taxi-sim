import { createReadStream } from 'node:fs';
import { readFile, writeFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { parseArgs } from 'node:util';
import { once } from 'node:events';
import { auditArchive } from '../traffic/replay.mjs';
import { createMonitor } from '../traffic/monitor.mjs';

const { values } = parseArgs({ options: {
  check: { type: 'boolean' }, observations: { type: 'string' }, 'max-teleport-rate': { type: 'string' },
} });
const threshold = values['max-teleport-rate'];

async function emit(record) {
  if (!process.stdout.write(JSON.stringify(record) + '\n')) await once(process.stdout, 'drain');
}

if (values.observations !== undefined) {
  if (values.check || threshold?.trim() === '') throw new Error('관측 모드 옵션 오류');
  const monitor = createMonitor({ maxTeleportRate: threshold == null ? null : Number(threshold) });
  const input = values.observations === '-' ? process.stdin : createReadStream(values.observations);
  const lines = createInterface({ input, crlfDelay: Infinity });
  for await (const line of lines) {
    if (!line.trim()) continue;
    const sample = monitor.tick(JSON.parse(line));
    if (sample) await emit({ type: 'sample', ...sample });
  }
  const report = monitor.summary();
  await emit({ type: 'summary', ...report });
  if (report.status === 'invalid') process.exitCode = 2;
} else {
  if (threshold !== undefined) throw new Error('--max-teleport-rate는 --observations와 함께 사용하세요.');
  const output = new URL('../traffic/summary.json', import.meta.url);
  const archive = await auditArchive();
  const text = JSON.stringify(archive, null, 2) + '\n';
  if (values.check) {
    if (await readFile(output, 'utf8') !== text) throw new Error('node scripts/check-traffic.mjs 실행 필요');
  } else {
    await writeFile(output, text);
  }
  for (const run of archive.runs) {
    console.log(`${run.key} [${run.status}] ${run.reason}`);
    if (run.source === 'replay' && run.status === 'invalid') process.exitCode = 2;
  }
}
