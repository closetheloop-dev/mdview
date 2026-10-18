import { describe, expect, test } from "bun:test";
import { decodeKeys, KeyDecoder } from "../src/pager/keys";

describe("decodeKeys", () => {
  test("printable chars", () => {
    expect(decodeKeys("jq/")).toEqual([
      { name: "char", ch: "j" },
      { name: "char", ch: "q" },
      { name: "char", ch: "/" },
    ]);
  });

  test("arrow keys", () => {
    expect(decodeKeys("\x1b[A\x1b[B")).toEqual([{ name: "up" }, { name: "down" }]);
  });

  // Split sequences require state across reads, so these use a KeyDecoder
  // instance (the pager's usage); one-shot decodeKeys flushes at the end,
  // which is why a lone "\x1b" decodes as Escape in the test below.
  test("arrow key split across input chunks is decoded once complete", () => {
    const decoder = new KeyDecoder();
    const keys = [decoder.decode("\x1b"), decoder.decode("[A")].flat();
    expect(keys).toEqual([{ name: "up" }]);
  });

  test("UTF-8 character split across input chunks is decoded once complete", () => {
    const decoder = new KeyDecoder();
    const encoded = Buffer.from("é");
    const keys = [
      decoder.decode(encoded.subarray(0, 1)),
      decoder.decode(encoded.subarray(1)),
    ].flat();

    expect(keys).toEqual([{ name: "char", ch: "é" }]);
  });

  test("supplementary Unicode character is emitted as one key", () => {
    const decoder = new KeyDecoder();
    expect(decoder.decode(Buffer.from("😀"))).toEqual([{ name: "char", ch: "😀" }]);
  });

  test("CSI split mid-sequence is decoded once complete", () => {
    const decoder = new KeyDecoder();
    const keys = [decoder.decode("\x1b["), decoder.decode("5~q")].flat();
    expect(keys).toEqual([{ name: "pageup" }, { name: "char", ch: "q" }]);
  });

  test("buffered lone escape flushes as an Escape key", () => {
    const decoder = new KeyDecoder();
    expect(decoder.decode("\x1b")).toEqual([]);
    expect(decoder.hasPending).toBe(true);
    expect(decoder.flush()).toEqual([{ name: "escape" }]);
    expect(decoder.hasPending).toBe(false);
  });

  test("page and home/end sequences", () => {
    expect(decodeKeys("\x1b[5~\x1b[6~\x1b[H\x1b[F")).toEqual([
      { name: "pageup" },
      { name: "pagedown" },
      { name: "home" },
      { name: "end" },
    ]);
  });

  test("application-mode cursor keys (SS3)", () => {
    expect(decodeKeys("\x1bOA")).toEqual([{ name: "up" }]);
  });

  test("bare escape", () => {
    expect(decodeKeys("\x1b")).toEqual([{ name: "escape" }]);
  });

  test("control keys", () => {
    expect(decodeKeys("\r\x7f\x03\x15")).toEqual([
      { name: "enter" },
      { name: "backspace" },
      { name: "ctrl-c" },
      { name: "ctrl-u" },
    ]);
  });

  test("mixed buffer: escape sequence followed by chars", () => {
    expect(decodeKeys("\x1b[Bnq")).toEqual([
      { name: "down" },
      { name: "char", ch: "n" },
      { name: "char", ch: "q" },
    ]);
  });

  test("unknown CSI sequence is skipped, following keys survive", () => {
    // \x1b[1;5C is ctrl-right — unmapped, must not corrupt the stream
    expect(decodeKeys("\x1b[1;5Cq")).toEqual([{ name: "char", ch: "q" }]);
  });

  test("SGR mouse wheel reports", () => {
    expect(decodeKeys("\x1b[<64;10;5M\x1b[<65;10;5M")).toEqual([
      { name: "wheel-up" },
      { name: "wheel-down" },
    ]);
  });

  test("wheel with modifier held still scrolls", () => {
    // 68 = shift + wheel-up, 81 = ctrl + wheel-down
    expect(decodeKeys("\x1b[<68;1;1M\x1b[<81;1;1M")).toEqual([
      { name: "wheel-up" },
      { name: "wheel-down" },
    ]);
  });

  test("wheel report split across input chunks is decoded once complete", () => {
    const decoder = new KeyDecoder();
    const keys = [
      decoder.decode("\x1b[<6"),
      decoder.decode("5;120;4"),
      decoder.decode("0M"),
    ].flat();
    expect(keys).toEqual([{ name: "wheel-down" }]);
  });

  test("left-button press is a click with 1-based coordinates", () => {
    expect(decodeKeys("\x1b[<0;12;3M")).toEqual([{ name: "click", x: 12, y: 3 }]);
  });

  test("click with a modifier held is still a click", () => {
    expect(decodeKeys("\x1b[<16;1;1M")).toEqual([{ name: "click", x: 1, y: 1 }]); // ctrl
  });

  test("releases, motion, and other buttons are dropped without stray keys", () => {
    // release, drag motion, middle press, right press
    expect(decodeKeys("\x1b[<0;5;5m\x1b[<32;6;5M\x1b[<1;5;5M\x1b[<2;5;5M")).toEqual([]);
  });

  test("tab and shift-tab", () => {
    expect(decodeKeys("\t\x1b[Z")).toEqual([{ name: "tab" }, { name: "backtab" }]);
  });

  test("wheel reports interleaved with typed keys", () => {
    expect(decodeKeys("j\x1b[<65;3;3Mq")).toEqual([
      { name: "char", ch: "j" },
      { name: "wheel-down" },
      { name: "char", ch: "q" },
    ]);
  });
});
