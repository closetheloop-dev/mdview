import { loadFile } from "./pager/files";
import { Pager } from "./pager/pager";
import { renderBlocks } from "./render/render";

// Injected at compile time: bun build --define APP_VERSION='"v1.2.3"'
// (see Dockerfile and scripts/build.ts). Uncompiled runs print "dev".
declare const APP_VERSION: string | undefined;
const VERSION = typeof APP_VERSION !== "undefined" ? APP_VERSION : "dev";

const USAGE = `Usage: mdview <file.md>...

Terminal markdown viewer. Opens an interactive pager on a TTY, one tab
per file; prints plain rendered text when piped (one file only).

Options:
  -w, --wrap-tables  Start with table cells wrapped instead of truncated
  -h, --help         Show this help
  -v, --version      Show version

Keys: j/k or arrows scroll · d/u half page · f/b or PgDn/PgUp page
      g/G top/bottom · / search, ? backward (up/down: history)
      n/N next/prev in search direction · Esc clear
      t toggle table wrapping · m toggle mouse (wheel scrolls; turn it
      off, or hold Shift while dragging, to select text)
Tabs: [ ] previous/next tab · 1-9 go to tab · click a tab to switch
      o open a file by path (Tab completes) · O pick a file from a list
      Tab/Shift-Tab select a link · Enter or click opens a .md link
      q close tab (quits on the last) · x quit (asks) · Ctrl-C quit`;

function main(): void {
  const args = process.argv.slice(2);
  const positional: string[] = [];
  let optionsEnded = false;
  let wrapTables = false;
  for (const arg of args) {
    if (optionsEnded || !arg.startsWith("-") || arg === "-") {
      positional.push(arg);
    } else if (arg === "--") {
      optionsEnded = true; // conventional end-of-options: what follows is a filename
    } else if (arg === "-w" || arg === "--wrap-tables") {
      wrapTables = true;
    } else if (arg === "-h" || arg === "--help") {
      console.log(USAGE);
      process.exit(0);
    } else if (arg === "-v" || arg === "--version") {
      console.log(`mdview ${VERSION}`);
      process.exit(0);
    } else {
      console.error(`mdview: unknown option ${arg}\n`);
      console.error(USAGE);
      process.exit(2);
    }
  }
  if (positional.length === 0) {
    console.error(USAGE);
    process.exit(2);
  }

  if (!process.stdout.isTTY || !process.stdin.isTTY) {
    // Non-interactive: dump plain rendered text and exit.
    if (positional.length > 1) {
      console.error("mdview: multiple files need an interactive terminal");
      process.exit(2);
    }
    const path = positional[0]!;
    const loaded = loadFile(path);
    if ("error" in loaded) {
      console.error(`mdview: cannot open ${path}: ${loaded.error}`);
      process.exit(1);
    }
    const width = Number(process.env.COLUMNS) || 80;
    const lines = renderBlocks(loaded.tokens, width, { wrapTables });
    // Exit only from the callback: a pipe takes what it has room for, the rest
    // is written later, and exiting before that would drop it.
    process.stdout.write(`${lines.map((l) => l.plain).join("\n")}\n`, (err) => {
      // A reader that has gone is not a failure.
      if (!err || (err as NodeJS.ErrnoException).code === "EPIPE") process.exit(0);
      console.error(`mdview: cannot write output: ${err.message}`);
      process.exit(1);
    });
    return;
  }

  const pager = new Pager({ wrapTables });
  const errors = pager.openInitial(positional);
  if (pager.tabCount === 0) {
    for (const err of errors) console.error(`mdview: ${err}`);
    process.exit(1);
  }
  // Files that failed to open are reported in the status bar.
  pager.run(errors.length > 0 ? errors.join("; ") : null);
}

main();
