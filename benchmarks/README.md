# Benchmarks

The two versions of mdview 0.3.0 against each other: the Blood version, and
the TypeScript version built with several versions of Bun. The last column
compares **Blood** with **Bun 1.5.0 AOT**, the best that Bun can do in most
cases. What we ship is Blood for Linux and Bun 1.5.0 for macOS.

- **Blood** is the static release binary, built with Blood 0.0.23.
  Built with 0.0.22 it's equally fast and needs the same memory.
- **Bun 1.5.0** is built as for the macOS releases, but for Linux. Nothing
  was measured on a Mac.
- **Bun 1.5.0 AOT** is compiled ahead of time. We don't ship it, because Bun
  can't do that for other platforms.
- **Bun 1.3.14** is the version mdview 0.2.0 was released with. The published
  0.2.0 binary was measured too, in the cases that have a value for Bun
  1.3.14. Measured side by side, 0.3.0 built with Bun 1.3.14 was within 9% of
  it: the code hardly matters here, the version of Bun does.

Measured on 2026-12-26 on an idle virtual machine with 6 vCPUs (Intel
i7-11700B) and 8 GB RAM, Debian 13. The values are medians. All programs
produced exactly the same output in every rendering case.

| Time | Bun 1.3.14 | Bun 1.4.5 | Bun 1.5.0 | Bun 1.5.0 AOT | Blood | Blood vs. Bun 1.5.0 AOT |
|---|---:|---:|---:|---:|---:|---:|
| Start, `--version` | 27.3 ms | 11.7 ms | 9.22 ms | 4.42 ms | 0.35 ms | **12.5× faster** |
| Render a small file (1.2 kB) | 35.1 ms | 23.2 ms | 20.0 ms | 6.09 ms | 0.64 ms | **9.6× faster** |
| Render mixed text, 1 MB | 68 s | 323 ms | 276 ms | 212 ms | 57.6 ms | **3.7× faster** |
| Render mixed text, 10 MB | — | 2539 ms | 2146 ms | 1864 ms | 556 ms | **3.4× faster** |
| Render tables, 1 MB | 11 s | 333 ms | 314 ms | 248 ms | 58.6 ms | **4.2× faster** |
| Render CJK and emoji, 1 MB | 21 s | 198 ms | 156 ms | 113 ms | 38.6 ms | **2.9× faster** |
| First screen, small file | 35.2 ms | 24.6 ms | 21.2 ms | 6.25 ms | 0.97 ms | **6.4× faster** |
| First screen, 1 MB file | — | 318 ms | 273 ms | 204 ms | 51.1 ms | **4.0× faster** |
| Key press to repaint, 1 MB file | — | 0.61 ms | 0.56 ms | 0.57 ms | 0.53 ms | about the same |
| Search in a 1 MB file | — | 85.2 ms | 77.7 ms | 71.8 ms | 16.7 ms | **4.3× faster** |

| Peak memory | Bun 1.3.14 | Bun 1.4.5 | Bun 1.5.0 | Bun 1.5.0 AOT | Blood | Blood vs. Bun 1.5.0 AOT |
|---|---:|---:|---:|---:|---:|---:|
| Start, `--version` | 38.2 MiB | 28.9 MiB | 19.2 MiB | 21.0 MiB | 0.8 MiB | **26.5× less** |
| Render a small file (1.2 kB) | 47.2 MiB | 39.0 MiB | 28.7 MiB | 25.9 MiB | 1.1 MiB | **23.6× less** |
| Render mixed text, 1 MB | 156.7 MiB | 127.9 MiB | 116.3 MiB | 99.2 MiB | 21.2 MiB | **4.7× less** |
| Render mixed text, 10 MB | — | 700.7 MiB | 688.8 MiB | 712.9 MiB | 201.4 MiB | **3.5× less** |
| Render tables, 1 MB | 168.0 MiB | 135.7 MiB | 125.9 MiB | 110.9 MiB | 24.3 MiB | **4.6× less** |
| Render CJK and emoji, 1 MB | 123.4 MiB | 84.5 MiB | 71.3 MiB | 59.3 MiB | 10.8 MiB | **5.5× less** |
| First screen, small file | 50.2 MiB | 40.9 MiB | 30.6 MiB | 27.2 MiB | 3.2 MiB | **8.6× less** |
| First screen, 1 MB file | — | 118.9 MiB | 109.4 MiB | 93.6 MiB | 23.1 MiB | **4.1× less** |
| Key press to repaint, 1 MB file | — | 120.2 MiB | 109.1 MiB | 94.3 MiB | 23.0 MiB | **4.1× less** |
| Search in a 1 MB file | — | 147.0 MiB | 134.8 MiB | 136.6 MiB | 23.0 MiB | **5.9× less** |

