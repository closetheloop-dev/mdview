import { basename, dirname, resolve } from "node:path";
import { truncateSpansToWidth } from "../render/wrap";
import { paintSpans, type Span, sanitizeText } from "../style";
import { displayWidth, graphemes, truncateToWidth } from "../width";
import {
  completePath,
  type DirEntry,
  displayPath,
  expandTilde,
  isDirectory,
  listDir,
  loadFile,
  realPath,
  resolveLink,
  watchForChanges,
} from "./files";
import { type Key, KeyDecoder } from "./keys";
import { linkAtColumn } from "./links";
import { enterScreen, leaveScreen, paintFrame, setMouse } from "./screen";
import { applyHighlights, SearchHistory } from "./search";
import { Tab } from "./tab";
import { layoutTabBar, tabLabels } from "./tabbar";

const MIN_RENDER_WIDTH = 20;
const WHEEL_LINES = 3;

export interface PagerOptions {
  /** Start with table cells wrapped instead of truncated (toggled by `t`). */
  wrapTables?: boolean;
}

type Mode = "view" | "search-input" | "open-input" | "picker" | "confirm-quit";

interface Picker {
  dir: string;
  entries: DirEntry[];
  selected: number;
  top: number;
  filter: string;
  filtering: boolean;
}

/** Line-editing keys shared by the prompts; null when `key` is not one. */
function editInput(value: string, key: Key): string | null {
  switch (key.name) {
    case "char":
      return value + key.ch;
    case "backspace":
      return graphemes(value).slice(0, -1).join("");
    case "ctrl-u":
      return "";
    default:
      return null;
  }
}

export class Pager {
  private tabs: Tab[] = [];
  private active = 0;
  private wrapTables: boolean;
  private mouse = true;
  private running = false;
  private rows = 24;
  private cols = 80;
  private mode: Mode = "view";
  private input = ""; // text of the search or open prompt
  private searchDir: 1 | -1 = 1; // direction of the search being typed
  private candidates: string[] = []; // ambiguous completions in the open prompt
  private picker: Picker | null = null;
  private message: string | null = null;
  private readonly history = new SearchHistory(); // shared by / and ?, like less/vim
  private readonly decoder = new KeyDecoder();
  private escTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(opts: PagerOptions = {}) {
    this.wrapTables = opts.wrapTables ?? false;
  }

  get tabCount(): number {
    return this.tabs.length;
  }

  private get tab(): Tab {
    return this.tabs[this.active]!;
  }

  /**
   * Open the command-line files as tabs, in order, showing the first.
   * Returns an error message for each file that could not be opened.
   */
  openInitial(paths: string[]): string[] {
    const errors: string[] = [];
    for (const path of paths) {
      const err = this.openFile(path, path);
      if (err) errors.push(err);
    }
    this.active = 0;
    return errors;
  }

  run(initialMessage: string | null = null): void {
    this.running = true;
    this.message = initialMessage;
    enterScreen();
    setMouse(this.mouse);
    this.measure();
    process.stdin.on("data", (chunk: Buffer) => {
      if (this.escTimer) {
        clearTimeout(this.escTimer);
        this.escTimer = null;
      }
      // One paint per chunk: a fast wheel spin delivers many events at once.
      for (const key of this.decoder.decode(chunk)) this.handleKey(key);
      this.paint();
      // A lone ESC (or split sequence) is buffered; if no continuation
      // arrives shortly, treat it as a real Escape press.
      if (this.decoder.hasPending) {
        this.escTimer = setTimeout(() => {
          this.escTimer = null;
          for (const key of this.decoder.flush()) this.handleKey(key);
          this.paint();
        }, 50);
      }
    });
    process.stdout.on("resize", () => {
      this.measure();
      this.paint();
    });
    this.paint();
  }

  // --- tabs ---

