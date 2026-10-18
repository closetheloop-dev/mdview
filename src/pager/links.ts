import type { Line } from "../render/types";
import { displayWidth, graphemes } from "../width";

export interface LinkRange {
  /** Character offsets into the line's plain text (like search matches). */
  start: number;
  end: number;
  href: string;
}

/**
 * The links on a rendered line: runs of spans carrying the same `link`
 * style, merged. A link wrapped across lines yields one range per line.
 */
export function linkRanges(line: Line): LinkRange[] {
  const out: LinkRange[] = [];
  let pos = 0;
  for (const span of line.spans) {
    const href = span.style.link;
    const end = pos + span.text.length;
    if (href) {
      const last = out[out.length - 1];
      if (last && last.href === href && last.end === pos) last.end = end;
      else out.push({ start: pos, end, href });
    }
    pos = end;
  }
  return out;
}

/**
 * Character offset of the grapheme covering display column `col` (0-based)
 * in `text`, or -1 past the end. A click on either half of a wide character
 * lands on that character.
 */
export function offsetAtColumn(text: string, col: number): number {
  let used = 0;
  let offset = 0;
  for (const g of graphemes(text)) {
    used += displayWidth(g);
    if (col < used) return offset;
    offset += g.length;
  }
  return -1;
}

/** The link under display column `col` of `line`, if any. */
export function linkAtColumn(line: Line, col: number): LinkRange | null {
  const at = offsetAtColumn(line.plain, col);
  if (at < 0) return null;
  return linkRanges(line).find((r) => r.start <= at && at < r.end) ?? null;
}
