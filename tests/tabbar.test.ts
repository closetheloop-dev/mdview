import { describe, expect, test } from "bun:test";
import { layoutTabBar, tabLabels } from "../src/pager/tabbar";
import { displayWidth } from "../src/width";

const text = (labels: string[], active: number, width: number) =>
  layoutTabBar(labels, active, width)
    .spans.map((s) => s.text)
    .join("");

describe("tabLabels", () => {
  test("base names when distinct", () => {
    expect(tabLabels(["/a/one.md", "/b/two.md"])).toEqual(["one.md", "two.md"]);
  });

  test("parent folders added only to tell same-named files apart", () => {
    expect(tabLabels(["/p/README.md", "/p/docs/README.md", "/p/x.md"])).toEqual([
      "p/README.md",
      "docs/README.md",
      "x.md",
    ]);
  });

  test("goes deeper until labels differ", () => {
    expect(tabLabels(["/a/x/y.md", "/b/x/y.md"])).toEqual(["a/x/y.md", "b/x/y.md"]);
  });
});

describe("layoutTabBar", () => {
  test("numbers tabs; a full-width reverse-video bar with the active tab cut out", () => {
    const bar = layoutTabBar(["a.md", "b.md"], 1, 30);
    const row = bar.spans.map((s) => s.text).join("");
    expect(row.trimEnd()).toBe(" 1:a.md │ 2:b.md");
    expect(displayWidth(row)).toBe(30);
    for (const span of bar.spans) {
      const isActive = span.text === " 2:b.md ";
      expect(Boolean(span.style.inverse)).toBe(!isActive);
      if (isActive) expect(span.style.bold).toBe(true);
    }
  });

  test("hit ranges line up with the rendered tab text", () => {
    const labels = ["a.md", "longer-name.md", "c.md"];
    const bar = layoutTabBar(labels, 0, 80);
    const row = bar.spans.map((s) => s.text).join("");
    for (const hit of bar.hits) {
      expect(row.slice(hit.start, hit.end)).toContain(labels[hit.tab]!);
    }
  });

  test("overflow shows a window containing the active tab, with markers", () => {
    const labels = Array.from({ length: 20 }, (_, i) => `file-${i}.md`);
    for (const active of [0, 10, 19]) {
      const bar = layoutTabBar(labels, active, 40);
      const row = bar.spans.map((s) => s.text).join("");
      expect(displayWidth(row)).toBeLessThanOrEqual(40);
      expect(bar.hits.some((h) => h.tab === active)).toBe(true);
      expect(row.startsWith("‹")).toBe(active > 0 && bar.hits[0]!.tab > 0);
      expect(row.endsWith("›")).toBe(bar.hits[bar.hits.length - 1]!.tab < 19);
    }
  });

  test("a lone over-wide active tab is truncated to the width", () => {
    const row = text(["x".repeat(25), "y".repeat(25)], 0, 12);
    expect(displayWidth(row)).toBeLessThanOrEqual(12);
  });

  test("CJK labels stay within the width", () => {
    const labels = Array.from({ length: 8 }, () => "日本語のファイル.md");
    for (let active = 0; active < 8; active++) {
      expect(displayWidth(text(labels, active, 30))).toBeLessThanOrEqual(30);
    }
  });

  test("control characters in file names are stripped", () => {
    expect(text(["evil\x1b]0;x\x07.md", "b.md"], 0, 80)).not.toContain("\x1b");
  });
});
