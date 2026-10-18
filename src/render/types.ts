import type { Span } from "../style";

export interface Line {
  spans: Span[];
  /** Concatenation of span texts; used for search and no-color output. */
  plain: string;
}

export interface RenderedDocument {
  lines: Line[];
  /**
   * Index into `lines` of the first line of each rendered top-level block,
   * in document order. Lets the pager keep its place across re-renders that
   * change block heights.
   */
  blockStarts: number[];
}

export function mkLine(spans: Span[]): Line {
  return { spans, plain: spans.map((s) => s.text).join("") };
}

export const BLANK_LINE: Line = { spans: [], plain: "" };
