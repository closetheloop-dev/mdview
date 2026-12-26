import { writeSync } from "node:fs";

const ENTER_ALT = "\x1b[?1049h\x1b[?25l"; // alternate screen + hide cursor
// SGR-encoded (1006) button tracking (1000): wheel events arrive as
// "\x1b[<64;x;yM". Passed through by ssh, and by tmux whether or not its own
// `mouse` option is on. Legacy X10 encoding is avoided: its raw coordinate
// bytes are indistinguishable from typed input.
const MOUSE_ON = "\x1b[?1000h\x1b[?1006h";
const MOUSE_OFF = "\x1b[?1006l\x1b[?1000l";
// mouse off, reset styles, show cursor, main screen. Mouse reporting is
// disabled unconditionally: left on, every mouse move would type garbage
// into the shell.
const LEAVE_ALT = `${MOUSE_OFF}\x1b[0m\x1b[?25h\x1b[?1049l`;

let active = false;

/** Enter the TUI: raw mode + alternate screen. Installs exit-safety hooks. */
export function enterScreen(): void {
  if (active) return;
  active = true;
  process.stdin.setRawMode(true);
  process.stdin.resume();
  process.stdout.write(ENTER_ALT);

  process.on("exit", leaveScreen);
  for (const signal of ["SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"]) {
    process.on(signal, onFatalSignal);
  }
  process.on("uncaughtException", onCrash);
}

/** Restore the terminal. Safe to call multiple times. */
export function leaveScreen(): void {
  if (!active) return;
  active = false;
  // Synchronous write: an async stdout write queued from a signal handler
  // is discarded by the immediate process.exit, leaving the terminal stuck
  // in the alternate screen.
  try {
    writeSync(1, LEAVE_ALT);
  } catch {
    process.stdout.write(LEAVE_ALT);
  }
  if (process.stdin.isTTY) process.stdin.setRawMode(false);
  process.stdin.pause();
}

/** Turn terminal mouse reporting on or off (no-op outside the TUI). */
export function setMouse(on: boolean): void {
  if (!active) return;
  process.stdout.write(on ? MOUSE_ON : MOUSE_OFF);
}

function onFatalSignal(): void {
  try {
    leaveScreen(); // may fail after SIGHUP: the terminal can be gone already
  } finally {
    process.exit(130);
  }
}

function onCrash(err: unknown): void {
  leaveScreen();
  console.error(err);
  process.exit(1);
}

/**
 * Paint a full frame: `rows` strings, one per terminal row, top to bottom.
 * Each row is written with clear-to-end-of-line; the whole frame goes out in
 * a single write to avoid flicker.
 */
export function paintFrame(rows: string[]): void {
  const frame = `\x1b[H${rows.map((r) => `${r}\x1b[K`).join("\r\n")}`;
  process.stdout.write(frame);
}