  /**
   * Open `path` in a new tab after the current one and switch to it; if the
   * file is already open, just switch to its tab. Returns an error message
   * if the file cannot be read.
   */
  private openFile(path: string, name?: string): string | null {
    const abs = resolve(path);
    const real = realPath(abs);
    const existing = this.tabs.findIndex((t) => t.realPath === real);
    if (existing >= 0) {
      this.active = existing;
      return null;
    }
    const label = name ?? displayPath(abs);
    const loaded = loadFile(abs);
    if ("error" in loaded) return `cannot open ${label}: ${loaded.error}`;
    const tab = new Tab(abs, real, label, loaded.tokens);
    tab.watchWith(
      watchForChanges(abs, loaded.source, (tokens) => {
        tab.setDocument(tokens);
        if (this.running && this.tabs[this.active] === tab) this.paint();
      }),
    );
    const at = this.tabs.length === 0 ? 0 : this.active + 1;
    this.tabs.splice(at, 0, tab);
    this.active = at;
    return null;
  }

  private closeTab(): void {
    this.tab.dispose();
    this.tabs.splice(this.active, 1);
    if (this.tabs.length === 0) this.quit();
    this.active = Math.min(this.active, this.tabs.length - 1);
  }

  private switchTab(index: number): void {
    if (index >= 0 && index < this.tabs.length) this.active = index;
  }

  private openLink(href: string): void {
    const target = resolveLink(href, this.tab.absPath);
    if (target === null) {
      this.message = `Not a local markdown file: ${href}`;
      return;
    }
    this.message = this.openFile(target);
  }

  // --- layout ---

  private measure(): void {
    this.rows = process.stdout.rows || 24;
    this.cols = process.stdout.columns || 80;
  }

  private get showTabBar(): boolean {
    return this.tabs.length >= 2;
  }

  private get viewRows(): number {
    return Math.max(1, this.rows - 1 - (this.showTabBar ? 1 : 0));
  }

  /** Bring the active tab's rendering in line with the terminal and settings. */
  private layoutActive(): Tab {
    const tab = this.tab;
    tab.layout(Math.max(MIN_RENDER_WIDTH, this.cols), this.viewRows, this.wrapTables);
    return tab;
  }

  private tabBar() {
    const labels = tabLabels(this.tabs.map((t) => t.absPath));
    return layoutTabBar(labels, this.active, this.cols);
  }

  // --- input ---

  private handleKey(key: Key): void {
    this.message = null;
    this.layoutActive();
    if (key.name === "ctrl-c") this.quit();
    if (key.name === "click" && this.handleTabBarClick(key)) return;
    switch (this.mode) {
      case "search-input":
        this.handleSearchInputKey(key);
        return;
      case "open-input":
        this.handleOpenInputKey(key);
        return;
      case "picker":
        this.handlePickerKey(key);
        return;
      case "confirm-quit":
        if (key.name === "char" && (key.ch === "y" || key.ch === "Y")) this.quit();
        this.mode = "view";
        return;
      case "view":
        this.handleViewKey(key);
        return;
    }
  }

  /** A click on the tab bar switches tabs (closing the picker). */
  private handleTabBarClick(key: Key): boolean {
    if (this.mode !== "view" && this.mode !== "picker") return false;
    if (!this.showTabBar || key.y !== 1) return false;
    const col = (key.x ?? 0) - 1;
    const hit = this.tabBar().hits.find((h) => col >= h.start && col < h.end);
    if (hit) {
      this.switchTab(hit.tab);
      this.mode = "view";
      this.picker = null;
    }
    return true;
  }

  /** 0-based content-area row under a click, or null outside the content area. */
  private contentRowAt(key: Key): number | null {
    const row = (key.y ?? 0) - 1 - (this.showTabBar ? 1 : 0);
    return row >= 0 && row < this.viewRows ? row : null;
  }

