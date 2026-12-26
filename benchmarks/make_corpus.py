#!/usr/bin/env python3
"""Create the test files for bench.py in benchmarks/corpus.

Uses only the Python standard library. Every file is driven by a fixed
seed, so running this script twice produces identical files.
"""

from __future__ import annotations

import random
import shutil
from pathlib import Path

BENCH = Path(__file__).resolve().parent
CORPUS = BENCH / "corpus"
KITCHEN_SINK = BENCH.parent / "app" / "render" / "fixtures" / "kitchen-sink.md"

# Fixed seeds (do not derive these from time, paths, or environment).
SEED_MIXED_1M = 0x4D445631
SEED_MIXED_10M = 0x4D445631 + 10
SEED_TABLES = 0x5441424C
SEED_CJK = 0x434A4B31


WORDS = [
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel",
    "indigo", "juliet", "kilo", "lima", "mango", "nectar", "olive", "papaya",
    "quartz", "river", "sierra", "tango", "umber", "violet", "willow", "xenon",
    "yellow", "zephyr", "cascade", "lantern", "meadow", "harbor",
]

CJK_POOL = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏閏餘成歲律呂調陽雲騰致雨露結為霜金生麗水玉出崑岡"
KANA_POOL = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん"
HANGUL_POOL = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"

EMOJI = [
    "👩🏽‍💻", "👨‍👩‍👧‍👦", "🧑🏿‍🤝‍🧑🏻", "👩🏻‍❤️‍💋‍👨🏼",
    "🏳️‍🌈", "🏴‍☠️", "👨🏽‍🚀", "🤷🏾‍♀️", "🧚🏿‍♂️", "👩🏼‍⚖️",
]
FLAGS = ["🇺🇸", "🇯🇵", "🇬🇧", "🇫🇷", "🇩🇪", "🇧🇷", "🇨🇳", "🇰🇷", "🇮🇳", "🇿🇦"]
COMBINING = ["e\u0301", "a\u0308\u0304", "o\u0302\u0323", "n\u0303", "s\u0307", "A\u030a", "i\u0301\u0323"]


def sentence(rng: random.Random, n: int = 10) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(n))


def mixed_section(rng: random.Random, index: int) -> str:
    kind = index % 7
    if kind == 0:
        return f"## Section {index}: {sentence(rng, 3).title()}\n\n"
    if kind == 1:
        return (
            f"Paragraph {index} with **{sentence(rng, 2)}**, *{rng.choice(WORDS)}*, "
            f"`{rng.choice(WORDS)}_{index}` and a [link {index}](https://example.com/{index}). "
            f"{sentence(rng, 18)}.\n\n"
        )
    if kind == 2:
        return (
            f"- bullet {index} {sentence(rng, 4)}\n"
            f"  - nested {rng.choice(WORDS)} **bold** `code`\n"
            f"  - nested two {sentence(rng, 3)}\n"
            f"- second {sentence(rng, 5)}\n\n"
        )
    if kind == 3:
        return (
            f"> Quote {index}: {sentence(rng, 12)}\n"
            f"> > Deeper {sentence(rng, 8)} with *emphasis*.\n\n"
        )
    if kind == 4:
        lang = rng.choice(["ts", "python", "sh", "json", "rust"])
        return (
            f"```{lang}\n"
            f"// example {index} {rng.choice(WORDS)}\n"
            f"function f_{index}(x) {{ return x + {index}; }} // {sentence(rng, 5)}\n"
            f"const value = \"{rng.choice(WORDS)}_{index}\";\n"
            f"```\n\n"
        )
    if kind == 5:
        return (
            f"| Name | Value | Notes |\n"
            f"|:-----|------:|:------|\n"
            f"| {rng.choice(WORDS)} | {rng.randrange(10000)} | {sentence(rng, 6)} |\n"
            f"| **{rng.choice(WORDS)}** | {rng.randrange(10000)} | `{rng.choice(WORDS)}` {sentence(rng, 4)} |\n\n"
        )
    return (
        f"### Sub {index}\n\n"
        f"1. ordered {sentence(rng, 4)}\n"
        f"2. ordered {sentence(rng, 3)} — {rng.choice(EMOJI)} {rng.choice(FLAGS)}\n\n"
        f"---\n\n"
    )


def make_mixed(seed: int, target: int) -> bytes:
    rng = random.Random(seed)
    parts: list[str] = ["# Generated mixed Markdown\n\n"]
    size = len(parts[0].encode("utf-8"))
    i = 0
    while size < target:
        chunk = mixed_section(rng, i)
        parts.append(chunk)
        size += len(chunk.encode("utf-8"))
        i += 1
    text = "".join(parts)
    data = text.encode("utf-8")
    if len(data) > target:
        cut = data.rfind(b"\n", 0, target + 1)
        if cut < target // 2:
            cut = target
        data = data[: cut + 1]
    return data


