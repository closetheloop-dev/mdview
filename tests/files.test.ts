import { afterAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { completePath, displayPath, expandTilde, listDir, loadFile } from "../src/pager/files";

const dir = mkdtempSync(join(tmpdir(), "mdview-files-"));
for (const f of ["beta.md", "alpha.md", "alphabet.markdown", "notes.txt", ".hidden.md"]) {
  writeFileSync(join(dir, f), "# x\n");
}
mkdirSync(join(dir, "zdocs"));
mkdirSync(join(dir, "adir"));
writeFileSync(join(dir, "zdocs", "guide.md"), "# g\n");
symlinkSync(join(dir, "zdocs"), join(dir, "linked"));
symlinkSync(join(dir, "missing"), join(dir, "dangling.md"));
afterAll(() => rmSync(dir, { recursive: true, force: true }));

describe("loadFile", () => {
  test("a byte order mark does not hide a heading on the first line", () => {
    writeFileSync(join(dir, "zdocs", "bom.md"), "\uFEFF# Title\n");
    const loaded = loadFile(join(dir, "zdocs", "bom.md"));
    if ("error" in loaded) throw new Error(loaded.error);
    expect(loaded.tokens[0]).toMatchObject({ type: "heading", text: "Title" });
  });
});

describe("listDir", () => {
  test("folders first, then markdown files, each sorted; others and dotfiles skipped", () => {
    expect(listDir(dir)).toEqual([
      { name: "adir", isDir: true },
      { name: "linked", isDir: true },
      { name: "zdocs", isDir: true },
      { name: "alpha.md", isDir: false },
      { name: "alphabet.markdown", isDir: false },
      { name: "beta.md", isDir: false },
    ]);
  });

  test("dotfiles included on request", () => {
    expect(listDir(dir, true).map((e) => e.name)).toContain(".hidden.md");
  });
});

describe("completePath", () => {
  test("unique file match completes fully", () => {
    expect(completePath("be", dir)).toEqual({ completed: "beta.md", candidates: [] });
  });

  test("unique folder match gets a trailing slash", () => {
    expect(completePath("zd", dir)).toEqual({ completed: "zdocs/", candidates: [] });
  });

  test("ambiguous matches complete the shared prefix and list candidates", () => {
    const c = completePath("al", dir);
    expect(c.completed).toBe("alpha");
    expect(c.candidates).toEqual(["alpha.md", "alphabet.markdown"]);
  });

  test("completes inside subfolders", () => {
    expect(completePath("zdocs/g", dir).completed).toBe("zdocs/guide.md");
  });

  test("no match or unreadable folder leaves the input unchanged", () => {
    expect(completePath("nothing", dir)).toEqual({ completed: "nothing", candidates: [] });
    expect(completePath("nope/x", dir)).toEqual({ completed: "nope/x", candidates: [] });
  });

  test("dotfiles complete only when the prefix starts with a dot", () => {
    expect(completePath(".hid", dir).completed).toBe(".hidden.md");
  });
});

describe("displayPath", () => {
  test("relative inside the working directory, absolute outside it", () => {
    const cwd = process.cwd();
    expect(displayPath(cwd)).toBe(".");
    expect(displayPath(join(cwd, "docs", "a.md"))).toBe(join("docs", "a.md"));
    expect(displayPath("/elsewhere/a.md")).toBe("/elsewhere/a.md");
  });
});

describe("expandTilde", () => {
  test("expands ~ and ~/ only", () => {
    expect(expandTilde("~")).toBe(homedir());
    expect(expandTilde("~/a.md")).toBe(`${homedir()}/a.md`);
    expect(expandTilde("a~/b")).toBe("a~/b");
  });
});