  private handleViewKey(key: Key): void {
    const tab = this.tab;
    const page = this.viewRows;
    const half = Math.max(1, Math.floor(page / 2));
    if (key.name === "char") {
      const ch = key.ch!;
      if (ch >= "1" && ch <= "9") {
        this.switchTab(Number(ch) - 1);
        return;
      }
      switch (ch) {
        case "q":
          this.closeTab();
          return;
        case "x":
          this.mode = "confirm-quit";
          return;
        case "j":
          tab.scrollTo(tab.offset + 1);
          return;
        case "k":
          tab.scrollTo(tab.offset - 1);
          return;
        case "d":
          tab.scrollTo(tab.offset + half);
          return;
        case "u":
          tab.scrollTo(tab.offset - half);
          return;
        case "f":
        case " ":
          tab.scrollTo(tab.offset + page);
          return;
        case "b":
          tab.scrollTo(tab.offset - page);
          return;
        case "g":
          tab.scrollTo(0);
          return;
        case "G":
          tab.scrollTo(tab.maxOffset);
          return;
        case "/":
        case "?":
          this.mode = "search-input";
          this.input = "";
          this.searchDir = ch === "/" ? 1 : -1;
          this.history.reset();
          return;
        case "n":
          this.message = tab.gotoMatch(+1); // continues in the search's direction
          return;
        case "N":
          this.message = tab.gotoMatch(-1);
          return;
        case "[":
          this.switchTab((this.active - 1 + this.tabs.length) % this.tabs.length);
          return;
        case "]":
          this.switchTab((this.active + 1) % this.tabs.length);
          return;
        case "o":
          this.mode = "open-input";
          this.input = "";
          this.candidates = [];
          return;
        case "O":
          this.openPicker(dirname(tab.absPath));
          return;
        case "t":
          this.wrapTables = !this.wrapTables; // tabs re-render lazily, on next layout
          this.message = this.wrapTables ? "Tables: wrapped" : "Tables: one line per row";
          return;
        case "m":
          this.mouse = !this.mouse;
          setMouse(this.mouse);
          this.message = this.mouse ? "Mouse on" : "Mouse off (text selection enabled)";
          return;
        default:
          return;
      }
    }
    switch (key.name) {
      case "down":
        tab.scrollTo(tab.offset + 1);
        break;
      case "up":
        tab.scrollTo(tab.offset - 1);
        break;
      case "wheel-down":
        tab.scrollTo(tab.offset + WHEEL_LINES);
        break;
      case "wheel-up":
        tab.scrollTo(tab.offset - WHEEL_LINES);
        break;
      case "pagedown":
        tab.scrollTo(tab.offset + page);
        break;
      case "pageup":
        tab.scrollTo(tab.offset - page);
        break;
      case "home":
        tab.scrollTo(0);
        break;
      case "end":
        tab.scrollTo(tab.maxOffset);
        break;
      case "tab":
        this.message = tab.selectLink(1);
        break;
      case "backtab":
        this.message = tab.selectLink(-1);
        break;
      case "enter":
        if (tab.selectedLink) this.openLink(tab.selectedLink.href);
        break;
      case "escape":
        tab.clearSearch();
        tab.selectedLink = null;
        break;
      case "click": {
        const row = this.contentRowAt(key);
        const line = row === null ? undefined : tab.lines[tab.offset + row];
        const link = line ? linkAtColumn(line, (key.x ?? 0) - 1) : null;
        if (link) this.openLink(link.href);
        break;
      }
    }
  }

  private handleSearchInputKey(key: Key): void {
    if (key.name === "backspace" && this.input === "") {
      this.mode = "view";
      return;
    }
    const edited = editInput(this.input, key);
    if (edited !== null) {
      this.history.touch();
      this.input = edited;
      return;
    }
    switch (key.name) {
      case "up": {
        const recalled = this.history.back(this.input);
        if (recalled !== null) this.input = recalled;
        break;
      }
      case "down": {
        const recalled = this.history.forward();
        if (recalled !== null) this.input = recalled;
        break;
      }
      case "escape":
        this.mode = "view";
        this.history.reset();
        break;
      case "enter":
        this.mode = "view";
        this.history.push(this.input);
        this.message = this.tab.commitSearch(this.input, this.searchDir);
        break;
    }
  }

  private handleOpenInputKey(key: Key): void {
    if (key.name === "backspace" && this.input === "") {
      this.mode = "view";
      return;
    }
    const edited = editInput(this.input, key);
    if (edited !== null) {
      this.input = edited;
      this.candidates = [];
      return;
    }
    const baseDir = dirname(this.tab.absPath);
    switch (key.name) {
      case "tab": {
        const { completed, candidates } = completePath(this.input, baseDir);
        this.input = completed;
        this.candidates = candidates;
        break;
      }
      case "escape":
        this.mode = "view";
        break;
      case "enter": {
        this.mode = "view";
        if (!this.input) break;
        const target = resolve(baseDir, expandTilde(this.input));
        if (isDirectory(target)) this.openPicker(target);
        else this.message = this.openFile(target);
        break;
      }
    }
  }