def table_cell(rng: random.Random, wide: bool, row: int, col: int) -> str:
    if row == 0:
        return f"{'Wide' if wide else 'Narrow'} header {col}"
    if wide and (row + col) % 5 == 0:
        return "**" + sentence(rng, 5) + "** with `code`"
    if (row + col) % 7 == 0:
        return "[" + sentence(rng, 2) + "](https://example.com/tbl)"
    if col == 0:
        return f"row-{row}"
    return sentence(rng, rng.choice([2, 4, 7]) if wide else rng.choice([1, 2]))


def make_tables(seed: int, target: int) -> bytes:
    rng = random.Random(seed)
    parts: list[str] = ["# Generated tables: narrow and wide\n\n"]
    size = len(parts[0].encode("utf-8"))
    t = 0
    while size < target:
        wide = t % 2 == 1
        ncols = 7 if wide else 2
        nrows = 8 if wide else 14
        aligns = [rng.choice(["---", ":---", "---:", ":---:"]) for _ in range(ncols)]
        lines = [f"## Table {t} ({'wide' if wide else 'narrow'}, {ncols} columns)\n\n"]
        header = "| " + " | ".join(table_cell(rng, wide, 0, c) for c in range(ncols)) + " |"
        sep = "|" + "|".join(aligns) + "|"
        lines.append(header + "\n")
        lines.append(sep + "\n")
        for r in range(1, nrows + 1):
            cells = " | ".join(table_cell(rng, wide, r, c) for c in range(ncols))
            lines.append(f"| {cells} |\n")
        lines.append("\n")
        chunk = "".join(lines)
        parts.append(chunk)
        size += len(chunk.encode("utf-8"))
        t += 1
    data = "".join(parts).encode("utf-8")
    if len(data) > target:
        cut = data.rfind(b"\n", 0, target + 1)
        if cut < target // 2:
            cut = target
        data = data[: cut + 1]
    return data


def cjk_chunk(rng: random.Random) -> str:
    cjk = "".join(rng.choice(CJK_POOL) for _ in range(rng.randrange(4, 18)))
    kana = "".join(rng.choice(KANA_POOL) for _ in range(rng.randrange(2, 10)))
    hangul = "".join(rng.choice(HANGUL_POOL) for _ in range(rng.randrange(2, 8)))
    emoji = "".join(rng.choice(EMOJI) for _ in range(rng.randrange(1, 4)))
    flags = " ".join(rng.choice(FLAGS) for _ in range(rng.randrange(1, 4)))
    comb = " ".join(rng.choice(COMBINING) for _ in range(rng.randrange(2, 5)))
    return f"{cjk}{kana} {hangul} {emoji} {flags} {comb}"


def make_cjk_emoji(seed: int, target: int) -> bytes:
    rng = random.Random(seed)
    parts: list[str] = ["# CJK, emoji, flags and combining marks\n\n"]
    size = len(parts[0].encode("utf-8"))
    i = 0
    while size < target:
        if i % 5 == 0:
            chunk = f"## 見出し {i} {rng.choice(EMOJI)} {rng.choice(FLAGS)}\n\n"
        elif i % 5 == 1:
            chunk = f"{cjk_chunk(rng)} {cjk_chunk(rng)}\n\n"
        elif i % 5 == 2:
            chunk = f"- 項目 {i}: {cjk_chunk(rng)}\n- 항목 {i}: {cjk_chunk(rng)}\n\n"
        elif i % 5 == 3:
            chunk = (
                f"> 引用 {i}: {cjk_chunk(rng)}\n"
                f"> {cjk_chunk(rng)}\n\n"
            )
        else:
            chunk = (
                f"| 列A | 列B | 列C |\n"
                f"|:---|:---:|---:|\n"
                f"| {cjk_chunk(rng)} | **{cjk_chunk(rng)}** | {cjk_chunk(rng)} |\n\n"
            )
        parts.append(chunk)
        size += len(chunk.encode("utf-8"))
        i += 1
    data = "".join(parts).encode("utf-8")
    if len(data) > target:
        cut = data.rfind(b"\n", 0, target + 1)
        if cut < target // 2:
            cut = target
        # Never cut inside a UTF-8 sequence: back up to a newline is safe, and
        # if no newline was found, decode with errors='ignore' before slicing.
        if cut >= target // 2:
            data = data[: cut + 1]
        else:
            text = data.decode("utf-8")[:target]
            data = text.encode("utf-8")
    return data


def main() -> None:
    if CORPUS.exists():
        shutil.rmtree(CORPUS)
    CORPUS.mkdir(parents=True)
    files = {
        "kitchen-sink.md": KITCHEN_SINK.read_bytes(),
        "mixed-1mb.md": make_mixed(SEED_MIXED_1M, 1024 * 1024),
        "mixed-10mb.md": make_mixed(SEED_MIXED_10M, 10 * 1024 * 1024),
        "tables-1mb.md": make_tables(SEED_TABLES, 1024 * 1024),
        "cjk-emoji-1mb.md": make_cjk_emoji(SEED_CJK, 1024 * 1024),
    }
    for name, data in files.items():
        (CORPUS / name).write_bytes(data)
        print(f"{len(data):>9}  {name}")


if __name__ == "__main__":
    main()
