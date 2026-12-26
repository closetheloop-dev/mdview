/**
 * A deliberately awkward end of a pipe, for tests/pipe.test.ts: copies stdin to
 * stdout after `delay` ms, at most `size` bytes per read, `pause` ms apart.
 */
import { readSync, writeSync } from "node:fs";

const [delay, pause, size] = process.argv.slice(2).map(Number) as [number, number, number];
const buffer = Buffer.alloc(size);
const chunks: Buffer[] = [];

Bun.sleepSync(delay);
for (let n = readSync(0, buffer); n > 0; n = readSync(0, buffer)) {
  chunks.push(Buffer.from(buffer.subarray(0, n)));
  if (pause > 0) Bun.sleepSync(pause);
}
// stdout is a file here, so one call writes everything.
writeSync(1, Buffer.concat(chunks));
