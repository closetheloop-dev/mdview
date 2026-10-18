import { type Span, sanitizeText, theme } from "../style";
import { displayWidth, truncateToWidth } from "../width";

const MAX_LABEL = 30;
const BAR = { inverse: true } as const;
const ACTIVE = { bold: true, fg: theme.heading } as const;

/**
 * Short, distinct tab labels: each file's base name, with parent folders
 * prepended only where needed to tell same-named files apart
 * ("docs/README.md" vs "README.md").
 */
export function tabLabels(absPaths: string[]): string[] {
  const parts = absPaths.map((p) => p.split("/").filter(Boolean));
  const depth = parts.map(() => 1);
  const label = (i: number) => parts[i]!.slice(-depth[i]!).join("/");
  for (;;) {
    const labels = parts.map((_, i) => label(i));
    let changed = false;
    labels.forEach((l, i) => {
      const clash = labels.some((other, j) => j !== i && other === l);
      if (clash && depth[i]! < parts[i]!.length) {
        depth[i]!++;
        changed = true;
      }
    });
    if (!changed) return labels;
  }
}

export interface TabHit {
  tab: number;
  /** 0-based display columns, end exclusive. */
  start: number;
  end: number;
}

export interface TabBar {
  spans: Span[];
  hits: TabHit[];
}

/**
 * Lay out the tab bar for `width` columns. When the tabs don't all fit, a
 * window around the active tab is shown with "‹"/"›" marking hidden tabs
 * on either side. Returns the row's spans, padded to the full width, plus
 * each visible tab's columns, for click hit-testing.
 *
 * The row is a solid reverse-video bar, like the status bar, so it stands
 * apart from the document in any color scheme; the active tab is a
 * normal-video gap in it, open to the page below.
 */
export function layoutTabBar(labels: string[], active: number, width: number): TabBar {
  const items = labels.map((l, i) => {
    const name = truncateToWidth(sanitizeText(l).replace(/\n/g, " "), MAX_LABEL, "…");
    return i < 9 ? ` ${i + 1}:${name} ` : ` ${name} `;
  });
  const widths = items.map(displayWidth);
  const n = items.length;
  // Width of tabs lo..hi with separators and any overflow markers.
  const span = (lo: number, hi: number) => {
    let w = hi - lo; // separators
    for (let i = lo; i <= hi; i++) w += widths[i]!;
    return w + (lo > 0 ? 1 : 0) + (hi < n - 1 ? 1 : 0);
  };
  let lo = active;
  let hi = active;
  for (;;) {
    if (hi + 1 < n && span(lo, hi + 1) <= width) hi++;
    else if (lo > 0 && span(lo - 1, hi) <= width) lo--;
    else break;
  }

  const spans: Span[] = [];
  const hits: TabHit[] = [];
  let col = 0;
  const push = (text: string, style: Span["style"]) => {
    spans.push({ text, style });
    col += displayWidth(text);
  };
  if (lo > 0) push("‹", BAR);
  for (let i = lo; i <= hi; i++) {
    if (i > lo) push("│", BAR);
    let text = items[i]!;
    // Only the lone active tab can be too wide (window growth checks fit).
    const room = width - col - (hi < n - 1 ? 1 : 0);
    if (displayWidth(text) > room) text = truncateToWidth(text, Math.max(0, room), "…");
    const start = col;
    push(text, i === active ? ACTIVE : BAR);
    hits.push({ tab: i, start, end: col });
  }
  // Pad to the full width; a "›" for hidden tabs sits at the right edge.
  const marker = hi < n - 1 ? "›" : "";
  const fill = width - col - marker.length;
  if (fill > 0) push(" ".repeat(fill), BAR);
  if (marker) push(marker, BAR);
  return { spans, hits };
}