| Size | Bun 1.3.14 | Bun 1.4.5 | Bun 1.5.0 | Bun 1.5.0 AOT | Blood | Blood vs. Bun 1.5.0 AOT |
|---|---:|---:|---:|---:|---:|---:|
| Program file | 93.7 MB | 109.3 MB | 161.2 MB | 75.3 MB | 1.22 MB | **62× smaller** |

- **Precision:** the programs take turns within a run, so the comparisons hold
  even when the machine is slower for a while. The times themselves differed
  by up to a third between several runs on the same day, for Bun and Blood
  alike, probably because of other virtual machines on the same hardware. The
  1 MB files with Bun 1.3.14 come from an earlier run than the rest.
- **Bun 1.3.14 gets very slow on large files:** the time grows roughly with
  the square of the size. So its 1 MB files were measured with three rounds
  instead of ten, and are rounded. "—" means not measured, because it would
  have taken too long. Newer Bun versions don't have this problem.

## What is compared

These are two programs, not two languages. Word wrapping, table layout and
the search rules are the same, but some parts work differently:

| Part | TypeScript version | Blood version |
|---|---|---|
| Parsing and rendering | `marked` builds a tree, which is rendered recursively | Blood's `md` package delivers events, which are rendered as they come |
| New width, or `t` | renders the kept tree again | parses the text again, then renders |
| Painting search matches | goes through all matches for every row on the screen | finds the matches of a row with a binary search |
| Ignoring case in search | `toLowerCase` and a table of exceptions | a complete table, with a shortcut for ASCII |

Starting is mostly the runtime: every TypeScript binary contains Bun and has
to start it.

## Run it

Needs Python 3, a C compiler (for a small launcher that measures memory) and
an otherwise idle machine; the script waits for the load to drop. Docker
builds the programs. From the repository root:

```sh
mkdir -p /tmp/bench

# Blood: the release binary
docker buildx build --target export -o type=local,dest=./out .
cp out/linux-x64/mdview /tmp/bench/Blood

# TypeScript, with any version of Bun
v=1.5.0
docker run --rm -v "$PWD":/in:ro -v /tmp/bench:/out docker.io/oven/bun:$v sh -c "
  mkdir /w && cd /in && cp -r package.json bun.lock src /w && cd /w &&
  bun install --frozen-lockfile &&
  bun build src/index.ts --compile --minify --target=bun-linux-x64 \
    --define 'APP_VERSION=\"v0.3.0\"' --outfile '/out/Bun $v'"
# For AOT (Bun 1.5.0), the last command is instead:
#   bun compile src/index.ts --minify --define ... --outfile '/out/Bun 1.5.0 AOT'

# The first program is the reference, and the last one is compared with it.
# Any in between are listed too. Names come from the files.
cd benchmarks
python3 make_corpus.py
python3 bench.py --label mine "/tmp/bench/Bun 1.5.0" /tmp/bench/Blood
```

With Bun 1.3.14, limit the script to the small files with
`--cases startup-version,startup-kitchen-sink,first-screen-kitchen-sink`, or
use few rounds and a long timeout for the 1 MB files:
`--cases render-tables-1mb --min-rounds 3 --max-rounds 3 --timeout 300`.

The results are written to `results/<date>-mine/`: `results.md` starts with
tables like the ones above and continues with the spread and confidence
interval of every case, `results.json` has every single measurement.

- `make_corpus.py` creates the test files. They are the same every time.
- `launch.c` starts each program, so that Python's own memory isn't counted.
- `bench.py --self-test` checks the measuring itself.
