import { describe, expect, test } from "bun:test";

const dockerfile = await Bun.file(new URL("../Dockerfile", import.meta.url)).text();

describe("Docker build context", () => {
  test("copies pinned Unicode data before running the test suite", () => {
    const copyData = dockerfile.indexOf("COPY data ./data");
    const runTests = dockerfile.indexOf("RUN bun run lint");

    expect(copyData).toBeGreaterThanOrEqual(0);
    expect(runTests).toBeGreaterThan(copyData);
  });

  test("uses the Bun version pinned in .bun-version", async () => {
    const pinned = (await Bun.file(new URL("../.bun-version", import.meta.url)).text()).trim();
    expect(dockerfile).toContain(`FROM docker.io/oven/bun:${pinned}@sha256:`);
  });
});

describe("version", () => {
  test("the TypeScript and Blood versions carry the same number", async () => {
    const pkg = await Bun.file(new URL("../package.json", import.meta.url)).json();
    const blood = await Bun.file(new URL("../app/cli.blood", import.meta.url)).text();
    expect(blood).toContain(`pub const VERSION: str = "v${pkg.version}"`);
  });
});

describe("release licensing", () => {
  test("THIRD_PARTY_NOTICES exists and covers the bundled components", async () => {
    const notices = await Bun.file(
      new URL("../release/THIRD_PARTY_NOTICES", import.meta.url),
    ).text();
    for (const needle of ["marked", "Unicode", "Bun", "JavaScriptCore", "tinycc", "LGPL"]) {
      expect(notices).toContain(needle);
    }
  });

  test("the notices for the Blood version cover what is linked into it", async () => {
    const notices = await Bun.file(
      new URL("../release/blood/THIRD_PARTY_NOTICES", import.meta.url),
    ).text();
    for (const needle of ["`md`, `ansi` and `html`", "musl", "UNICODE LICENSE V3", "WHATWG"]) {
      expect(notices).toContain(needle);
    }
    expect(notices).toContain("BSD 3-Clause License\n\nRedistribution and use");
  });

  test("the full LGPL texts are present for the statically linked runtime", async () => {
    const v2 = await Bun.file(new URL("../release/LGPL-2.0.txt", import.meta.url)).text();
    const v21 = await Bun.file(new URL("../release/LGPL-2.1.txt", import.meta.url)).text();
    expect(v2).toContain("GNU LIBRARY GENERAL PUBLIC LICENSE");
    expect(v21).toContain("GNU LESSER GENERAL PUBLIC LICENSE");
  });

  test("corresponding-source instructions accompany the binary", async () => {
    const doc = await Bun.file(
      new URL("../release/CORRESPONDING_SOURCE.md", import.meta.url),
    ).text();
    // Pinned component commits and the relink entry points must be present.
    expect(doc).toContain("9749a871ac9f4fec0bc51eea60116890314e5e37"); // Bun
    expect(doc).toContain("98ba5155977261a0fdb17431816ab17b7fff031b"); // WebKit
    expect(doc).toContain("05f0fafaa3be31e31d7b4b5c17dc60f62c991171"); // TinyCC
    expect(doc).toContain("bun run build:release:local");
  });

  test("packaging script ships the right license files in every archive", async () => {
    const script = await Bun.file(
      new URL("../scripts/package-binaries.sh", import.meta.url),
    ).text();
    // The lists for the Blood binaries (Linux) and the Bun binaries (macOS).
    expect(script).toContain(
      "BLOOD_NOTICES=(LICENSE release/blood/THIRD_PARTY_NOTICES out/notices/BLOOD-LICENSE.txt out/notices/BLOOD-THIRD-PARTY-NOTICES.md out/notices/MUSL-COPYRIGHT.txt)",
    );
    expect(script).toContain(
      "BUN_NOTICES=(LICENSE release/THIRD_PARTY_NOTICES release/LGPL-2.0.txt release/LGPL-2.1.txt release/CORRESPONDING_SOURCE.md)",
    );
    // Regex (not a string) so the literal ${...} shell syntax isn't read as
    // a JS template placeholder. Pins the versioned archive name so a dropped
    // $VERSION can't slip through.
    expect(script).toMatch(
      /tar -C "\$stage\/\$p" .*-czf "assets\/mdview-\$VERSION-\$p\.tar\.gz" mdview "\$\{notices\[@\]##\*\/\}"/,
    );
    // The leading v is stripped so archive names use the bare version (0.1.0).
    expect(script).toMatch(/VERSION="\$\{VERSION#v\}"/);
  });
});
