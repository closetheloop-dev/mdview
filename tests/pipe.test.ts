/**
 * Piped output, checked through real OS pipes (`sh -c 'mdview | reader'`):
 * Bun.spawn's own "pipe" is drained by the parent and would never fill up.
 * Both the program run from source and the compiled one are checked, because
 * releases ship the compiled one.
 */
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const entrypoint = new URL("../src/index.ts", import.meta.url).pathname;
const reader = new URL("./fixtures/pipe-reader.ts", import.meta.url).pathname;
const TIMEOUT = 60_000;

let dir = "";
const programs: Record<string, string[]> = {
  "run from source": [process.execPath, "run", entrypoint],
};
const sizes = { "1 MB": 1_000_000, "10 MB": 10_000_000 };

beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), "mdview-pipe-"));
  const compiled = join(dir, "mdview");
  const build = Bun.spawnSync({
    cmd: [process.execPath, "build", entrypoint, "--compile", "--outfile", compiled],
  });
  expect(build.exitCode).toBe(0);
  programs.compiled = [compiled];
  for (const [name, bytes] of Object.entries(sizes)) {
    const paragraphs: string[] = [];
    for (let i = 0, length = 0; length < bytes; i++) {
      const paragraph = `paragraph ${i} ${"word ".repeat(12)}end`;
      paragraphs.push(paragraph);
      length += paragraph.length + 2;
    }
    await Bun.write(join(dir, `${name}.md`), `${paragraphs.join("\n\n")}\n`);
  }
}, TIMEOUT);

afterAll(async () => {
  await rm(dir, { recursive: true, force: true });
});

/**
 * Runs `script` with the program as "$@"; `$STATUS`, `$ERR` and `$PID` name
 * files for the program's exit status, stderr and process ID.
 */
function shell(program: string, size: string, script: string) {
  const env = {
    ...process.env,
    BUN: process.execPath,
    READER: reader,
    STATUS: join(dir, "status"),
    ERR: join(dir, "stderr"),
    PID: join(dir, "pid"),
    OUT: join(dir, "received"),
  };
  const cmd = ["sh", "-c", script, "sh", ...programs[program]!, join(dir, `${size}.md`)];
  return { env, cmd };
}

const RUN = `{ "$@" 2>"$ERR"; echo $? >"$STATUS"; }`;

async function result() {
  return {
    status: (await Bun.file(join(dir, "status")).text()).trim(),
    stderr: await Bun.file(join(dir, "stderr")).text(),
  };
}

/** The reader's arguments: first pause (ms), pause per read (ms), read size. */
const readers = {
  "starts late": [1000, 0, 65536],
  "reads slowly": [0, 2, 65536],
  "reads in small pieces": [0, 0, 509],
};

for (const program of ["run from source", "compiled"]) {
  describe(`piped output, ${program}`, () => {
    for (const size of Object.keys(sizes)) {
      for (const [how, args] of Object.entries(readers)) {
        test(
          `${size} arrives completely when the reader ${how}`,
          async () => {
            const direct = shell(program, size, `"$@" >"$OUT"`);
            expect(Bun.spawnSync(direct).exitCode).toBe(0);
            const expected = await Bun.file(direct.env.OUT).bytes();
            expect(expected.length).toBeGreaterThan(sizes[size as keyof typeof sizes] * 0.9);

            const piped = shell(
              program,
              size,
              `${RUN} | "$BUN" "$READER" ${args.join(" ")} >"$OUT"`,
            );
            expect(Bun.spawnSync(piped).exitCode).toBe(0);
            const received = await Bun.file(piped.env.OUT).bytes();
            expect(received.length).toBe(expected.length);
            expect(Buffer.from(received).equals(expected)).toBe(true);
            expect(await result()).toEqual({ status: "0", stderr: "" });
          },
          TIMEOUT,
        );
      }
    }

    test(
      "a reader that ends early ends the program quietly",
      async () => {
        for (const early of ["head -n 1", "head -c 1", "true"]) {
          const run = shell(program, "1 MB", `${RUN} | ${early} >/dev/null`);
          expect(Bun.spawnSync(run).exitCode).toBe(0);
          expect(await result()).toEqual({ status: "0", stderr: "" });
        }
      },
      TIMEOUT,
    );

    // /dev/full exists on Linux only
    test.skipIf(!existsSync("/dev/full"))(
      "a full disk is an error",
      async () => {
        const run = shell(program, "1 MB", `${RUN} >/dev/full`);
        expect(Bun.spawnSync(run).exitCode).toBe(0);
        const { status, stderr } = await result();
        expect(status).toBe("1");
        expect(stderr).toStartWith("mdview: cannot write output: ENOSPC");
      },
      TIMEOUT,
    );

    test(
      "Ctrl-C ends the program while the pipe is full",
      async () => {
        const run = shell(
          program,
          "1 MB",
          `{ sh -c 'echo $$ >"$PID"; exec "$@"' sh "$@" 2>"$ERR"; echo $? >"$STATUS"; } |
            { sleep 5; cat >/dev/null; }`,
        );
        await rm(run.env.PID, { force: true });
        const child = Bun.spawn(run);
        await Bun.sleep(2000);
        process.kill(Number(await Bun.file(run.env.PID).text()), "SIGINT");
        await child.exited;
        // 130: ended by SIGINT, not by writing everything and leaving.
        expect(await result()).toEqual({ status: "130", stderr: "" });
      },
      TIMEOUT,
    );
  });
}