  // --- file picker ---

  /** Show the picker for `dir`, preselecting the entry named `select`. */
  private openPicker(dir: string, select?: string): void {
    let entries: DirEntry[];
    try {
      entries = listDir(dir);
    } catch (err) {
      this.message = `cannot list ${displayPath(dir)}: ${err instanceof Error ? err.message : err}`;
      return;
    }
    if (dirname(dir) !== dir) entries.unshift({ name: "..", isDir: true });
    const selected = Math.max(0, select ? entries.findIndex((e) => e.name === select) : 0);
    this.picker = { dir, entries, selected, top: 0, filter: "", filtering: false };
    this.mode = "picker";
  }

  private pickerEntries(p: Picker): DirEntry[] {
    if (!p.filter) return p.entries;
    const needle = p.filter.toLowerCase();
    return p.entries.filter((e) => e.name !== ".." && e.name.toLowerCase().includes(needle));
  }

  private get pickerListRows(): number {
    return Math.max(1, this.viewRows - 1); // first row is the folder header
  }

  private activatePickerEntry(entry: DirEntry | undefined): void {
    const p = this.picker;
    if (!p || !entry) return;
    const path = resolve(p.dir, entry.name);
    if (entry.name === "..") {
      this.openPicker(path, basename(p.dir));
    } else if (entry.isDir) {
      this.openPicker(path);
    } else {
      this.mode = "view";
      this.picker = null;
      this.message = this.openFile(path);
    }
  }

  private handlePickerKey(key: Key): void {
    const p = this.picker!;
    const entries = this.pickerEntries(p);
    const move = (to: number) => {
      p.selected = Math.max(0, Math.min(entries.length - 1, to));
    };
    const close = () => {
      this.mode = "view";
      this.picker = null;
    };

    if (p.filtering) {
      if (key.name === "backspace" && p.filter === "") {
        p.filtering = false;
        return;
      }
      const edited = editInput(p.filter, key);
      if (edited !== null) {
        p.filter = edited;
        p.selected = 0;
        p.top = 0;
        return;
      }
      if (key.name === "escape") {
        p.filter = "";
        p.filtering = false;
        return;
      }
    } else if (key.name === "char") {
      switch (key.ch) {
        case "j":
          move(p.selected + 1);
          return;
        case "k":
          move(p.selected - 1);
          return;
        case "g":
          move(0);
          return;
        case "G":
          move(entries.length - 1);
          return;
        case "l":
          this.activatePickerEntry(entries[p.selected]);
          return;
        case "h":
          this.openPicker(resolve(p.dir, ".."), basename(p.dir));
          return;
        case "/":
          p.filtering = true;
          return;
        case "q":
          close();
          return;
        default:
          return;
      }
    }

    switch (key.name) {
      case "down":
      case "wheel-down":
        move(p.selected + 1);
        break;
      case "up":
      case "wheel-up":
        move(p.selected - 1);
        break;
      case "pagedown":
        move(p.selected + this.pickerListRows);
        break;
      case "pageup":
        move(p.selected - this.pickerListRows);
        break;
      case "home":
        move(0);
        break;
      case "end":
        move(entries.length - 1);
        break;
      case "enter":
      case "right":
        this.activatePickerEntry(entries[p.selected]);
        break;
      case "left":
      case "backspace":
        if (!p.filtering) this.openPicker(resolve(p.dir, ".."), basename(p.dir));
        break;
      case "escape":
        close();
        break;
      case "click": {
        const row = this.contentRowAt(key);
        if (row === null || row === 0) break; // header row
        const index = p.top + row - 1;
        if (index < entries.length) {
          p.selected = index;
          this.activatePickerEntry(entries[index]);
        }
        break;
      }
    }
  }

