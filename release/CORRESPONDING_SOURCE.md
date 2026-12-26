# Corresponding source for LGPL components

The `mdview` binary embeds the Bun runtime (`bun build --compile`), which
statically links LGPL-licensed components: JavaScriptCore/WebKit (LGPL-2) and
TinyCC (LGPL-2.1). The full LGPL texts accompany the binary as `LGPL-2.0.txt`
and `LGPL-2.1.txt`. This file provides the corresponding source and the
instructions to rebuild the runtime with a modified LGPL library and relink
`mdview` against it, as LGPL requires.

The application side of the combined work is `mdview` itself, whose complete
source is the Git tag this binary was built from (see the release page).

## Exact sources (immutable commits)

| Component  | Source |
| ---        | --- |
| Bun 1.5.0  | https://github.com/oven-sh/bun/tree/9749a871ac9f4fec0bc51eea60116890314e5e37 |
| Bun WebKit | https://github.com/oven-sh/WebKit/tree/98ba5155977261a0fdb17431816ab17b7fff031b |
| Bun TinyCC | https://github.com/oven-sh/tinycc/tree/05f0fafaa3be31e31d7b4b5c17dc60f62c991171 |

The Bun source contains the build scripts and the TinyCC patch Bun applies. The
WebKit commit is Bun's exact patched JavaScriptCore/WebKit source.

## Rebuilding Bun with a modified WebKit

```sh
git clone https://github.com/oven-sh/bun.git bun
git -C bun checkout 9749a871ac9f4fec0bc51eea60116890314e5e37

git clone https://github.com/oven-sh/WebKit.git bun/vendor/WebKit
git -C bun/vendor/WebKit checkout \
  98ba5155977261a0fdb17431816ab17b7fff031b

cd bun
bun install --frozen-lockfile
bun run build:release:local
```

## Relinking mdview against the rebuilt runtime

After modifying WebKit and rebuilding Bun, check out the exact `mdview` release
tag and compile it natively with the rebuilt runtime:

```sh
/path/to/bun/build/release-local/bun build src/index.ts \
  --compile --minify \
  --define 'APP_VERSION="vX.Y.Z"' \
  --outfile mdview
```

Build natively on each desired platform. Do **not** pass a `--target=bun-*`
cross-compilation target during this relinking check, because that may select a
prebuilt runtime instead of the locally modified Bun. Bun's exact source also
documents its host toolchain and local-WebKit build requirements.

If the Bun version or any embedded LGPL component revision changes, update the
pinned commits above and this file before publishing binaries built with the
new runtime.
