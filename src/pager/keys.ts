export interface Key {
  name:
    | "up"
    | "down"
    | "left"
    | "right"
    | "pageup"
    | "pagedown"
    | "home"
    | "end"
    | "enter"
    | "backspace"
    | "escape"
    | "ctrl-c"
    | "ctrl-u"
    | "tab"
    | "backtab"
    | "wheel-up"
    | "wheel-down"
    | "click"
    | "char";
  ch?: string;
  /** 1-based terminal column/row of a click. */
  x?: number;
  y?: number;
}

const ESC_SEQUENCES: Record<string, Key["name"]> = {
  "[A": "up",
  "[B": "down",
  "[C": "right",
  "[D": "left",
  "[H": "home",
  "[F": "end",
  "[1~": "home",
  "[4~": "end",
  "[5~": "pageup",
  "[6~": "pagedown",
  "[7~": "home",
  "[8~": "end",
  "[Z": "backtab",
  OA: "up",
  OB: "down",
  OC: "right",
  OD: "left",
  OH: "home",
  OF: "end",
};

const SGR_MOUSE = /^\[<(\d+);(\d+);(\d+)([Mm])$/; // after the leading ESC
const MOUSE_MODIFIERS = 4 | 8 | 16; // shift, meta, ctrl

/**
 * Map a complete SGR mouse report ("\x1b[<b;x;yM") to a key: wheel up/down,
 * or a left-button press as a click. Releases ("m"), motion, and other
 * buttons are not used and yield null.
 */
function decodeMouse(seq: string): Key | null {
  const m = SGR_MOUSE.exec(seq.slice(1));
  if (!m) return null;
  const button = Number(m[1]) & ~MOUSE_MODIFIERS;
  if (button === 64) return { name: "wheel-up" };
  if (button === 65) return { name: "wheel-down" };
  if (button === 0 && m[4] === "M") return { name: "click", x: Number(m[2]), y: Number(m[3]) };
  return null;
}

// The start of a sequence that a terminal sends and nobody types in one go
// (after the leading ESC): cursor and editing keys, or a mouse report. The
// last two may still be unfinished.
const TERMINAL_SEQUENCE = /^(?:O[A-DFH]|\[(?:[A-DFHZ]|<[\d;]*(?:[Mm]|$)|\d[\d;]*(?:[A-Z~]|$)))/;

/**
 * Stateful decoder of raw stdin chunks into key events. An escape sequence
 * split across reads (lone "\x1b", "\x1b[", unfinished CSI — common over
 * slow connections) is buffered until the next chunk completes it; the owner
 * should call flush() after a short delay so a genuine lone Escape press
 * still registers (the same timing trick vim/less use). A sequence whose
 * rest arrives only after that is still recognized. Unrecognized complete
 * sequences are dropped.
 */
export class KeyDecoder {
  private pending = "";
  // What the last flush() gave up waiting on, until the next chunk shows
  // whether it was the start of a sequence.
  private late = "";
  // stream:true buffers a multi-byte UTF-8 character split across reads
  // instead of emitting replacement characters for each half.
  private readonly utf8 = new TextDecoder("utf-8");

  get hasPending(): boolean {
    return this.pending !== "";
  }

  decode(buf: Buffer | string): Key[] {
    const text = typeof buf === "string" ? buf : this.utf8.decode(buf, { stream: true });
    let s = this.pending + text;
    if (this.late && text) {
      const joined = this.late + text;
      if (TERMINAL_SEQUENCE.test(joined.slice(1))) s = joined;
      this.late = "";
    }
    this.pending = "";
    const keys: Key[] = [];
    let i = 0;
    while (i < s.length) {
      const c = s[i]!;
      if (c === "\x1b") {
        // Try to match a known escape sequence (longest first: 3 then 2 chars).
        const rest = s.slice(i + 1, i + 4);
        const match = Object.keys(ESC_SEQUENCES).find((seq) => rest.startsWith(seq));
        if (match) {
          keys.push({ name: ESC_SEQUENCES[match]! });
          i += 1 + match.length;
        } else if (rest.startsWith("[") || rest.startsWith("O")) {
          // CSI/SS3: skip to the final byte (0x40-0x7e); if the chunk ends
          // first, the sequence may be split across reads — buffer it.
          let j = i + 2;
          while (j < s.length && !/[@-~]/.test(s[j]!)) j++;
          if (j >= s.length) {
            this.pending = s.slice(i);
            break;
          }
          const mouse = decodeMouse(s.slice(i, j + 1));
          if (mouse) keys.push(mouse);
          i = j + 1;
        } else if (i + 1 >= s.length) {
          // Lone ESC at the end of the chunk: might be a split sequence.
          this.pending = s.slice(i);
          break;
        } else {
          keys.push({ name: "escape" });
          i += 1;
        }
        continue;
      }
      i += 1;
      if (c === "\r" || c === "\n") keys.push({ name: "enter" });
      else if (c === "\t") keys.push({ name: "tab" });
      else if (c === "\x7f" || c === "\b") keys.push({ name: "backspace" });
      else if (c === "\x03") keys.push({ name: "ctrl-c" });
      else if (c === "\x15") keys.push({ name: "ctrl-u" });
      else if (c >= " ") {
        // Whole code point, so a supplementary character (surrogate pair in
        // UTF-16) is one key, not two half-key fragments.
        const ch = String.fromCodePoint(s.codePointAt(i - 1)!);
        keys.push({ name: "char", ch });
        i += ch.length - 1;
      }
      // other control chars: ignore
    }
    return keys;
  }

  /**
   * Stop waiting for the rest of what is buffered: a lone ESC becomes an
   * Escape key. Anything longer is the start of a split sequence and yields
   * no keys: read as typed text, half a mouse report would switch tabs.
   */
  flush(): Key[] {
    this.utf8.decode(); // reset streaming state; dangling partial bytes are dropped
    if (!this.pending) return [];
    this.late = this.pending;
    this.pending = "";
    return this.late.length === 1 ? [{ name: "escape" }] : [];
  }
}

/** One-shot decode of a complete input (decode + flush on a fresh decoder). */
export function decodeKeys(buf: Buffer | string): Key[] {
  const decoder = new KeyDecoder();
  return [...decoder.decode(buf), ...decoder.flush()];
}
