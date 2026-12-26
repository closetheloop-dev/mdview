#!/usr/bin/env bash
# Packages the binaries in out/ (produced by the Dockerfile export stage)
# into release assets in assets/: one tar.gz per platform with a bare
# `mdview` and its license notices inside, plus SHA256SUMS.txt.
# Takes the release version (including the v, e.g. v0.3.0) as its only
# argument; it becomes part of each archive name and has to be the version
# in the source. Shared by release.yml and release-dryrun.yml; runnable
# locally after a docker buildx export (see Dockerfile header).
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:?usage: package-binaries.sh <version>  (e.g. v0.3.0)}"
VERSION="${VERSION#v}" # archive names use the bare version (0.3.0), matching package.json

PLATFORMS=(linux-x64 linux-arm64 darwin-x64 darwin-arm64)

# Every archive must carry the license notices for what its binary contains.
# All land flat at the top of the archive, next to the binary.
#
# Blood version (linux-*): Blood's standard library and packages, musl, and
# Unicode-derived data. The texts in out/notices come from the exact versions
# the binary was built with.
BLOOD_NOTICES=(LICENSE release/blood/THIRD_PARTY_NOTICES out/notices/BLOOD-LICENSE.txt out/notices/BLOOD-THIRD-PARTY-NOTICES.md out/notices/MUSL-COPYRIGHT.txt)
# TypeScript version (darwin-*): marked, Unicode-derived data, and the Bun
# runtime, whose statically linked JavaScriptCore/WebKit (LGPL-2) and TinyCC
# (LGPL-2.1) require the full LGPL texts to accompany each binary copy.
BUN_NOTICES=(LICENSE release/THIRD_PARTY_NOTICES release/LGPL-2.0.txt release/LGPL-2.1.txt release/CORRESPONDING_SOURCE.md)

for f in "${BLOOD_NOTICES[@]}" "${BUN_NOTICES[@]}"; do
  if [[ ! -s "$f" ]]; then
    echo "error: $f missing — required in the release archives" >&2
    exit 1
  fi
done

source_version="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' package.json | head -1)"
if [[ "$VERSION" != "$source_version" ]]; then
  echo "error: asked to package $VERSION, but package.json says $source_version" >&2
  exit 1
fi

rm -rf assets
mkdir -p assets
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
for p in "${PLATFORMS[@]}"; do
  if [[ ! -f "out/$p/mdview" ]]; then
    echo "error: out/$p/mdview missing — build first (see Dockerfile header)" >&2
    exit 1
  fi
  if [[ "$p" == linux-* ]]; then notices=("${BLOOD_NOTICES[@]}"); else notices=("${BUN_NOTICES[@]}"); fi
  mkdir "$stage/$p"
  install -m 0755 "out/$p/mdview" "$stage/$p/mdview"
  install -m 0644 "${notices[@]}" "$stage/$p/"
  tar -C "$stage/$p" --owner=0 --group=0 -czf "assets/mdview-$VERSION-$p.tar.gz" mdview "${notices[@]##*/}"
done
(cd assets && sha256sum mdview-*.tar.gz > SHA256SUMS.txt)

echo "release assets:"
ls -l assets
