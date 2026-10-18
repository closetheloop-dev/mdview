import type { Tokens } from "marked";
import { type Span, theme } from "../style";
import { displayWidth, graphemes } from "../width";
import { renderInline } from "./inline";
import { type Line, mkLine } from "./types";
import { wrapSpans } from "./wrap";

const borderStyle = { fg: theme.border } as const;

type Align = "left" | "center" | "right" | null;

interface Cell {
  spans: Span[];
  width: number;
}

const MIN_COL = 3;

/**
 * Render a table as box-drawn lines at most `width` columns wide. Cells that
 * don't fit are truncated with "…", or with `wrap`, word-wrapped within their
 * column (rows then span several lines, separated by rules).
 */
export function renderTable(token: Tokens.Table, width: number, wrap = false): Line[] {
  const headerRow = token.header.map(toCell);
  const bodyRows = token.rows.map((row) => row.map(toCell));
  const aligns: Align[] = token.align;
  const ncols = headerRow.length;

  const colWidths = headerRow.map((cell, i) =>
    Math.max(MIN_COL, cell.width, ...bodyRows.map((row) => row[i]?.width ?? 0)),
  );

  // Total rendered width: "│ cell │ cell │" = 1 border + per-column (2 padding + 1 border).
  const total = () => colWidths.reduce((n, w) => n + w, 0) + 3 * ncols + 1;
  while (total() > width) {
    const widest = colWidths.indexOf(Math.max(...colWidths));
    if (colWidths[widest]! <= MIN_COL) break; // narrower than we can go; overflow
    colWidths[widest]!--;
  }

  const rowLines = wrap ? wrappedRowLines : truncatedRowLine;
  const lines: Line[] = [];
  lines.push(borderLine(colWidths, "┌", "┬", "┐"));
  lines.push(...rowLines(headerRow, colWidths, aligns, true));
  lines.push(borderLine(colWidths, "├", "┼", "┤"));
  bodyRows.forEach((row, i) => {
    if (wrap && i > 0) lines.push(borderLine(colWidths, "├", "┼", "┤"));
    lines.push(...rowLines(row, colWidths, aligns, false));
  });
  lines.push(borderLine(colWidths, "└", "┴", "┘"));
  return lines;
}

function toCell(cell: Tokens.TableCell): Cell {
  // Tables are single-line; collapse any hard breaks to spaces.
  const spans = renderInline(cell.tokens).map((s) => ({
    ...s,
    text: s.text.replace(/\n/g, " "),
  }));
  return { spans, width: displayWidth(spans.map((s) => s.text).join("")) };
}

function borderLine(colWidths: number[], left: string, mid: string, right: string): Line {
  const text = left + colWidths.map((w) => "─".repeat(w + 2)).join(mid) + right;
  return mkLine([{ text, style: borderStyle }]);
}

function truncatedRowLine(
  row: Cell[],
  colWidths: number[],
  aligns: Align[],
  header: boolean,
): Line[] {
  const cells = colWidths.map((colWidth, i) => {
    const cell = row[i] ?? { spans: [], width: 0 };
    return cell.width > colWidth ? truncateCell(cell, colWidth) : cell;
  });
  return [contentLine(cells, colWidths, aligns, header)];
}

function wrappedRowLines(
  row: Cell[],
  colWidths: number[],
  aligns: Align[],
  header: boolean,
): Line[] {
  const wrapped = colWidths.map((colWidth, i) => wrapSpans(row[i]?.spans ?? [], colWidth));
  const height = Math.max(...wrapped.map((cellLines) => cellLines.length));
  const lines: Line[] = [];
  for (let k = 0; k < height; k++) {
    const cells = wrapped.map((cellLines) => {
      const spans = cellLines[k] ?? [];
      return { spans, width: displayWidth(spans.map((s) => s.text).join("")) };
    });
    lines.push(contentLine(cells, colWidths, aligns, header));
  }
  return lines;
}

/** One table row line from cells already fitted to their column widths. */
function contentLine(cells: Cell[], colWidths: number[], aligns: Align[], header: boolean): Line {
  const spans: Span[] = [{ text: "│", style: borderStyle }];
  for (let i = 0; i < colWidths.length; i++) {
    const colWidth = colWidths[i]!;
    const cell = cells[i]!;
    const cellSpans = header
      ? cell.spans.map((s) => ({ ...s, style: { ...s.style, bold: true } }))
      : cell.spans;
    const pad = colWidth - cell.width;
    const [padLeft, padRight] =
      aligns[i] === "right"
        ? [pad, 0]
        : aligns[i] === "center"
          ? [Math.floor(pad / 2), Math.ceil(pad / 2)]
          : [0, pad];
    spans.push({ text: " ".repeat(padLeft + 1), style: {} });
    spans.push(...cellSpans);
    spans.push({ text: " ".repeat(padRight + 1), style: {} });
    spans.push({ text: "│", style: borderStyle });
  }
  return mkLine(spans);
}

function truncateCell(cell: Cell, maxWidth: number): Cell {
  const budget = Math.max(0, maxWidth - 1); // reserve one column for "…"
  const spans: Span[] = [];
  let used = 0;
  outer: for (const span of cell.spans) {
    let text = "";
    for (const g of graphemes(span.text)) {
      const w = displayWidth(g);
      if (used + w > budget) {
        if (text) spans.push({ text, style: span.style });
        break outer;
      }
      text += g;
      used += w;
    }
    if (text) spans.push({ text, style: span.style });
  }
  spans.push({ text: "…", style: { dim: true } });
  return { spans, width: used + 1 };
}