  private pickerRows(): string[] {
    const p = this.picker!;
    const entries = this.pickerEntries(p);
    const listRows = this.pickerListRows;
    if (p.selected < p.top) p.top = p.selected;
    if (p.selected >= p.top + listRows) p.top = p.selected - listRows + 1;
    const header = sanitizeText(`Open a file in ${displayPath(p.dir)}/`);
    const rows = [
      paintSpans([{ text: truncateToWidth(header, this.cols, "…"), style: { bold: true } }]),
    ];
    for (let i = 0; i < Math.min(listRows, this.viewRows - 1); i++) {
      const entry = entries[p.top + i];
      if (!entry) {
        rows.push(i === 0 ? paintSpans([{ text: "  (no matches)", style: { dim: true } }]) : "");
        continue;
      }
      const name = sanitizeText(entry.name) + (entry.isDir ? "/" : "");
      const text = truncateToWidth(`  ${name}`, this.cols, "…");
      const style: Span["style"] = {
        bold: entry.isDir,
        inverse: p.top + i === p.selected,
      };
      rows.push(paintSpans([{ text, style }]));
    }
    return rows;
  }

  // --- output ---

  private quit(): never {
    leaveScreen();
    process.exit(0);
  }

  private paint(): void {
    const tab = this.layoutActive();
    const rows: string[] = [];
    if (this.showTabBar) rows.push(paintSpans(this.tabBar().spans));
    if (this.mode === "picker" && this.picker) {
      rows.push(...this.pickerRows());
    } else {
      for (let i = 0; i < this.viewRows; i++) {
        const index = tab.offset + i;
        const line = tab.lines[index];
        if (!line) {
          rows.push("");
          continue;
        }
        const ranges = tab.highlights(index);
        const spans = ranges.length > 0 ? applyHighlights(line, ranges) : line.spans;
        rows.push(paintSpans(truncateSpansToWidth(spans, this.cols)));
      }
    }
    while (rows.length < this.rows - 1) rows.push("");
    rows.push(this.statusBar());
    paintFrame(rows);
  }

  private statusBar(): string {
    const tab = this.tab;
    let text: string;
    if (this.mode === "search-input") {
      text = `${this.searchDir === 1 ? "/" : "?"}${this.input}▌`;
    } else if (this.mode === "open-input") {
      const more = this.candidates.length > 0 ? `   ${this.candidates.join("  ")}` : "";
      text = `Open: ${this.input}▌${more}`;
    } else if (this.mode === "confirm-quit") {
      const n = this.tabs.length;
      text = ` Quit mdview${n > 1 ? ` and close all ${n} tabs` : ""}? (y/n)`;
    } else if (this.message) {
      text = ` ${this.message}`;
    } else if (this.mode === "picker") {
      text = this.picker?.filtering
        ? `Filter: ${this.picker.filter}▌`
        : " j/k move · Enter open · h parent · / filter · Esc cancel";
    } else {
      const total = tab.lines.length;
      const pct =
        total === 0
          ? "(empty)"
          : `${Math.min(100, Math.round(((tab.offset + this.viewRows) / total) * 100))}%`;
      const searchInfo =
        tab.query && tab.matches.length > 0
          ? `  match ${tab.current + 1}/${tab.matches.length} (n/N)`
          : "";
      const hint = this.showTabBar
        ? "[ ] tabs · / search · o open · q close"
        : "j/k scroll · / search · o open · q quit";
      const suffix = `  ${pct}${searchInfo}  ·  ${hint}`;
      const prefix = this.showTabBar ? `[${this.active + 1}/${this.tabs.length}] ` : "";
      // Keep the tail of a filename that would crowd out the status info.
      const nameBudget = Math.max(1, this.cols - displayWidth(prefix + suffix) - 1);
      let name = tab.name;
      if (displayWidth(name) > nameBudget) {
        const tail = graphemes(name);
        while (tail.length > 1 && displayWidth(`…${tail.join("")}`) > nameBudget) tail.shift();
        name = `…${tail.join("")}`;
      }
      text = ` ${prefix}${name}${suffix}`;
    }
    // The status bar is a single row: newlines (which sanitizeText keeps as
    // the wrapper's hard-break marker) would corrupt the frame.
    const truncated = truncateToWidth(sanitizeText(text).replace(/\n/g, " "), this.cols);
    const padding = " ".repeat(Math.max(0, this.cols - displayWidth(truncated)));
    return `\x1b[7m${truncated}${padding}\x1b[0m`;
  }
}
