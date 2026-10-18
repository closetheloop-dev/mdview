import { describe, expect, test } from "bun:test";
import { marked } from "marked";
import { renderBlocks } from "../src/render/render";
import { displayWidth } from "../src/width";

const TABLE = `| Left | Center | Right |
|:-----|:------:|------:|
| a | bb | 12345 |
| longer cell | c | 1 |`;

const plains = (md: string, width = 80) =>
  renderBlocks(marked.lexer(md), width).map((l) => l.plain);

describe("renderTable", () => {
  test("box drawing structure", () => {
    const lines = plains(TABLE);
    expect(lines[0]!.startsWith("┌")).toBe(true);
    expect(lines[0]!.endsWith("┐")).toBe(true);
    expect(lines[2]!.startsWith("├")).toBe(true);
    expect(lines[5]!.startsWith("└")).toBe(true);
    // all rows same width
    const widths = new Set(lines.map((l) => displayWidth(l)));
    expect(widths.size).toBe(1);
  });

  test("alignment padding", () => {
    const lines = plains(TABLE);
    const row = lines[3]!; // | a | bb | 12345 |
    const cells = row.split("│").slice(1, -1);
    expect(cells[0]).toMatch(/^ a +$/); // left aligned
    expect(cells[1]).toMatch(/^ +bb +$/); // centered
    expect(cells[2]).toMatch(/^ +12345 $/); // right aligned
  });

  test("header is bold", () => {
    const lines = renderBlocks(marked.lexer(TABLE), 80);
    const header = lines[1]!;
    const headerText = header.spans.filter((s) => s.text.trim().length > 0 && s.text !== "│");
    expect(headerText.length).toBeGreaterThan(0);
    for (const s of headerText) expect(s.style.bold).toBe(true);
  });

  test("wide table is shrunk to terminal width with ellipsis", () => {
    const wide = `| ${"a".repeat(60)} | ${"b".repeat(60)} |\n|---|---|\n| x | y |`;
    const lines = plains(wide, 40);
    for (const l of lines) expect(displayWidth(l)).toBeLessThanOrEqual(40);
    expect(lines[1]).toContain("…");
  });

  test("cjk cells measured by display width", () => {
    const md = `| h |\n|---|\n| 日本語 |`;
    const lines = plains(md);
    const widths = new Set(lines.map((l) => displayWidth(l)));
    expect(widths.size).toBe(1);
  });

  test("table does not exceed a very narrow render width", () => {
    const lines = plains("| h |\n|---|\n| x |", 1);
    for (const line of lines) {
      expect(displayWidth(line)).toBeLessThanOrEqual(1);
    }
  });
});

describe("renderTable wrap mode", () => {
  const wrapped = (md: string, width = 80) =>
    renderBlocks(marked.lexer(md), width, { wrapTables: true }).map((l) => l.plain);
  const cellText = (lines: string[], col: number) =>
    lines
      .filter((l) => l.startsWith("│"))
      .map((l) => l.split("│")[col + 1]!.trim())
      .filter(Boolean)
      .join(" ");

  const LONG = "the quick brown fox jumps over the lazy dog again and again";
  const WIDE = `| Name | Description |\n|---|---|\n| a | ${LONG} |\n| b | short |`;

  test("long cells wrap instead of truncating, within width", () => {
    const lines = wrapped(WIDE, 30);
    for (const l of lines) expect(displayWidth(l)).toBe(30);
    expect(lines.join("\n")).not.toContain("…");
    // Body row "a" plus its wrapped continuation lines (header, rules excluded).
    const rowA = lines.slice(
      3,
      lines.findIndex((l, i) => i > 3 && l.startsWith("├")),
    );
    expect(rowA.length).toBeGreaterThan(1);
    expect(cellText(rowA, 1)).toBe(LONG);
    expect(cellText(rowA, 0)).toBe("a");
  });

  test("rules separate body rows only in wrap mode", () => {
    const rules = (lines: string[]) => lines.filter((l) => l.startsWith("├")).length;
    expect(rules(wrapped(WIDE, 30))).toBe(2); // under header + between the two rows
    expect(rules(plains(WIDE, 30))).toBe(1);
  });

  test("table that fits renders like truncate mode apart from row rules", () => {
    const lines = wrapped(TABLE);
    const withoutRowRules = lines.filter((l, i) => !(i > 2 && l.startsWith("├")));
    expect(withoutRowRules).toEqual(plains(TABLE));
  });

  test("alignment applies to continuation lines", () => {
    const md = `| h |\n|--:|\n| aaaa bb |`;
    const lines = wrapped(md, 8); // column is 4 wide
    const body = lines.slice(3, -1);
    expect(body).toEqual(["│ aaaa │", "│   bb │"]);
  });

  test("cjk cells wrap by display width", () => {
    const md = `| h |\n|---|\n| ${"日本語".repeat(6)} |`;
    const lines = wrapped(md, 12);
    for (const l of lines) expect(displayWidth(l)).toBeLessThanOrEqual(12);
    expect(cellText(lines.slice(3, -1), 0).replace(/ /g, "")).toBe("日本語".repeat(6));
  });

  test("tables nested in lists follow the option", () => {
    const md = `- item\n\n  ${WIDE.replace(/\n/g, "\n  ")}`;
    const lines = renderBlocks(marked.lexer(md), 30, { wrapTables: true }).map((l) => l.plain);
    expect(lines.join("\n")).not.toContain("…");
  });
});
