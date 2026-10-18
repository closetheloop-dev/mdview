import type { Token } from "marked";
import { renderDocument } from "../render/render";
import type { Line } from "../render/types";
import { type LinkRange, linkRanges } from "./links";
import { findMatches, type HighlightRange, type Match, pickInitialMatch } from "./search";

export interface LinkRef extends LinkRange {
  line: number;
}

/** One open document: its rendering, scroll position, search, and link selection. */
export class Tab {
  lines: Line[] = [];
  offset = 0;
  query: string | null = null;
  matches: Match[] = [];
  current = -1;
  searchDir: 1 | -1 = 1;
  selectedLink: LinkRef | null = null;
  private blockStarts: number[] = [];
  private renderedFor: { width: number; wrapTables: boolean } | null = null;
  private viewRows = 1;
  private linkCache: LinkRef[] | null = null;
  private stopWatching: (() => void) | null = null;

  constructor(
    /** Absolute path: base for relative links and the open prompt. */
    readonly absPath: string,
    /** Symlink-resolved path, to detect a file that is already open. */
    readonly realPath: string,
    /** Path shown in the status bar. */
    readonly name: string,
    private tokens: Token[],
  ) {}

  /** Attach the file watcher's stop function, called on dispose(). */
  watchWith(stop: () => void): void {
    this.stopWatching = stop;
  }

  dispose(): void {
    this.stopWatching?.();
    this.stopWatching = null;
  }

  /**
   * Bring the rendering up to date with the terminal and settings. Cheap
   * when nothing changed, so it runs before every key and paint; background
   * tabs only re-render once they are shown.
   */
  layout(width: number, viewRows: number, wrapTables: boolean): void {
    this.viewRows = viewRows;
    const r = this.renderedFor;
    if (!r || r.width !== width || r.wrapTables !== wrapTables) {
      this.rerender(width, wrapTables);
    }
    this.scrollTo(this.offset);
  }

  /** Replace the document (file changed on disk), keeping scroll position. */
  setDocument(tokens: Token[]): void {
    this.tokens = tokens;
    const r = this.renderedFor;
    this.renderedFor = null;
    if (r) this.render(r.width, r.wrapTables);
    this.selectedLink = null;
    this.scrollTo(this.offset);
  }

  get maxOffset(): number {
    return Math.max(0, this.lines.length - this.viewRows);
  }

  scrollTo(offset: number): void {
    this.offset = Math.min(this.maxOffset, Math.max(0, offset));
  }

  private render(width: number, wrapTables: boolean): void {
    const doc = renderDocument(this.tokens, width, { wrapTables });
    this.lines = doc.lines;
    this.blockStarts = doc.blockStarts;
    this.renderedFor = { width, wrapTables };
    this.linkCache = null;
    this.refreshMatches();
  }

  /**
   * Re-render, keeping the top line anchored to the same block, at the same
   * relative position within it (blocks above may change height, so a
   * document-wide proportional offset would jump).
   */
  private rerender(width: number, wrapTables: boolean): void {
    if (!this.renderedFor) {
      this.render(width, wrapTables);
      return;
    }
    const block = this.blockAt(this.offset);
    const delta = block < 0 ? this.offset : this.offset - this.blockStarts[block]!;
    const oldLen = this.blockLength(block);
    this.render(width, wrapTables);
    this.selectedLink = null;
    if (block < 0) {
      this.scrollTo(delta);
      return;
    }
    const newLen = this.blockLength(block);
    const scaled = oldLen > 0 ? Math.round((delta * newLen) / oldLen) : 0;
    this.scrollTo((this.blockStarts[block] ?? 0) + Math.min(scaled, Math.max(0, newLen - 1)));
  }

  private blockAt(line: number): number {
    let block = -1;
    for (let k = 0; k < this.blockStarts.length && this.blockStarts[k]! <= line; k++) block = k;
    return block;
  }

  private blockLength(block: number): number {
    if (block < 0) return 0;
    const start = this.blockStarts[block] ?? this.lines.length;
    return (this.blockStarts[block + 1] ?? this.lines.length) - start;
  }

  // --- search ---

  /** Re-run the active search against re-rendered lines, keeping `current` valid. */
  private refreshMatches(): void {
    if (!this.query) return;
    this.matches = findMatches(this.lines, this.query);
    this.current =
      this.matches.length === 0 ? -1 : Math.max(0, Math.min(this.current, this.matches.length - 1));
  }

  /** Start a search; returns a status message on failure. */
  commitSearch(query: string, dir: 1 | -1): string | null {
    if (!query) {
      this.clearSearch();
      return null;
    }
    this.searchDir = dir;
    this.query = query;
    this.matches = findMatches(this.lines, query);
    if (this.matches.length === 0) {
      this.query = null;
      this.current = -1;
      return `Pattern not found: ${query}`;
    }
    this.current = pickInitialMatch(this.matches, this.offset, this.searchDir);
    this.scrollToLine(this.matches[this.current]!.line);
    return null;
  }

  clearSearch(): void {
    this.query = null;
    this.matches = [];
    this.current = -1;
  }

  /** Step to the next/previous match; returns a status message on failure. */
  gotoMatch(dir: 1 | -1): string | null {
    if (this.matches.length === 0) {
      return this.query === null ? "No search active" : `Pattern not found: ${this.query}`;
    }
    const step = dir * this.searchDir;
    this.current = (this.current + step + this.matches.length) % this.matches.length;
    this.scrollToLine(this.matches[this.current]!.line);
    return null;
  }

  /** Scroll so `line` is visible, placing it a third down if it was not. */
  private scrollToLine(line: number): void {
    if (line < this.offset || line >= this.offset + this.viewRows) {
      this.scrollTo(line - Math.floor(this.viewRows / 3));
    }
  }

  // --- links ---

  private get links(): LinkRef[] {
    if (!this.linkCache) {
      this.linkCache = this.lines.flatMap((line, i) =>
        linkRanges(line).map((r) => ({ ...r, line: i })),
      );
    }
    return this.linkCache;
  }

  /**
   * Select the next (dir 1) or previous (-1) link. With nothing selected,
   * starts from the first link on screen (or the last, going backward).
   * Returns a status message when there are no links.
   */
  selectLink(dir: 1 | -1): string | null {
    const links = this.links;
    if (links.length === 0) return "No links in this document";
    const sel = this.selectedLink;
    let next: number;
    if (sel) {
      const i = links.findIndex((l) => l.line === sel.line && l.start === sel.start);
      next = (i + dir + links.length) % links.length;
    } else if (dir === 1) {
      next = links.findIndex((l) => l.line >= this.offset);
      if (next < 0) next = 0;
    } else {
      const bottom = this.offset + this.viewRows;
      next = links.findLastIndex((l) => l.line < bottom);
      if (next < 0) next = links.length - 1;
    }
    this.selectedLink = links[next]!;
    this.scrollToLine(this.selectedLink.line);
    return null;
  }

  /** Highlights for document line `index`: search matches plus the selected link. */
  highlights(index: number): HighlightRange[] {
    const ranges: HighlightRange[] = [];
    if (this.query) {
      this.matches.forEach((m, mi) => {
        if (m.line === index)
          ranges.push({ start: m.start, end: m.end, current: mi === this.current });
      });
    }
    const sel = this.selectedLink;
    if (sel && sel.line === index) ranges.push({ start: sel.start, end: sel.end, current: true });
    return ranges;
  }
}
