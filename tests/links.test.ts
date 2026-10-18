import { describe, expect, test } from "bun:test";
import { marked } from "marked";
import { resolveLink } from "../src/pager/files";
import { linkAtColumn, linkRanges, offsetAtColumn } from "../src/pager/links";
import { applyHighlights } from "../src/pager/search";
import { renderBlocks } from "../src/render/render";
import { mkLine } from "../src/render/types";

const render = (md: string, width = 80, wrapTables = false) =>
  renderBlocks(marked.lexer(md), width, { wrapTables });

describe("linkRanges", () => {
  test("link text and its trailing (url) form one range", () => {
    const [line] = render("see [the docs](docs.md) here");
    const ranges = linkRanges(line!);
    expect(ranges).toHaveLength(1);
    const r = ranges[0]!;
    expect(r.href).toBe("docs.md");
    expect(line!.plain.slice(r.start, r.end)).toBe("the docs (docs.md)");
  });

  test("autolinked URL whose text equals its href", () => {
    const [line] = render("<https://example.com>");
    expect(linkRanges(line!)).toEqual([
      { start: 0, end: "https://example.com".length, href: "https://example.com" },
    ]);
  });

  test("a link wrapped across lines yields a range on each line", () => {
    const lines = render("[one two three four five six](a.md)", 12);
    const withLinks = lines.filter((l) => linkRanges(l).length > 0);
    expect(withLinks.length).toBeGreaterThan(1);
    for (const l of withLinks) expect(linkRanges(l)[0]!.href).toBe("a.md");
  });

  test("links inside table cells keep their href", () => {
    const lines = render("| h |\n|---|\n| [x](x.md) |");
    expect(lines.flatMap(linkRanges).map((r) => r.href)).toEqual(["x.md"]);
  });

  test("search highlights do not lose the link", () => {
    const [line] = render("[abc](a.md)");
    const highlighted = mkLine(applyHighlights(line!, [{ start: 1, end: 2, current: true }]));
    expect(linkRanges(highlighted)[0]).toMatchObject({ start: 0, href: "a.md" });
  });

  test("two adjacent different links stay separate", () => {
    const [line] = render("[a](a.md)[b](b.md)");
    expect(linkRanges(line!).map((r) => r.href)).toEqual(["a.md", "b.md"]);
  });
});

describe("linkAtColumn", () => {
  test("hits link text by display column, misses plain text", () => {
    const [line] = render("go [here](h.md) now");
    expect(linkAtColumn(line!, 0)).toBeNull();
    expect(linkAtColumn(line!, 3)?.href).toBe("h.md");
    expect(linkAtColumn(line!, 200)).toBeNull();
  });

  test("columns after wide characters map correctly", () => {
    const [line] = render("日本 [x](x.md)");
    // "日本 " is 5 columns wide; the link starts at column 5.
    expect(linkAtColumn(line!, 4)).toBeNull();
    expect(linkAtColumn(line!, 5)?.href).toBe("x.md");
  });

  test("offsetAtColumn: either half of a wide character", () => {
    expect(offsetAtColumn("a日b", 1)).toBe(1);
    expect(offsetAtColumn("a日b", 2)).toBe(1);
    expect(offsetAtColumn("a日b", 3)).toBe(2);
    expect(offsetAtColumn("a日b", 4)).toBe(-1);
  });
});

describe("resolveLink", () => {
  const from = "/docs/guide/index.md";
  test("relative paths resolve against the current file's folder", () => {
    expect(resolveLink("other.md", from)).toBe("/docs/guide/other.md");
    expect(resolveLink("./sub/a.markdown", from)).toBe("/docs/guide/sub/a.markdown");
    expect(resolveLink("../README.md", from)).toBe("/docs/README.md");
    expect(resolveLink("/abs/x.MD", from)).toBe("/abs/x.MD");
  });

  test("fragments are dropped and %-escapes decoded", () => {
    expect(resolveLink("other.md#install", from)).toBe("/docs/guide/other.md");
    expect(resolveLink("my%20notes.md", from)).toBe("/docs/guide/my notes.md");
  });

  test("non-file and non-markdown links are rejected", () => {
    expect(resolveLink("https://example.com/a.md", from)).toBeNull();
    expect(resolveLink("mailto:me@example.com", from)).toBeNull();
    expect(resolveLink("#section", from)).toBeNull();
    expect(resolveLink("image.png", from)).toBeNull();
    expect(resolveLink("file:///etc/x.md", from)).toBeNull();
  });
});
