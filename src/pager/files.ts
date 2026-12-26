import {
  type FSWatcher,
  readdirSync,
  readFileSync,
  realpathSync,
  statSync,
  unwatchFile,
  watch,
  watchFile,
} from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, relative, resolve } from "node:path";
import { marked, type Token } from "marked";

const MARKDOWN_EXT = /\.(md|markdown|mdx)$/i;

export type LoadResult = { tokens: Token[]; source: string } | { error: string };

/** Parse markdown. A byte order mark would hide a heading on the first line. */
function parse(source: string): Token[] {
  return marked.lexer(source.replace(/^\uFEFF/, ""));
}

/** Read and parse a markdown file; read errors become a message, not a throw. */
export function loadFile(path: string): LoadResult {
  try {
    const source = readFileSync(path, "utf8");
    return { tokens: parse(source), source };
  } catch (err) {
    return { error: err instanceof Error ? err.message : String(err) };
  }
}

/** Canonical path for "is this file already open?" checks. */
export function realPath(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    return resolve(path);
  }
}

/** A path for display: relative to the working directory when inside it. */
export function displayPath(absPath: string): string {
  const rel = relative(process.cwd(), absPath);
  if (rel === "") return ".";
  return !rel.startsWith("..") && !isAbsolute(rel) ? rel : absPath;
}

/** Expand a leading "~" or "~/" to the home directory. */
export function expandTilde(path: string): string {
  if (path === "~") return homedir();
  if (path.startsWith("~/")) return `${homedir()}${path.slice(1)}`;
  return path;
}

function inode(path: string): number | null {
  try {
    return statSync(path).ino;
  } catch {
    return null;
  }
}

/**
 * Autoreload: watch the file's parent directory (event-driven, and
 * rename-proof against editors that save via write-temp-then-rename, unlike
 * watching the file's inode) and hand each re-parsed version to `onChange`.
 * Falls back to stat polling on filesystems without change events, and when
 * the directory itself is removed or replaced. Returns a function that stops
 * watching.
 */
export function watchForChanges(
  path: string,
  initialSource: string,
  onChange: (tokens: Token[]) => void,
): () => void {
  // Watch the file's REAL location: when `path` is a symlink, edits happen
  // in the target's directory, which may be somewhere else entirely.
  // Resolved once at startup; re-pointing the symlink itself afterwards is
  // not followed.
  const target = realPath(path);
  let lastSource = initialSource;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const reload = () => {
    timer = null;
    let source: string;
    try {
      source = readFileSync(target, "utf8");
    } catch {
      return; // mid-atomic-save or deleted; a later event retriggers
    }
    if (source === lastSource) return;
    lastSource = source;
    onChange(parse(source));
  };

  // Editors emit several events per save; coalesce them.
  const trigger = () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(reload, 50);
  };

  let watcher: FSWatcher | null = null;
  const poll = () => {
    watcher?.close();
    watcher = null;
    watchFile(target, { interval: 2000 }, trigger);
  };
  try {
    const dir = dirname(target);
    const folder = inode(dir);
    const name = basename(target);
    // Rename events can't be filtered by name: Bun's Linux directory watch
    // reports a rename only under the OLD name (observed on 1.3.14: mv
    // tmp -> file yields "rename tmp", never "rename file"), and macOS may
    // pass a null filename. Any rename in the directory triggers the
    // (debounced, content-compared) reload; exact-name filtering applies
    // only to "change" events.
    watcher = watch(dir, (event, filename) => {
      if (event === "rename" || filename === null || filename === name) trigger();
      // A watcher stays with a folder that was removed or renamed, and
      // doesn't see a new one in its place.
      if (watcher && inode(dir) !== folder) poll();
    });
  } catch {
    poll();
  }
  return () => {
    if (timer) clearTimeout(timer);
    if (watcher) watcher.close();
    else unwatchFile(target, trigger);
  };
}

/**
 * Resolve a link href from the document at `fromFile` to a local markdown
 * file path, or null when the link is not one (web/mailto URLs, in-page
 * "#anchors", non-markdown files). A "#fragment" is dropped: the file opens
 * at the top.
 */
export function resolveLink(href: string, fromFile: string): string | null {
  if (/^[a-z][a-z0-9+.-]*:/i.test(href)) return null; // has a URL scheme
  let path = href.split("#")[0]!;
  if (!path) return null;
  try {
    path = decodeURIComponent(path);
  } catch {
    // malformed %-escape: use it literally
  }
  if (!MARKDOWN_EXT.test(path)) return null;
  return resolve(dirname(fromFile), path);
}

export interface DirEntry {
  name: string;
  isDir: boolean;
}

/**
 * Folders and markdown files in `dir`, folders first, each group sorted by
 * name. Dotfiles are skipped unless `hidden`. Throws if `dir` is unreadable.
 */
export function listDir(dir: string, hidden = false): DirEntry[] {
  const entries: DirEntry[] = [];
  for (const ent of readdirSync(dir, { withFileTypes: true })) {
    if (!hidden && ent.name.startsWith(".")) continue;
    let isDir = ent.isDirectory();
    if (ent.isSymbolicLink()) {
      try {
        isDir = statSync(resolve(dir, ent.name)).isDirectory();
      } catch {
        continue; // dangling link
      }
    }
    if (isDir || MARKDOWN_EXT.test(ent.name)) entries.push({ name: ent.name, isDir });
  }
  return entries.sort((a, b) =>
    a.isDir !== b.isDir ? (a.isDir ? -1 : 1) : a.name.localeCompare(b.name),
  );
}

export interface Completion {
  /** The input extended as far as all candidates agree. */
  completed: string;
  /** Candidate names (folders with a trailing "/") when ambiguous, else []. */
  candidates: string[];
}

/**
 * Shell-style completion of a typed path, relative to `baseDir`, over
 * folders and markdown files. A unique folder match gets a trailing "/".
 */
export function completePath(input: string, baseDir: string): Completion {
  const slash = input.lastIndexOf("/");
  const dirPart = input.slice(0, slash + 1); // "" or ends with "/"
  const prefix = input.slice(slash + 1);
  let entries: DirEntry[];
  try {
    entries = listDir(resolve(baseDir, expandTilde(dirPart || ".")), prefix.startsWith("."));
  } catch {
    return { completed: input, candidates: [] };
  }
  const hits = entries.filter((e) => e.name.startsWith(prefix));
  if (hits.length === 0) return { completed: input, candidates: [] };
  if (hits.length === 1) {
    const hit = hits[0]!;
    return { completed: dirPart + hit.name + (hit.isDir ? "/" : ""), candidates: [] };
  }
  let common = hits[0]!.name;
  for (const hit of hits) {
    while (!hit.name.startsWith(common)) common = common.slice(0, -1);
  }
  return {
    completed: dirPart + (common.length > prefix.length ? common : prefix),
    candidates: hits.map((h) => h.name + (h.isDir ? "/" : "")),
  };
}

/** Whether `path` is an existing directory. */
export function isDirectory(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}
