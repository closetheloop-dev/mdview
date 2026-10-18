# mdview

A terminal markdown viewer that ships as a single self-contained binary.
Written in TypeScript, built with [Bun](https://bun.sh).

![mdview rendering its own README.md in a terminal](docs/demo.png)

## Install

On Linux or macOS (x64 or arm64), install the latest release into
`~/.local/bin` with:

```sh
curl -fsSL https://raw.githubusercontent.com/closetheloop-dev/mdview/main/scripts/install.sh | bash
```

The script detects your platform, verifies the checksum, and installs a
self-contained `mdview` binary. Set `MDVIEW_VERSION` to pin a tag (e.g.
`v0.1.2`) or `MDVIEW_INSTALL_DIR` to install elsewhere. On Windows, run it
inside [WSL](https://learn.microsoft.com/windows/wsl/install) — it installs
the appropriate Linux build (see [Windows (WSL)](#windows-wsl) below for the
filesystem caveat).

### Manual

Or download the archive for your platform (`linux-x64`, `linux-arm64`,
`darwin-x64`, `darwin-arm64`) from the
[releases page](https://github.com/closetheloop-dev/mdview/releases), verify,
and extract:

```sh
sha256sum -c SHA256SUMS.txt --ignore-missing    # Linux
shasum -a 256 -c SHA256SUMS.txt --ignore-missing  # macOS (no sha256sum by default)
tar -xzf mdview-<version>-linux-x64.tar.gz
./mdview --version
```

The binary is fully self-contained — no Bun, Node, or libraries needed on
the target machine.

### Windows (WSL)

There is no native Windows build, but the `linux-x64` binary runs under
[WSL](https://learn.microsoft.com/windows/wsl/install) (Windows Subsystem
for Linux) with no extra setup. Keep the markdown files you view inside the
WSL filesystem (e.g. under `~`) rather than on a Windows drive (`/mnt/c/…`):
live reload relies on Linux filesystem change events, which are not
delivered for files edited by Windows programs on `/mnt`.

## Usage

```sh
mdview README.md          # interactive pager
mdview *.md               # several files, one tab each
mdview README.md | less   # piped: plain rendered text, no ANSI (one file only)
mdview -w README.md       # --wrap-tables: wrap wide table cells instead of truncating
```

The pager reloads automatically when a file changes on disk (scroll
position is kept), so you can leave it open while editing.

### Keys

| Key | Action |
|---|---|
| `j`/`↓`, `k`/`↑` | scroll one line |
| `d` / `u` | half page down / up |
| `f`/`Space`/`PgDn`, `b`/`PgUp` | full page |
| `g` / `G`, Home / End | top / bottom |
| `/`, `?` | search forward / backward (Enter commits, Esc cancels; smartcase) |
| `↑` / `↓` in prompt | browse search history (this session, shared by `/` and `?`) |
| `n` / `N` | next / previous match, relative to the search direction |
| `Esc` | clear search highlights |
| `t` | toggle tables between one line per row (cells truncated with `…`) and wrapped cells |
| mouse wheel | scroll three lines (works over ssh and inside tmux) |
| `m` | toggle mouse capture off/on, e.g. to select text with the mouse |
| `q` | close the current tab (quits on the last one) |
| `x` | quit, closing all tabs (asks y/n first) |
| Ctrl-C | quit immediately |

While the mouse is captured, most terminals still let you select text by
holding Shift while dragging.

### Wide tables and multiple files

![Toggling table wrapping with t, then opening files as tabs and switching between them](docs/tables-and-tabs.gif)

**Wide tables.** A table wider than the terminal is shrunk to fit, one
line per row, with cells that don't fit cut off with `…`. Press `t` to
wrap the cells onto as many lines as they need instead (rows are then
separated by a rule); press `t` again to go back. The setting applies to
every table and tab. Start in wrapped mode with `-w` / `--wrap-tables`,
which also applies to piped output.

**Multiple files.** With two or more files open, a tab bar appears on the
top row. Click a tab to switch to it, or use the keyboard:

| Key | Action |
|---|---|
| `[` / `]` | previous / next tab |
| `1`–`9` | go to tab 1–9 |
| `o` | open a file by path, relative to the current file's folder (Tab completes; a folder opens the picker) |
| `O` | pick a file from a list of the current file's folder (`j`/`k` move, Enter opens or enters a folder, `h` parent, `/` filter, Esc cancels; click works too) |
| `Tab` / `Shift-Tab` | select the next / previous link |
| `Enter` | open the selected link |

Clicking a link (or selecting it and pressing Enter) to another local
markdown file opens it in a new tab; a file that is already open just
switches to its tab. Web links can't be opened from mdview.

Renders headings, emphasis, lists (nested, ordered, task), blockquotes,
code blocks, GitHub-style tables with alignment, links, and horizontal
rules. CJK and emoji widths are handled correctly.

## Development

Requires Bun (no Node/npm needed; version pinned in `.bun-version`).
Dependency versions are exact-pinned; install with `bun install
--frozen-lockfile` to reproduce the locked tree. The program's capability
surface (read the markdown files you open, list folders for the picker
and path completion, watch open files' folders for changes, read stdin,
write stdout — no network, no subprocesses, no fs writes, no eval) is
enforced by
`tests/capabilities.test.ts`, which scans the shipped bundle on every test
run.

```sh
bun install
bun run dev tests/fixtures/kitchen-sink.md   # run from source
bun test                                     # unit tests
bun run typecheck                            # tsc --noEmit
bun run lint                                 # biome: lint + format check
bun run lint:fix                             # biome: apply fixes/formatting
bun run generate:folds                       # regen src/pager/case-folds.ts
                                             #   from data/CaseFolding.txt
bun run build                                # compile binaries into dist/
```

After cloning, enable the pre-commit gate (lint + tests) with:

```sh
ln -sf ../../scripts/pre-commit .git/hooks/pre-commit
```

`bun run build` cross-compiles all four release targets into `dist/`
(~90 MB each — the binary embeds the Bun runtime). CI builds use the
`Dockerfile` instead (same targets, pinned toolchain, lint + tests as
build gates); run it locally with:

```sh
docker buildx build --build-arg VERSION=v0.0.0-local \
  --target export -o type=local,dest=./out .
bash scripts/package-binaries.sh v0.0.0-local   # tar.gz per platform + SHA256SUMS.txt
```

## Architecture

```
file → marked.lexer() → tokens → renderBlocks(tokens, width) → Line[] → pager
```

Rendered lines are arrays of styled spans (`{text, style}`), serialized to
ANSI only at paint time; each line also keeps its plain text. Search runs
over the plain text and highlights by splitting spans at match boundaries,
so escape codes never need to be parsed back. The renderer is pure and unit
tested; the TUI layer (raw mode, alternate screen, key decoding) is kept
thin.

## License

[MIT](LICENSE)
