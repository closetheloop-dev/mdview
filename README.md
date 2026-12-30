# mdview

[![BloodPkg](https://bloodpkg.org/badge/closetheloop-dev/mdview.svg)](https://bloodpkg.org/pkg/closetheloop-dev/mdview/)

A terminal markdown viewer that ships as a single binary. There are two
implementations of the same program:

| Platform | Written in | Source |
|---|---|---|
| `linux-x64`, `linux-arm64` | [Blood](https://github.com/anomalyco/blood) 0.0.23 | `app/`, `cmd/`, `term/` |
| `darwin-x64`, `darwin-arm64` | TypeScript, built with [Bun](https://bun.sh) 1.5.0 | `src/`, `tests/` |

They look and behave the same, apart from
[small differences](#differences-between-the-two-versions).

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
grep linux-x64 SHA256SUMS.txt | sha256sum -c          # Linux
grep darwin-arm64 SHA256SUMS.txt | shasum -a 256 -c   # macOS (no sha256sum by default)
tar -xzf mdview-<version>-linux-x64.tar.gz
./mdview --version
```

The binary needs no Bun, Node, or other runtime on the target machine. The
Linux ones are about 1 MB and run on any distribution, including Alpine;
`linux-x64` needs a CPU with AVX2 (most since 2013). The macOS ones are about
150 MB, because they contain the Bun runtime.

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
| `Esc` | clear search highlights and the link selection |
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

A change in behavior has to be made in both versions. Both carry the same
version number, in `package.json` and in `app/cli.blood`.

Build everything as in a release, with all checks and tests of both
versions. This needs Docker on Linux x64 and nothing else:

```sh
docker buildx build --target export -o type=local,dest=./out .
bash scripts/package-binaries.sh v0.3.0   # tar.gz per platform + SHA256SUMS.txt
```

### Blood version

Install the Blood 0.0.23 toolchain on `PATH` (pinned in `workspace.blood`)
and Clang, on a Linux x86_64 host with AVX2. The only packages are Blood's
`md` and its dependencies `ansi` and `html`, locked in `package.lock`.

```sh
blood pkg fetch      # once: gets the locked packages
blood check          # typecheck and ownership checks
blood lint           # soundness, style and dead-code lints
blood test           # Blood unit and behavior tests
blood build mdview.main --release -o target/mdview

# Verify app/case_tables.blood matches the pinned Unicode data:
blood run scripts/generate_case_tables.blood -- --check

# Regenerate app/case_tables.blood from data/CaseFolding.txt and
# data/SmartcaseRanges.txt:
blood run scripts/generate_case_tables.blood
```

Or run them in Docker, without installing Blood or Clang:

```sh
docker build --target blood-tools -t mdview-blood - < Dockerfile   # once
docker run --rm -v "$PWD":/src -w /src mdview-blood sh -c 'blood pkg fetch && blood check'
```

The shipped program's capability surface (read markdown files, list
folders for the picker and completion, watch open files' folders, read
stdin, write stdout/stderr — no network, subprocesses, filesystem writes,
or dynamic code) is enforced by the Blood compiler's package capability
and FFI checks, and by `app/capabilities_tests.blood`, which scans the
shipped non-test sources under `app/`, `term/`, and `cmd/` on every test
run.

This build uses the system's C library, so the program needs a glibc about as
new as the build machine's (2.34 or newer when built on Debian 13). The
release is static: install `musl-dev` and `lld`, and add
`--target x86_64-unknown-linux-musl`, or `aarch64-unknown-linux-musl` with
`musl-dev:arm64` for ARM.

### TypeScript version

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

It uses the installed Bun if that is the pinned version, and otherwise runs
the pinned one in Docker.

`bun run build` cross-compiles the two macOS targets into `dist/`. The
binaries are large because each one contains the Bun runtime.

### Differences between the two versions

The Blood version differs from the TypeScript version in these points:

- **Markdown parsing** uses Blood's `md` package (GFM) instead of
  `marked`. Rendering follows its events; the renderer removes the single
  trailing line break that `md` includes at the end of a fenced code block.
- **HTML entities** such as `&amp;` or `&copy;` are shown as the character
  (`&`, `©`) by the Blood version, and as written by the TypeScript version.
- **Terminal width and grapheme measurement** uses Blood's
  `std.text.str_width`/`grapheme_width`.
- **File-picker order** differs for accented and other non-ASCII letters and
  some punctuation. The TypeScript version sorts by Unicode collation (`é`
  next to `e`). The Blood version ignores case, puts `space < _ < - < .`
  before everything else and compares the rest by code point (`é` after `z`),
  with lowercase before uppercase for names that are otherwise equal.
- **Very deep nesting** (100,000 quotes or list levels) renders in the Blood
  version; the TypeScript version reports an error or doesn't finish.
- **Stopping and continuing** the program from outside (`kill -TSTP`, then
  `fg`) restores the screen, keyboard and mouse in the Blood version, not in
  the TypeScript version.
- **A closed stdout** (`mdview file.md >&-`) is an error in the Blood version
  (exit 1); the TypeScript version says nothing and exits 0. In both, a full
  disk is an error, and a reader that ends early, as in
  `mdview file.md | head -1`, is a quiet success.

### Benchmarks

[benchmarks/](benchmarks/README.md) compares the Blood version with the
TypeScript version, built as for macOS: over 20 times faster to start and to
show a small file, about 4 to 5 times faster with large files, and less than
a third of the memory.

## Architecture

### Blood version

```
file → md.parse_events → render/inline/table/wrap → Line[] → pager or plain output
```

- `cmd/` (`mdview`): entry point that supplies the `term.Live`,
  `SystemFs`, `SystemEnv`, and `SystemStdio` providers and calls
  `mdview.app.run()`.
- `app/` (`mdview.app`): CLI parsing and file loading, Markdown renderer
  and styles, smartcase search and generated Unicode case-fold tables
  (`app/case_tables.blood`), and the interactive pager (`app/pager/`:
  tabs, picker, links, session loop). It requests only `.Env`, `.Fs`, and
  `.Stdio` capabilities.
- `term/` (`mdview.term`): terminal host service — raw mode and alternate
  screen, mouse reporting, resize handling, output, and inotify-based
  live reload. Its native FFI surface is limited to the symbols listed in
  `term/package.blood`.
- Rendered lines keep styled spans plus a plain-text copy. ANSI is
  serialized only at paint time; search runs over plain text and
  highlights split spans, so escapes are never parsed back. The renderer
  is pure and unit tested; the terminal layer stays thin.
- `app/case_tables.blood` is generated from pinned Unicode 17.0.0 data
  (`data/CaseFolding.txt` and `data/SmartcaseRanges.txt`, the latter from
  `DerivedGeneralCategory.txt` Lu and Lt) by
  `scripts/generate_case_tables.blood`.

### TypeScript version

```
file → marked.lexer() → tokens → renderBlocks(tokens, width) → Line[] → pager
```

Rendered lines are arrays of styled spans (`{text, style}`), serialized to
ANSI only at paint time; each line also keeps its plain text. Search runs
over the plain text and highlights by splitting spans at match boundaries,
so escape codes never need to be parsed back. The renderer is pure and unit
tested; the TUI layer (raw mode, alternate screen, key decoding) is kept
thin.

## Releases

The GitHub workflows build all platforms with the `Dockerfile`, which pins
the Blood and Bun versions. To release, change the version in `package.json`
and `app/cli.blood` (and its test), run the `release-dryrun` workflow, then
push a matching tag; details are in `.github/workflows/release.yml`.

## License

[MIT](LICENSE). Licenses of the parts linked into the binaries:
[release/blood/THIRD_PARTY_NOTICES](release/blood/THIRD_PARTY_NOTICES) for
Linux, [release/THIRD_PARTY_NOTICES](release/THIRD_PARTY_NOTICES) for macOS.
