# Builds the release binaries of mdview:
#   linux-x64, linux-arm64     Blood version (app/, cmd/, term/)
#   darwin-x64, darwin-arm64   TypeScript version (src/), with Bun
#
# Used by .github/workflows/{build,release,release-dryrun}.yml, and runnable
# locally on Linux x64:
#   docker buildx build --target export -o type=local,dest=./out .
# drops these onto the host (scratch export stage = files only, no image to
# run):
#   out/<platform>/mdview   the binaries
#   out/notices/            license texts of the parts linked into the Blood ones
#
# Lint, type checks and the full test suites of both versions gate the build.
# The version comes from package.json and app/cli.blood; tests/build.test.ts
# checks that they agree.

# --- Blood version ---------------------------------------------------------
# Blood has no official Docker image, so the compiler comes from its GitHub
# release. BLOOD_VERSION must match `toolchain` in workspace.blood; when it
# changes, take BLOOD_SHA256 from SHA256SUMS.txt of that release.
#
# BLOOD_TOOLS can name a ready-made image of the stage blood-tools instead, to
# save the downloads. Both the compiler and the programs it builds need a CPU
# with AVX2; without it, `blood` ends with exit code 127.
ARG BLOOD_TOOLS=blood-tools

FROM docker.io/library/debian:13@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c AS blood-tools
ARG BLOOD_VERSION=0.0.23
ARG BLOOD_SHA256=22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a

# clang and lld link the binaries, musl-dev is the C library linked into them
# (one per architecture), git fetches the locked Blood packages, and qemu-user
# starts the arm64 binary.
RUN set -eux; \
    dpkg --add-architecture arm64; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      ca-certificates clang curl git lld musl-dev musl-dev:arm64 qemu-user; \
    rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    curl -fsSL --retry 3 -o /tmp/blood.tar.gz \
      "https://github.com/anomalyco/blood/releases/download/v${BLOOD_VERSION}/blood-${BLOOD_VERSION}-linux-x86_64.tar.gz"; \
    echo "${BLOOD_SHA256}  /tmp/blood.tar.gz" | sha256sum -c -; \
    mkdir -p /opt/blood; \
    tar -xzf /tmp/blood.tar.gz -C /opt/blood --no-same-owner; \
    rm /tmp/blood.tar.gz; \
    /opt/blood/blood --version
ENV PATH="/opt/blood:${PATH}"
ENV BLOOD_VERSION=${BLOOD_VERSION}
# Fail instead of downloading another compiler if the versions differ.
ENV BLOOD_TOOLCHAIN_AUTO=0

FROM ${BLOOD_TOOLS} AS blood
WORKDIR /src
COPY workspace.blood package.lock ./
COPY cmd ./cmd
COPY app ./app
COPY term ./term
COPY data ./data
COPY scripts/generate_case_tables.blood ./scripts/
RUN grep -qF "toolchain: \"${BLOOD_VERSION}\"" workspace.blood

# Fetches exactly the packages in package.lock and verifies their hashes.
RUN blood pkg fetch

RUN blood check && blood lint
# Without root's special rights: one test needs a file it isn't allowed to
# read, and root may read everything.
RUN setpriv --inh-caps=-all --bounding-set=-all blood test
RUN blood run scripts/generate_case_tables.blood -- --check

RUN set -eux; \
    mkdir -p /out/linux-x64 /out/linux-arm64 /out/notices; \
    blood build mdview.main --release --target x86_64-unknown-linux-musl \
      -o /out/linux-x64/mdview; \
    blood build mdview.main --release --target aarch64-unknown-linux-musl \
      -o /out/linux-arm64/mdview; \
    cp /opt/blood/LICENSE /out/notices/BLOOD-LICENSE.txt; \
    cp /opt/blood/THIRD-PARTY-NOTICES.md /out/notices/BLOOD-THIRD-PARTY-NOTICES.md; \
    cp /usr/share/doc/musl-dev/copyright /out/notices/MUSL-COPYRIGHT.txt

# Both architectures render the same document the same way.
COPY demo.md ./
RUN set -eux; \
    /out/linux-x64/mdview demo.md > /tmp/x64.txt; \
    qemu-aarch64 /out/linux-arm64/mdview demo.md > /tmp/arm64.txt; \
    cmp /tmp/x64.txt /tmp/arm64.txt

# Long output arrives completely in a non-blocking pipe with a slow reader.
RUN set -eux; \
    seq 1 50000 | sed 's/$/\n/' > /tmp/long.md; \
    /out/linux-x64/mdview /tmp/long.md > /tmp/long.txt; \
    perl -MFcntl -e 'pipe(R, W); fcntl(W, F_SETFL, fcntl(W, F_GETFL, 0) | O_NONBLOCK) or die; \
      if (!fork) { open(STDOUT, ">&", \*W); exec @ARGV } close W; sleep 1; print <R>; wait; exit($? >> 8)' \
      /out/linux-x64/mdview /tmp/long.md > /tmp/piped.txt; \
    cmp /tmp/long.txt /tmp/piped.txt

# An empty system: the binary only starts here if it's really self-contained.
FROM scratch AS smoke
COPY --from=blood /out/linux-x64/mdview /mdview
RUN ["/mdview", "--version"]

# --- TypeScript version ----------------------------------------------------
# The Bun version must match .bun-version. Built with `bun build --compile`,
# not ahead of time (AOT) with `bun compile`: that can't build for other
# platforms.
FROM docker.io/oven/bun:1.5.0@sha256:01967713f1169462f5d7a800801b3371a1061262bb44b9425a9049cee5d8eed8 AS bun
WORKDIR /src

# .gitignore is needed by biome (vcs.useIgnoreFile in biome.jsonc)
COPY package.json bun.lock tsconfig.json biome.jsonc .gitignore .bun-version ./
RUN test "$(bun --version)" = "$(cat .bun-version)"
RUN bun install --frozen-lockfile

COPY src ./src
COPY tests ./tests
COPY data ./data
# These files are under test (tests/build.test.ts checks build-context,
# version and licensing invariants), so the test gate needs them present.
COPY Dockerfile LICENSE ./
COPY app/cli.blood ./app/
COPY release ./release
COPY scripts ./scripts
RUN bun run lint && bun run typecheck && bun test

RUN set -eux; \
    VERSION="$(bun -p 'require("./package.json").version')"; \
    for t in darwin-x64 darwin-arm64; do \
      bun build src/index.ts --compile --minify --target=bun-$t \
        --define "APP_VERSION=\"v${VERSION}\"" --outfile "/out/$t/mdview"; \
    done

# --- Result ----------------------------------------------------------------
FROM scratch AS export
COPY --from=blood /out /
COPY --from=bun /out /
# Makes the smoke stage part of every build.
COPY --from=smoke /mdview /linux-x64/mdview
