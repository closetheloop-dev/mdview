#!/usr/bin/env python3
"""Benchmark any number of mdview binaries.

Standard library only (Python 3).  Measurements are intentionally serial:
one process at a time, stdout for non-interactive runs goes to a regular
file, and every measured process is started through the tiny C launcher
(launch.c -> launch) so its wait4 rusage comes from a small parent rather
than inheriting Python's peak RSS across fork/exec.

Usage:
    python3 make_corpus.py     # once: creates the test files
    python3 bench.py --label run1 REFERENCE BINARY [BINARY ...]
    python3 bench.py --self-test

The first binary is the reference: the summary says how many times faster
or smaller the last one is.  Any others are listed too.  Results are written to
results/<date>-<label>/results.json and results.md next to this script.
Needs a C compiler once, to build the launcher: `cc`, or the one named by the
environment variable CC.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import fcntl
import hashlib
import json
import math
import os
import platform
import random
import select
import signal
import socket
import statistics
import struct
import subprocess
import sys
import termios
import time
import zlib
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
TMP = BENCH / "tmp"
CORPUS = BENCH / "corpus"
KITCHEN_SINK = "corpus/kitchen-sink.md"
MIXED_1MB = "corpus/mixed-1mb.md"
MIXED_10MB = "corpus/mixed-10mb.md"
TABLES_1MB = "corpus/tables-1mb.md"
CJK_EMOJI_1MB = "corpus/cjk-emoji-1mb.md"
SEARCH_WORD = "charlie"

STDOUT_PATH = TMP / "bench.stdout"
STDERR_PATH = TMP / "bench.stderr"
STATS_PATH = TMP / "bench.stats"
PTY_STATS_PATH = TMP / "bench-pty.stats"

LAUNCH_SOURCE = BENCH / "launch.c"
LAUNCHER_PATH = BENCH / "launch"

# ---------------------------------------------------------------------------
# Small utilities


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def read_loadavg() -> dict[str, Any]:
    raw = Path("/proc/loadavg").read_text().strip()
    parts = raw.split()
    return {
        "raw": raw,
        "load1": float(parts[0]),
        "load5": float(parts[1]),
        "load15": float(parts[2]),
        "running": parts[3],
        "last_pid": parts[4],
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def quantile(sorted_vals: list[float], p: float) -> float | None:
    """Linear-interpolation quantile (same convention as numpy's default)."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def describe(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "median": None,
            "q25": None,
            "q75": None,
            "iqr": None,
            "min": None,
            "p95": None,
            "max": None,
            "mean": None,
        }
    s = sorted(float(v) for v in values)
    q25 = quantile(s, 0.25)
    q75 = quantile(s, 0.75)
    med = quantile(s, 0.5)
    return {
        "count": len(s),
        "median": med,
        "q25": q25,
        "q75": q75,
        "iqr": None if q25 is None or q75 is None else q75 - q25,
        "min": s[0],
        "p95": quantile(s, 0.95),
        "max": s[-1],
        "mean": statistics.fmean(s),
    }


def base_env() -> dict[str, str]:
    env = os.environ.copy()
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    env["TZ"] = "UTC"
    env.pop("NO_COLOR", None)
    return env


def pty_env() -> dict[str, str]:
    env = base_env()
    env["TERM"] = "xterm-256color"
    env["COLUMNS"] = "120"
    env["LINES"] = "40"
    return env


def noninteractive_env() -> dict[str, str]:
    env = base_env()
    env["COLUMNS"] = "80"
    return env


def signal_process(pid: int, sig: int) -> None:
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def kill_process(pid: int) -> None:
    signal_process(pid, signal.SIGKILL)


def wait4_with_timeout(pid: int, start_time: float, timeout: float) -> dict[str, Any]:
    """Wait for child pid, collecting rusage; terminate its group on timeout."""
    timed_out = False
    status: int | None = None
    ru: os.struct_rusage | None = None
    pidfd: int | None = None
    try:
        if hasattr(os, "pidfd_open"):
            try:
                pidfd = os.pidfd_open(pid)
            except OSError:
                pidfd = None
        deadline = time.monotonic() + timeout
        if pidfd is not None:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    readable, _, _ = select.select([pidfd], [], [], remaining)
                except InterruptedError:
                    continue
                if readable:
                    break
            if timed_out:
                # Ask the whole process group to terminate (the launcher
                # catches the signal, reaps its child and writes stats);
                # escalate to SIGKILL if the group does not exit promptly.
                signal_process(pid, signal.SIGTERM)
                grace = time.monotonic() + 0.5
                exited = False
                while time.monotonic() < grace:
                    remaining = max(0.0, grace - time.monotonic())
                    try:
                        readable, _, _ = select.select([pidfd], [], [], remaining)
                    except InterruptedError:
                        continue
                    if readable:
                        exited = True
                        break
                if not exited:
                    signal_process(pid, signal.SIGKILL)
        else:
            while True:
                wpid, st, rusage = os.wait4(pid, os.WNOHANG)
                if wpid == pid:
                    status, ru = st, rusage
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    signal_process(pid, signal.SIGTERM)
                    grace = time.monotonic() + 0.5
                    while time.monotonic() < grace:
                        wpid, st, rusage = os.wait4(pid, os.WNOHANG)
                        if wpid == pid:
                            status, ru = st, rusage
                            break
                        time.sleep(0.001)
                    if status is None:
                        signal_process(pid, signal.SIGKILL)
                    break
                time.sleep(0.0005)
        if status is None:
            while True:
                try:
                    _, status, ru = os.wait4(pid, 0)
                    break
                except InterruptedError:
                    continue
    finally:
        if pidfd is not None:
            try:
                os.close(pidfd)
            except OSError:
                pass
    end = time.monotonic()
    assert status is not None and ru is not None
    signal_num: int | None = None
    if os.WIFEXITED(status):
        exit_code: int | None = os.WEXITSTATUS(status)
    elif os.WIFSIGNALED(status):
        signal_num = os.WTERMSIG(status)
        exit_code = -signal_num
    else:
        exit_code = None
    return {
        "elapsed_s": end - start_time,
        "exit_code": exit_code,
        "signal": signal_num,
        "timed_out": timed_out,
        "cpu_user_s": float(ru.ru_utime),
        "cpu_sys_s": float(ru.ru_stime),
        "cpu_total_s": float(ru.ru_utime + ru.ru_stime),
        "peak_rss_kb": int(ru.ru_maxrss),
    }


def process_metrics(w: dict[str, Any]) -> dict[str, Any]:
    return {
        "process_wall_s": w["elapsed_s"],
        "cpu_user_s": w["cpu_user_s"],
        "cpu_sys_s": w["cpu_sys_s"],
        "cpu_total_s": w["cpu_total_s"],
        "peak_rss_kb": w["peak_rss_kb"],
        "exit_code": w["exit_code"],
        "signal": w["signal"],
        "timed_out": w["timed_out"],
    }


def parse_launcher_stats(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        text = path.read_text(encoding="ascii").strip()
        if not text:
            return None, "empty stats file"
        fields: dict[str, str] = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) != 2:
                return None, f"malformed stats line: {line!r}"
            fields[parts[0]] = parts[1]
        required = (
            "start_ns",
            "end_ns",
            "user_s",
            "sys_s",
            "maxrss_kb",
            "exit_code",
            "signal",
        )
        missing = [k for k in required if k not in fields]
        if missing:
            return None, f"stats missing fields {missing}: {text!r}"
        start_ns = int(fields["start_ns"])
        end_ns = int(fields["end_ns"])
        user_s = float(fields["user_s"])
        sys_s = float(fields["sys_s"])
        maxrss_kb = int(fields["maxrss_kb"])
        raw_exit_code = int(fields["exit_code"])
        signal_num = int(fields["signal"])
        exit_code = -signal_num if signal_num != 0 else raw_exit_code
        return (
            {
                "start_ns": start_ns,
                "end_ns": end_ns,
                "wall_s": max(0.0, (end_ns - start_ns) / 1_000_000_000.0),
                "cpu_user_s": user_s,
                "cpu_sys_s": sys_s,
                "cpu_total_s": user_s + sys_s,
                "peak_rss_kb": maxrss_kb,
                "exit_code": exit_code,
                "signal": signal_num if signal_num != 0 else None,
            },
            None,
        )
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def stats_process_metrics(
    stats: dict[str, Any], timed_out: bool
) -> dict[str, Any]:
    return {
        "process_wall_s": stats["wall_s"],
        "cpu_user_s": stats["cpu_user_s"],
        "cpu_sys_s": stats["cpu_sys_s"],
        "cpu_total_s": stats["cpu_total_s"],
        "peak_rss_kb": stats["peak_rss_kb"],
        "exit_code": stats["exit_code"],
        "signal": stats["signal"],
        "timed_out": timed_out,
    }


def compile_c(source: Path, target: Path, *flags: str) -> None:
    cmd = [os.environ.get("CC") or "cc", "-O2", *flags, str(source), "-o", str(target)]
    try:
        ok = subprocess.run(cmd).returncode == 0 and target.is_file()
    except FileNotFoundError:
        raise SystemExit(f"C compiler `{cmd[0]}` not found; install one or set CC") from None
    if not ok:
        raise SystemExit(f"failed to compile: {' '.join(cmd)}")


def ensure_launcher(path: Path | None = None) -> Path:
    target = (path or LAUNCHER_PATH).resolve()
    source = LAUNCH_SOURCE
    need_build = not target.is_file() or not os.access(target, os.X_OK)
    if not need_build and source.is_file():
        try:
            need_build = source.stat().st_mtime > target.stat().st_mtime
        except OSError:
            pass
    if not need_build:
        return target
    if not source.is_file():
        raise SystemExit(f"launcher not found: {target} (and source {source} is missing)")
    target.parent.mkdir(parents=True, exist_ok=True)
    print("building launcher", file=sys.stderr, flush=True)
    compile_c(source, target, "-static")
    return target


# ---------------------------------------------------------------------------
# Frame detection for pseudo-terminal output
#
# A frame is complete when every terminal row has been finished: a row is
# finished by ESC[K (erase to end of line), by a newline leaving the row, or
# by cursor movement after writing.  mdview paints a frame as ESC[H followed
# by all rows separated by CRLF, each ending in ESC[K, so this triggers at
# exactly the last byte of its single frame write.  Synchronized-update end
# (DEC private mode 2026 l) is also accepted as a frame end.


class FrameDetector:
    def __init__(self, rows: int, cols: int):
        self.rows = rows
        self.cols = cols
        self.row = 0
        self.col = 0
        self.touched: set[int] = set()
        self.finished: set[int] = set()
        self.state = "normal"
        self.csi = bytearray()
        self.osc_esc = False
        self.sync_end = False

    def _clamp_row(self, row: int) -> int:
        return max(0, min(self.rows - 1, row))

    def _clamp_col(self, col: int) -> int:
        return max(0, min(self.cols, col))

    def _finish_row(self, row: int) -> None:
        if 0 <= row < self.rows:
            self.touched.add(row)
            self.finished.add(row)

    def _move_row_to(self, new_row: int) -> None:
        new_row = self._clamp_row(new_row)
        if new_row != self.row:
            if self.row in self.touched:
                self.finished.add(self.row)
            self.row = new_row

    @staticmethod
    def _param_list(params: str) -> list[str]:
        return params.split(";") if params else []

    @staticmethod
    def _first_int(parts: list[str], default: int = 1) -> int:
        if not parts or parts[0] == "":
            return default
        try:
            return int(parts[0])
        except ValueError:
            return default

    def _handle_csi(self, final: int, params_b64: bytes) -> None:
        params = params_b64.decode("ascii", "ignore")
        ch = chr(final)
        private = params.startswith("?")
        plain = params[1:] if private else params
        parts = self._param_list(plain)

        if ch in ("h", "l"):
            if private and plain == "2026" and ch == "l":
                self.sync_end = True
            return
        if ch in ("H", "f"):
            if private:
                return
            row = self._first_int(parts[:1], 1) - 1
            col = self._first_int(parts[1:2], 1) - 1
            self._move_row_to(row)
            self.col = self._clamp_col(col)
            return
        if ch == "A":
            self._move_row_to(self.row - self._first_int(parts))
            return
        if ch == "B":
            self._move_row_to(self.row + self._first_int(parts))
            return
        if ch == "C":
            self.col = self._clamp_col(self.col + self._first_int(parts))
            return
        if ch == "D":
            self.col = self._clamp_col(self.col - self._first_int(parts))
            return
        if ch == "E":
            self._move_row_to(self.row + self._first_int(parts))
            self.col = 0
            return
        if ch == "F":
            self._move_row_to(self.row - self._first_int(parts))
            self.col = 0
            return
        if ch == "G":
            self.col = self._clamp_col(self._first_int(parts) - 1)
            return
        if ch == "d":
            self._move_row_to(self._first_int(parts) - 1)
            return
        if ch == "K":
            self._finish_row(self.row)
            return
        # Other CSI sequences (SGR m, private modes, erase display, etc.)
        # do not end a row.

    def _byte(self, b: int) -> None:
        if self.state == "normal":
            if b == 0x1B:
                self.state = "esc"
            elif b == 0x0D:  # CR
                self.col = 0
            elif b == 0x0A:  # LF
                self._finish_row(self.row)
                if self.row < self.rows - 1:
                    self.row += 1
                # At the bottom row LF scrolls; the cursor stays on bottom.
            elif b == 0x08:  # BS
                self.col = max(0, self.col - 1)
            elif b == 0x09:  # TAB
                self.col = min(self.cols, (self.col // 8 + 1) * 8)
            elif b < 0x20 or b == 0x7F:
                pass
            else:
                # Printable ASCII or UTF-8 byte.  Only row coverage matters.
                self.touched.add(self.row)
                if self.col < self.cols:
                    self.col += 1
        elif self.state == "esc":
            if b == 0x5B:  # '['
                self.state = "csi"
                self.csi.clear()
            elif b == 0x5D:  # ']'
                self.state = "osc"
                self.osc_esc = False
            elif b in (0x50, 0x58, 0x5E, 0x5F):  # P X ^ _
                self.state = "str"
                self.osc_esc = False
            else:
                self.state = "normal"
        elif self.state == "csi":
            if 0x40 <= b <= 0x7E:
                self._handle_csi(b, bytes(self.csi))
                self.state = "normal"
                self.csi.clear()
            else:
                if len(self.csi) < 256:
                    self.csi.append(b)
        elif self.state == "osc":
            if b == 0x07:  # BEL
                self.state = "normal"
                self.osc_esc = False
            elif self.osc_esc and b == 0x5C:  # ST = ESC \
                self.state = "normal"
                self.osc_esc = False
            elif b == 0x1B:
                self.osc_esc = True
            else:
                self.osc_esc = False
        elif self.state == "str":
            if self.osc_esc and b == 0x5C:
                self.state = "normal"
                self.osc_esc = False
            elif b == 0x1B:
                self.osc_esc = True
            else:
                self.osc_esc = False

    def feed(self, data: bytes) -> int | None:
        for i, b in enumerate(data):
            self._byte(b)
            if self.sync_end or len(self.finished) == self.rows:
                return i + 1
        return None


def set_winsize(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class PtyFrameSession:
    def __init__(
        self,
        binary: Path,
        args: list[str],
        cwd: Path,
        env: dict[str, str],
        rows: int,
        cols: int,
        launcher: Path,
        stats_path: Path,
    ):
        self.rows = rows
        self.cols = cols
        self.stats_path = stats_path
        self.target_stats: dict[str, Any] | None = None
        self.stats_error: str | None = None
        self.master, slave = os.openpty()
        set_winsize(slave, rows, cols)
        self.leftover = b""
        self.reaped: dict[str, Any] | None = None
        self.closed = False
        self.killed = False
        self.start_time = time.monotonic()
        try:
            stats_path.unlink()
        except FileNotFoundError:
            pass
        pid = os.fork()
        if pid == 0:
            try:
                os.close(self.master)
                os.setsid()
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
                os.dup2(slave, 0)
                os.dup2(slave, 1)
                os.dup2(slave, 2)
                if slave > 2:
                    os.close(slave)
                # Close unrelated inherited descriptors.
                max_fd = os.sysconf("SC_OPEN_MAX")
                if max_fd > 1024 * 1024:
                    max_fd = 1024 * 1024
                os.closerange(3, max_fd)
                os.chdir(str(cwd))
                argv = [str(launcher), str(stats_path), str(binary)] + list(args)
                os.execve(str(launcher), argv, env)
            except BaseException:
                os._exit(127)
        os.close(slave)
        os.set_blocking(self.master, False)
        self.pid = pid

    def kill(self) -> None:
        if not self.killed:
            kill_process(self.pid)
            self.killed = True

    def send_bytes(self, data: bytes, timeout: float = 5.0) -> None:
        view = memoryview(data)
        deadline = time.monotonic() + timeout
        while view:
            try:
                n = os.write(self.master, view)
                if n <= 0:
                    raise BrokenPipeError("pty write returned 0")
                view = view[n:]
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"timeout after {timeout:g}s writing to pty")
                select.select([], [self.master], [], remaining)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    raise BrokenPipeError("pty closed while sending input")
                raise

    def wait_frame(self, timeout: float) -> tuple[int, bool, str | None]:
        """Wait for a full frame; return (CLOCK_MONOTONIC ns timestamp, ok, err)."""
        det = FrameDetector(self.rows, self.cols)
        if self.leftover:
            pending = self.leftover
            self.leftover = b""
            consumed = det.feed(pending)
            if consumed is not None:
                self.leftover = pending[consumed:]
                return time.monotonic_ns(), True, None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return (
                    time.monotonic_ns(),
                    False,
                    f"timeout after {timeout:g}s waiting for full frame "
                    f"({len(det.finished)}/{self.rows} rows complete)",
                )
            try:
                readable, _, _ = select.select([self.master], [], [], remaining)
            except InterruptedError:
                continue
            except OSError as exc:
                return time.monotonic_ns(), False, f"select error: {exc}"
            if not readable:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno == errno.EIO:
                    return time.monotonic_ns(), False, "pty closed (EIO) before full frame"
                return time.monotonic_ns(), False, f"pty read error: {exc}"
            if not chunk:
                return time.monotonic_ns(), False, "pty EOF before full frame"
            now_ns = time.monotonic_ns()
            consumed = det.feed(chunk)
            if consumed is not None:
                self.leftover = chunk[consumed:]
                return now_ns, True, None

    def wait_exit(self, timeout: float) -> dict[str, Any]:
        if self.reaped is None:
            self.reaped = wait4_with_timeout(self.pid, self.start_time, timeout)
            self.target_stats, self.stats_error = parse_launcher_stats(
                self.stats_path
            )
            try:
                self.stats_path.unlink()
            except FileNotFoundError:
                pass
        return self.reaped

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                os.close(self.master)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Case definitions


def make_cases(args: argparse.Namespace) -> list[dict[str, Any]]:
    min_startup = max(1, args.min_startup_rounds)
    max_startup = max(min_startup, args.max_startup_rounds)
    min_other = max(1, args.min_rounds)
    max_other = max(min_other, args.max_rounds)
    return [
        {
            "id": "startup-version",
            "description": "`--version`, non-interactive (stdout to regular file)",
            "kind": "process",
            "args": ["--version"],
            "include_floor": True,
            "min_rounds": min_startup,
            "max_rounds": max_startup,
            "adaptive_batch": 10,
            "timeout": args.timeout,
            "capture_text": True,
        },
        {
            "id": "startup-kitchen-sink",
            "description": "`kitchen-sink.md`, non-interactive at `COLUMNS=80`",
            "kind": "process",
            "args": [KITCHEN_SINK],
            "min_rounds": min_startup,
            "max_rounds": max_startup,
            "adaptive_batch": 10,
            "timeout": args.timeout,
        },
        {
            "id": "render-mixed-1mb",
            "description": "render `mixed-1mb.md`, non-interactive at `COLUMNS=80`",
            "kind": "process",
            "args": [MIXED_1MB],
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
        },
        {
            "id": "render-mixed-10mb",
            "description": "render `mixed-10mb.md`, non-interactive at `COLUMNS=80`",
            "kind": "process",
            "args": [MIXED_10MB],
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
        },
        {
            "id": "render-tables-1mb",
            "description": "render `tables-1mb.md`, non-interactive at `COLUMNS=80`",
            "kind": "process",
            "args": [TABLES_1MB],
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
        },
        {
            "id": "render-cjk-emoji-1mb",
            "description": "render `cjk-emoji-1mb.md`, non-interactive at `COLUMNS=80`",
            "kind": "process",
            "args": [CJK_EMOJI_1MB],
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
        },
        {
            "id": "first-screen-kitchen-sink",
            "description": "PTY 120x40: start until first full frame, `kitchen-sink.md`",
            "kind": "first_screen",
            "args": [KITCHEN_SINK],
            "rows": 40,
            "cols": 120,
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
            "repaint_timeout": args.repaint_timeout,
        },
        {
            "id": "first-screen-mixed-1mb",
            "description": "PTY 120x40: start until first full frame, `mixed-1mb.md`",
            "kind": "first_screen",
            "args": [MIXED_1MB],
            "rows": 40,
            "cols": 120,
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
            "repaint_timeout": args.repaint_timeout,
        },
        {
            "id": "key-to-repaint-mixed-1mb",
            "description": (
                f"PTY 120x40, `mixed-1mb.md`: {args.key_presses} `j` presses per "
                "process after first screen; send `j` to next full frame"
            ),
            "kind": "key",
            "args": [MIXED_1MB],
            "rows": 40,
            "cols": 120,
            "key_presses": args.key_presses,
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
            "repaint_timeout": args.repaint_timeout,
        },
        {
            "id": "search-mixed-1mb",
            "description": (
                f"PTY 120x40, `mixed-1mb.md`: search `/{args.search_word}`, "
                "Enter -> next full frame repaint"
            ),
            "kind": "search",
            "args": [MIXED_1MB],
            "rows": 40,
            "cols": 120,
            "query": args.search_word,
            "min_rounds": min_other,
            "max_rounds": max_other,
            "adaptive_batch": 5,
            "timeout": args.timeout,
            "repaint_timeout": args.repaint_timeout,
        },
    ]


# ---------------------------------------------------------------------------
# Running cases


def run_noninteractive_case(
    case: dict[str, Any],
    binary: dict[str, Any],
    round_no: int,
    phase: str,
    expected_size: int | None,
    timeout: float,
) -> dict[str, Any]:
    env = noninteractive_env()
    args = list(case["args"])
    STDOUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    out_fh = STDOUT_PATH.open("wb")
    err_fh = STDERR_PATH.open("wb")
    try:
        STATS_PATH.unlink()
    except FileNotFoundError:
        pass
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            [str(LAUNCHER_PATH), str(STATS_PATH), str(binary["path"])] + args,
            cwd=str(BENCH),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out_fh,
            stderr=err_fh,
            start_new_session=True,
            close_fds=True,
        )
    except Exception as exc:  # spawn failure is reported, never dropped
        out_fh.close()
        err_fh.close()
        return {
            "binary": binary["label"],
            "binary_index": binary.get("index"),
            "is_floor": bool(binary.get("is_floor", False)),
            "case": case["id"],
            "phase": phase,
            "round": round_no,
            "process_wall_s": None,
            "cpu_user_s": None,
            "cpu_sys_s": None,
            "cpu_total_s": None,
            "peak_rss_kb": None,
            "exit_code": None,
            "signal": None,
            "timed_out": False,
            "metrics_source": None,
            "output_bytes": None,
            "expected_output_bytes": expected_size,
            "output_sha256": None,
            "stderr_bytes": None,
            "stderr_preview": None,
            "valid": False,
            "failure": f"spawn failed: {exc}",
            "samples": [],
        }
    out_fh.close()
    err_fh.close()
    waitres = wait4_with_timeout(proc.pid, start, timeout)
    try:
        proc.returncode = waitres["exit_code"]
    except Exception:
        pass
    stats, stats_error = parse_launcher_stats(STATS_PATH)
    try:
        STATS_PATH.unlink()
    except FileNotFoundError:
        pass
    output_bytes = STDOUT_PATH.stat().st_size
    stderr_bytes = STDERR_PATH.stat().st_size
    output_sha = sha256_file(STDOUT_PATH) if phase == "warmup" else None
    output_text = None
    if phase == "warmup" and case.get("capture_text"):
        try:
            output_text = STDOUT_PATH.read_text(encoding="utf-8", errors="replace")[:500]
        except OSError:
            output_text = None
    stderr_preview = None
    if stderr_bytes:
        try:
            stderr_preview = STDERR_PATH.read_bytes()[:1000].decode(
                "utf-8", errors="replace"
            )
        except OSError:
            stderr_preview = None
    failures: list[str] = []
    if waitres["timed_out"]:
        failures.append(f"timed out after {timeout:g}s (killed)")
    if stats is None:
        failures.append(f"launcher stats unavailable: {stats_error}")
        metrics = process_metrics(waitres)
        metrics_source = "launcher-process-fallback"
        sample_wall = waitres["elapsed_s"]
    else:
        metrics = stats_process_metrics(stats, waitres["timed_out"])
        metrics_source = "target"
        sample_wall = stats["wall_s"]
        if stats["exit_code"] != 0:
            failures.append(f"exit code {stats['exit_code']}")
    if expected_size is not None and output_bytes != expected_size:
        if output_bytes < expected_size:
            failures.append(
                f"short output: {output_bytes} bytes, expected {expected_size}"
            )
        else:
            failures.append(
                f"output size mismatch: {output_bytes} bytes, expected {expected_size}"
            )
    failure = "; ".join(failures) if failures else None
    rec: dict[str, Any] = {
        "binary": binary["label"],
        "binary_index": binary.get("index"),
        "is_floor": bool(binary.get("is_floor", False)),
        "case": case["id"],
        "phase": phase,
        "round": round_no,
        "metrics_source": metrics_source,
        "output_bytes": output_bytes,
        "expected_output_bytes": expected_size,
        "output_sha256": output_sha,
        "stderr_bytes": stderr_bytes,
        "stderr_preview": stderr_preview,
        "valid": failure is None,
        "failure": failure,
        "samples": [
            {
                "index": 1,
                "wall_s": sample_wall,
                "valid": failure is None,
            }
        ],
    }
    rec.update(metrics)
    if output_text is not None:
        rec["output_text"] = output_text
    return rec


def run_pty_case(
    case: dict[str, Any],
    binary: dict[str, Any],
    round_no: int,
    phase: str,
    timeout: float,
    repaint_timeout: float,
) -> dict[str, Any]:
    kind = case["kind"]
    sess = PtyFrameSession(
        binary["path"],
        list(case["args"]),
        BENCH,
        pty_env(),
        case["rows"],
        case["cols"],
        LAUNCHER_PATH,
        PTY_STATS_PATH,
    )
    failures: list[str] = []
    samples: list[dict[str, Any]] = []
    first_frame_ok = False
    first_frame_ns: int | None = None
    first_frame_s: float | None = None
    waitres: dict[str, Any] | None = None
    target_stats: dict[str, Any] | None = None
    try:
        t_frame_ns, ok, err = sess.wait_frame(timeout)
        if not ok:
            failures.append(f"first frame: {err}")
            sess.kill()
        else:
            first_frame_ok = True
            first_frame_ns = t_frame_ns
            if kind == "first_screen":
                pass  # sample is calculated from launcher start after exit
            elif kind == "key":
                key_count = int(case["key_presses"])
                for i in range(key_count):
                    t0_ns = time.monotonic_ns()
                    try:
                        sess.send_bytes(b"j", 5.0)
                    except Exception as exc:
                        failures.append(f"j press {i + 1}: send failed: {exc}")
                        samples.append(
                            {
                                "index": i + 1,
                                "wall_s": (time.monotonic_ns() - t0_ns) / 1e9,
                                "valid": False,
                                "failure": f"send failed: {exc}",
                            }
                        )
                        sess.kill()
                        break
                    t_done_ns, ok2, err2 = sess.wait_frame(repaint_timeout)
                    if not ok2:
                        failures.append(f"j press {i + 1}: {err2}")
                        samples.append(
                            {
                                "index": i + 1,
                                "wall_s": (time.monotonic_ns() - t0_ns) / 1e9,
                                "valid": False,
                                "failure": err2,
                            }
                        )
                        sess.kill()
                        break
                    samples.append(
                        {
                            "index": i + 1,
                            "wall_s": (t_done_ns - t0_ns) / 1e9,
                            "valid": True,
                        }
                    )
            elif kind == "search":
                query = str(case["query"])
                setup_ok = True
                # Type the prompt one character at a time, waiting for its
                # repaint after each so no stale frames can be mistaken for
                # the timed Enter repaint.
                for seq_i, payload in enumerate(
                    [b"/"] + [ch.encode("utf-8") for ch in query]
                ):
                    try:
                        sess.send_bytes(payload, 5.0)
                    except Exception as exc:
                        failures.append(f"search setup send {seq_i + 1}: {exc}")
                        setup_ok = False
                        break
                    _, ok_setup, err_setup = sess.wait_frame(timeout)
                    if not ok_setup:
                        failures.append(f"search setup frame {seq_i + 1}: {err_setup}")
                        setup_ok = False
                        break
                if setup_ok:
                    t0_ns = time.monotonic_ns()
                    try:
                        sess.send_bytes(b"\r", 5.0)
                    except Exception as exc:
                        failures.append(f"send Enter: {exc}")
                        samples.append(
                            {
                                "index": 1,
                                "wall_s": (time.monotonic_ns() - t0_ns) / 1e9,
                                "valid": False,
                                "failure": f"send Enter failed: {exc}",
                            }
                        )
                        sess.kill()
                    else:
                        t_done_ns, ok2, err2 = sess.wait_frame(repaint_timeout)
                        if ok2:
                            samples.append(
                                {
                                    "index": 1,
                                    "wall_s": (t_done_ns - t0_ns) / 1e9,
                                    "valid": True,
                                }
                            )
                        else:
                            failures.append(f"search repaint: {err2}")
                            samples.append(
                                {
                                    "index": 1,
                                    "wall_s": (time.monotonic_ns() - t0_ns) / 1e9,
                                    "valid": False,
                                    "failure": err2,
                                }
                            )
                            sess.kill()
                else:
                    sess.kill()
            else:
                failures.append(f"unknown pty case kind: {kind}")
                sess.kill()

        if not sess.killed:
            try:
                sess.send_bytes(b"q", 5.0)
            except Exception as exc:
                failures.append(f"send q: {exc}")
                sess.kill()

        waitres = sess.wait_exit(10.0)
        target_stats = sess.target_stats
        if target_stats is None:
            failures.append(
                f"launcher stats unavailable: {sess.stats_error}"
            )
        if waitres["timed_out"]:
            failures.append("process exit timed out (killed)")
        if target_stats is not None:
            if first_frame_ns is not None:
                first_frame_s = (
                    first_frame_ns - target_stats["start_ns"]
                ) / 1_000_000_000.0
                if kind == "first_screen" and first_frame_ok:
                    samples = [
                        {"index": 1, "wall_s": first_frame_s, "valid": True}
                    ]
            if target_stats["exit_code"] != 0:
                failures.append(f"exit code {target_stats['exit_code']}")
    finally:
        if waitres is None:
            sess.kill()
            try:
                waitres = sess.wait_exit(5.0)
            except Exception:
                waitres = None
            target_stats = sess.target_stats
        sess.close()

    failure = "; ".join(failures) if failures else None
    rec: dict[str, Any] = {
        "binary": binary["label"],
        "binary_index": binary.get("index"),
        "is_floor": bool(binary.get("is_floor", False)),
        "case": case["id"],
        "phase": phase,
        "round": round_no,
        "first_frame_s": first_frame_s,
        "valid": failure is None,
        "failure": failure,
        "samples": samples,
    }
    if target_stats is not None:
        rec.update(
            stats_process_metrics(
                target_stats, bool(waitres and waitres.get("timed_out"))
            )
        )
        rec["metrics_source"] = "target"
    elif waitres is not None:
        rec.update(process_metrics(waitres))
        rec["metrics_source"] = "launcher-process-fallback"
    else:
        rec.update(
            {
                "process_wall_s": None,
                "cpu_user_s": None,
                "cpu_sys_s": None,
                "cpu_total_s": None,
                "peak_rss_kb": None,
                "exit_code": None,
                "signal": None,
                "timed_out": False,
                "metrics_source": None,
            }
        )
    return rec


def run_case_once(
    case: dict[str, Any],
    binary: dict[str, Any],
    round_no: int,
    phase: str,
    expected_size: int | None,
    args: argparse.Namespace,
) -> dict[str, Any]:
    if case["kind"] == "process":
        return run_noninteractive_case(
            case,
            binary,
            round_no,
            phase,
            expected_size,
            float(case.get("timeout", args.timeout)),
        )
    return run_pty_case(
        case,
        binary,
        round_no,
        phase,
        float(case.get("timeout", args.timeout)),
        float(case.get("repaint_timeout", args.repaint_timeout)),
    )


def case_sample_median(proc: dict[str, Any]) -> float | None:
    vals = [
        float(s["wall_s"])
        for s in proc.get("samples", [])
        if isinstance(s.get("wall_s"), (int, float))
    ]
    if not vals:
        return None
    return quantile(sorted(vals), 0.5)


def check_spread(
    processes: list[dict[str, Any]], binaries: list[dict[str, Any]]
) -> tuple[bool, dict[str, Any]]:
    detail: dict[str, Any] = {}
    large = False
    for b in binaries:
        per_round = []
        for p in processes:
            if p["binary"] != b["label"]:
                continue
            med = case_sample_median(p)
            if med is not None:
                per_round.append(med)
        if len(per_round) < 3:
            continue
        s = sorted(per_round)
        med = quantile(s, 0.5)
        q25 = quantile(s, 0.25)
        q75 = quantile(s, 0.75)
        if med is None or q25 is None or q75 is None or med <= 0:
            continue
        iqr_rel = (q75 - q25) / med
        range_rel = (s[-1] - s[0]) / med
        is_large = iqr_rel > 0.15 or range_rel > 0.50
        detail[b["label"]] = {
            "round_median_median_s": med,
            "round_median_iqr_rel": iqr_rel,
            "round_median_range_rel": range_rel,
            "large": is_large,
        }
        if is_large:
            large = True
    return large, detail


def run_case(
    case: dict[str, Any],
    binaries: list[dict[str, Any]],
    args: argparse.Namespace,
    problems: list[str],
) -> dict[str, Any]:
    case_id = case["id"]
    print(f"case {case_id}: warmup", file=sys.stderr, flush=True)
    warm_clean = case["kind"] == "process"
    contestants: list[dict[str, Any]] = list(binaries)
    if case.get("include_floor"):
        contestants.append(
            {
                "index": None,
                "label": "/bin/true",
                "path": "/bin/true",
                "is_floor": True,
            }
        )

    warm_procs: list[dict[str, Any]] = []
    warm_problems: list[str] = []
    for b in contestants:
        rec = run_case_once(case, b, 0, "warmup", None, args)
        warm_procs.append(rec)
        if rec.get("failure"):
            msg = (
                f"{case_id} warmup round, binary {b['label']}: "
                f"{rec['failure']}"
            )
            warm_problems.append(msg)
            problems.append(msg)

    expected_sizes: dict[str, int | None] = {}
    warmup_meta: dict[str, Any] = {"processes": warm_procs, "problems": warm_problems}
    if warm_clean:
        real_labels = [b["label"] for b in binaries]
        warm_by_label = {rec["binary"]: rec for rec in warm_procs}
        shas: dict[str, str | None] = {}
        for label in real_labels:
            rec = warm_by_label.get(label)
            if rec is not None and rec.get("output_sha256") is not None:
                shas[label] = rec["output_sha256"]
        distinct = {v for v in shas.values() if v is not None}
        all_have = len(shas) == len(binaries)
        same = all_have and len(distinct) == 1
        warmup_meta["output_sha256_by_binary"] = shas
        warmup_meta["all_output_sha256_equal"] = same
        if not same:
            msg = (
                f"{case_id} warmup: output sha256 differs across binaries: "
                + ", ".join(f"{k}={v}" for k, v in shas.items())
            )
            warm_problems.append(msg)
            problems.append(msg)
        # Expected full output size per binary comes from its own successful
        # warmup run; fall back to any successful real-binary warmup size.
        valid_sizes = [
            int(warm_by_label[label]["output_bytes"])
            for label in real_labels
            if label in warm_by_label
            and warm_by_label[label].get("valid")
            and warm_by_label[label].get("output_bytes") is not None
        ]
        fallback_size = valid_sizes[0] if valid_sizes else None
        for b in binaries:
            rec = warm_by_label.get(b["label"])
            if (
                rec is not None
                and rec.get("valid")
                and rec.get("output_bytes") is not None
            ):
                expected_sizes[b["label"]] = int(rec["output_bytes"])
            else:
                expected_sizes[b["label"]] = fallback_size
        sizes = sorted(set(v for v in expected_sizes.values() if v is not None))
        warmup_meta["expected_output_sizes"] = sizes
        warmup_meta["expected_output_size_by_binary"] = expected_sizes

    # Capture --version strings from the unrecorded warmup run.
    if case_id == "startup-version":
        for rec in warm_procs:
            if rec.get("output_text") is not None:
                for b in binaries:
                    if b["label"] == rec["binary"]:
                        b["version"] = rec["output_text"].strip()
    elif case_id == "startup-kitchen-sink":
        for rec in warm_procs:
            for b in binaries:
                if b["label"] == rec["binary"] and not b.get("version"):
                    b["version"] = None

    processes: list[dict[str, Any]] = []
    rounds_done = 0

    def do_round() -> None:
        nonlocal rounds_done
        n = len(contestants)
        offset = rounds_done % n
        order = [contestants[(offset + j) % n] for j in range(n)]
        round_no = rounds_done + 1
        for b in order:
            expected = (
                expected_sizes.get(b["label"])
                if case["kind"] == "process" and not b.get("is_floor")
                else None
            )
            rec = run_case_once(
                case,
                b,
                round_no,
                "measured",
                expected,
                args,
            )
            processes.append(rec)
            if rec.get("failure"):
                msg = (
                    f"{case_id} round {round_no}, binary {b['label']}: "
                    f"{rec['failure']}"
                )
                problems.append(msg)
        rounds_done += 1

    for _ in range(int(case["min_rounds"])):
        do_round()
    # Adaptive rounds: extend while the per-round medians are spread widely.
    extra_reason = None
    spread_history: list[dict[str, Any]] = []
    batch = max(1, int(case.get("adaptive_batch", 5)))
    while rounds_done < int(case["max_rounds"]):
        large, detail = check_spread(processes, binaries)
        spread_history.append({"after_round": rounds_done, "large": large, "detail": detail})
        if not large:
            break
        if extra_reason is None:
            bits = []
            for label, d in detail.items():
                if d.get("large"):
                    bits.append(
                        f"{label} IQR/median={d['round_median_iqr_rel']:.2f}, "
                        f"range/median={d['round_median_range_rel']:.2f}"
                    )
            extra_reason = (
                f"spread large after {rounds_done} rounds ("
                + "; ".join(bits)
                + f"); extending up to {case['max_rounds']} rounds"
            )
        add = min(batch, int(case["max_rounds"]) - rounds_done)
        for _ in range(add):
            do_round()
    final_large, final_detail = check_spread(processes, binaries)
    spread_history.append(
        {"after_round": rounds_done, "large": final_large, "detail": final_detail}
    )

    return {
        "id": case_id,
        "description": case["description"],
        "kind": case["kind"],
        "min_rounds": int(case["min_rounds"]),
        "max_rounds": int(case["max_rounds"]),
        "rounds": rounds_done,
        "adaptive_rounds_reason": extra_reason,
        "spread_checks": spread_history,
        "warmup": warmup_meta,
        "processes": processes,
    }


# ---------------------------------------------------------------------------
# Summaries, bootstrap, comparison


def bootstrap_ratio_ci(
    ref_proc_medians: list[float],
    bin_proc_medians: list[float],
    rng: random.Random,
    replicates: int,
) -> tuple[list[float] | None, float | None, float | None]:
    """Bootstrap over processes: resample each process median as one unit."""
    if not ref_proc_medians or not bin_proc_medians:
        return None, None, None
    n_ref = len(ref_proc_medians)
    n_bin = len(bin_proc_medians)
    ratios: list[float] = []
    for _ in range(replicates):
        a = [ref_proc_medians[rng.randrange(n_ref)] for _ in range(n_ref)]
        b = [bin_proc_medians[rng.randrange(n_bin)] for _ in range(n_bin)]
        a.sort()
        b.sort()
        ma = quantile(a, 0.5)
        mb = quantile(b, 0.5)
        if ma is not None and mb is not None and ma > 0:
            ratios.append(mb / ma)
    if not ratios:
        return None, None, None
    ratios.sort()
    return [quantile(ratios, 0.025), quantile(ratios, 0.975)], ratios[0], ratios[-1]


def per_process_medians(
    processes: list[dict[str, Any]], label: str
) -> list[float]:
    medians: list[float] = []
    for p in processes:
        if p["binary"] != label:
            continue
        vals = [
            float(s["wall_s"])
            for s in p.get("samples", [])
            if isinstance(s.get("wall_s"), (int, float))
        ]
        if vals:
            vals.sort()
            med = quantile(vals, 0.5)
            if med is not None:
                medians.append(med)
    return medians


def summarize_case(
    case: dict[str, Any],
    binaries: list[dict[str, Any]],
    bootstrap_replicates: int,
    seed: int,
) -> dict[str, Any]:
    processes = case["processes"]
    contestants: list[dict[str, Any]] = list(binaries)
    for floor_label in sorted(
        {p["binary"] for p in processes if p.get("is_floor")}
    ):
        if all(b["label"] != floor_label for b in contestants):
            contestants.append(
                {"index": None, "label": floor_label, "is_floor": True}
            )
    by_binary: list[dict[str, Any]] = []
    for b in contestants:
        label = b["label"]
        bprocs = [p for p in processes if p["binary"] == label]
        samples = [
            s
            for p in bprocs
            for s in p.get("samples", [])
            if isinstance(s.get("wall_s"), (int, float))
        ]
        vals = [float(s["wall_s"]) for s in samples]
        failed = [
            p
            for p in bprocs
            if p.get("failure") or (p.get("exit_code") not in (0, None))
        ]
        cpu_user = [
            float(p["cpu_user_s"])
            for p in bprocs
            if p.get("cpu_user_s") is not None
        ]
        cpu_sys = [
            float(p["cpu_sys_s"]) for p in bprocs if p.get("cpu_sys_s") is not None
        ]
        cpu_total = [
            float(p["cpu_total_s"])
            for p in bprocs
            if p.get("cpu_total_s") is not None
        ]
        rss = [
            float(p["peak_rss_kb"])
            for p in bprocs
            if p.get("peak_rss_kb") is not None
        ]
        item: dict[str, Any] = {
            "binary": label,
            "binary_index": b.get("index"),
            "is_floor": bool(b.get("is_floor", False)),
            "process_count": len(bprocs),
            "sample_count": len(samples),
            "process_median_count": len(per_process_medians(processes, label)),
            "failed_process_count": len(failed),
            "failures": [
                {"round": p.get("round"), "failure": p.get("failure")}
                for p in failed
            ],
            "wall_s": describe(vals),
            "cpu_user_s": describe(cpu_user),
            "cpu_sys_s": describe(cpu_sys),
            "cpu_total_s": describe(cpu_total),
            "peak_rss_kb": describe(rss),
        }
        by_binary.append(item)

    ref = next(item for item in by_binary if not item["is_floor"])
    ref_proc_medians = per_process_medians(processes, ref["binary"])
    for item in by_binary:
        med = item["wall_s"]["median"]
        if item["is_floor"]:
            item["ratio_to_first"] = {
                "reference": False,
                "is_floor": True,
                "median_ratio": None,
                "ci95": None,
                "includes_one": None,
                "verdict": "floor (no ratio)",
                "bootstrap_replicates": bootstrap_replicates,
                "bootstrap_unit": "per-process medians",
                "bootstrap_processes": item["process_median_count"],
            }
            continue
        if item["binary"] == ref["binary"]:
            item["ratio_to_first"] = {
                "reference": True,
                "is_floor": False,
                "median_ratio": 1.0,
                "ci95": [1.0, 1.0],
                "includes_one": True,
                "verdict": "reference",
                "bootstrap_replicates": bootstrap_replicates,
                "bootstrap_unit": "per-process medians",
                "bootstrap_processes": item["process_median_count"],
            }
            continue
        bin_proc_medians = per_process_medians(processes, item["binary"])
        if (
            med is None
            or ref["wall_s"]["median"] is None
            or ref["wall_s"]["median"] == 0
        ):
            item["ratio_to_first"] = {
                "reference": False,
                "is_floor": False,
                "median_ratio": None,
                "ci95": None,
                "includes_one": None,
                "verdict": None,
                "bootstrap_replicates": bootstrap_replicates,
                "bootstrap_unit": "per-process medians",
                "bootstrap_processes": len(bin_proc_medians),
            }
            continue
        rng = random.Random(
            seed
            + zlib.crc32(case["id"].encode("utf-8"))
            + int(item["binary_index"] or 0) * 1009
        )
        ci, _, _ = bootstrap_ratio_ci(
            ref_proc_medians, bin_proc_medians, rng, bootstrap_replicates
        )
        ratio = med / ref["wall_s"]["median"]
        if ci is None or ci[0] is None or ci[1] is None:
            includes = None
            verdict = None
        else:
            includes = bool(ci[0] <= 1.0 <= ci[1])
            verdict = "no clear difference" if includes else None
        item["ratio_to_first"] = {
            "reference": False,
            "is_floor": False,
            "median_ratio": ratio,
            "ci95": ci,
            "includes_one": includes,
            "verdict": verdict,
            "bootstrap_replicates": bootstrap_replicates,
            "bootstrap_unit": "per-process medians",
            "bootstrap_processes": len(bin_proc_medians),
        }
    return {
        "case": case["id"],
        "rounds": case["rounds"],
        "by_binary": by_binary,
    }


# ---------------------------------------------------------------------------
# Environment metadata


def cpu_metadata() -> dict[str, Any]:
    info: dict[str, Any] = {
        "logical_cpus": os.cpu_count(),
        "architecture": platform.machine(),
    }
    try:
        info["online_cpus"] = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        info["online_cpus"] = None
    cpuinfo_path = Path("/proc/cpuinfo")
    if cpuinfo_path.exists():
        try:
            text = cpuinfo_path.read_text(errors="replace")
            model = None
            vendor = None
            mhz = None
            for line in text.splitlines():
                if ":" not in line:
                    continue
                key, val = line.split(":", 1)
                key = key.strip()
                val = val.strip()
                if key == "model name" and model is None:
                    model = val
                elif key == "vendor_id" and vendor is None:
                    vendor = val
                elif key == "cpu MHz" and mhz is None:
                    try:
                        mhz = float(val)
                    except ValueError:
                        pass
            info["model"] = model
            info["vendor_id"] = vendor
            info["cpu_mhz_first"] = mhz
            info["processor_count_proc"] = text.count("processor")
            info["cache_size"] = None
            for line in text.splitlines():
                if line.lower().startswith("cache size"):
                    info["cache_size"] = line.split(":", 1)[1].strip()
                    break
        except OSError as exc:
            info["cpuinfo_error"] = str(exc)
    return info


def machine_metadata() -> dict[str, Any]:
    mem_total = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError):
        pass
    return {
        "hostname": socket.gethostname(),
        "system": platform.system(),
        "machine": platform.machine(),
        "platform": platform.platform(),
        "memory_total_bytes": mem_total,
    }


def kernel_metadata() -> dict[str, Any]:
    u = os.uname()
    return {
        "sysname": u.sysname,
        "nodename": u.nodename,
        "release": u.release,
        "version": u.version,
        "machine": u.machine,
    }


# ---------------------------------------------------------------------------
# Markdown output


def fmt_ms(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    return f"{seconds * 1000.0:.3f}"


def fmt_ratio_entry(entry: dict[str, Any]) -> str:
    if entry.get("is_floor"):
        return "floor (no ratio)"
    if entry.get("reference"):
        return "1.000 (reference)"
    ratio = entry.get("median_ratio")
    ci = entry.get("ci95")
    if ratio is None or ci is None or ci[0] is None or ci[1] is None:
        return "n/a"
    base = f"{ratio:.3f} [{ci[0]:.3f}, {ci[1]:.3f}]"
    if entry.get("includes_one"):
        return f"{base} — no clear difference"
    return base


def markdown_escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


SUMMARY_NAMES = {
    "startup-version": "Start, `--version`",
    "startup-kitchen-sink": "Render a small file (1.2 kB)",
    "render-mixed-1mb": "Render mixed text, 1 MB",
    "render-mixed-10mb": "Render mixed text, 10 MB",
    "render-tables-1mb": "Render tables, 1 MB",
    "render-cjk-emoji-1mb": "Render CJK and emoji, 1 MB",
    "first-screen-kitchen-sink": "First screen, small file",
    "first-screen-mixed-1mb": "First screen, 1 MB file",
    "key-to-repaint-mixed-1mb": "Key press to repaint, 1 MB file",
    "search-mixed-1mb": "Search in a 1 MB file",
}


def fmt_times(reference: float | None, value: float | None, better: str) -> str:
    """How many times faster or smaller than the reference `value` is."""
    if not reference or not value:
        return "n/a"
    if value <= reference:
        return f"{reference / value:.1f}× {better}"
    worse = {"faster": "slower", "less": "more", "smaller": "larger"}[better]
    return f"{value / reference:.1f}× {worse}"


def render_summary(results: dict[str, Any]) -> list[str]:
    """Median time, peak memory and size.

    The columns are the programs in between, the reference (given first), the
    program given last, and how that one compares with the reference.
    """
    labels = [markdown_escape(b["label"]) for b in results["binaries"]]
    lines: list[str] = []

    def table(title: str, better: str, rows: list[tuple[str, list[float | None]]], fmt: Any) -> None:
        head = [title, *labels[1:-1], labels[0]]
        if len(labels) > 1:
            head += [labels[-1], f"vs. {labels[0]}"]
        lines.append("| " + " | ".join(head) + " |")
        lines.append("|---|" + "---:|" * (len(head) - 1))
        for name, values in rows:
            cells = [name, *(fmt(v) for v in values[1:-1]), fmt(values[0])]
            if len(values) > 1:
                cells += [fmt(values[-1]), fmt_times(values[0], values[-1], better)]
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    def ms(v: float | None) -> str:
        if v is None:
            return "n/a"
        v *= 1000.0
        return f"{v:.2f} ms" if v < 10 else f"{v:.1f} ms" if v < 100 else f"{v:.0f} ms"

    def mib(v: float | None) -> str:
        return "n/a" if v is None else f"{v / 1024.0:.1f} MiB"

    times: list[tuple[str, list[float | None]]] = []
    memory: list[tuple[str, list[float | None]]] = []
    for case in results["cases"]:
        name = SUMMARY_NAMES.get(case["id"], case["id"])
        items = [i for i in case["summary"]["by_binary"] if not i.get("is_floor")]
        times.append((name, [i["wall_s"]["median"] for i in items]))
        memory.append((name, [i["peak_rss_kb"]["median"] for i in items]))
    lines += ["## Summary", ""]
    table("Time (median)", "faster", times, ms)
    table("Peak memory (median)", "less", memory, mib)
    table(
        "Size",
        "smaller",
        [("Program file", [float(b["size_bytes"]) for b in results["binaries"]])],
        lambda v: f"{v / 1e6:.1f} MB",
    )
    return lines


def render_markdown(results: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"# mdview benchmark — {results['date']} — {results['label']}")
    lines.append("")
    lines.append(f"- Started: {results['started_at']}")
    lines.append(f"- Finished: {results['finished_at']}")
    lines.append(f"- Duration: {results['duration_s']:.2f} s")
    load = results["loadavg"]
    lines.append(
        f"- Load average at start: `{load['initial']['raw']}` "
        f"(1-min {load['initial']['load1']:.2f})"
    )
    lines.append(
        f"- Load average before measurements: `{load['before']['raw']}` "
        f"(1-min {load['before']['load1']:.2f})"
    )
    lines.append(
        f"- Load average after: `{load['after']['raw']}` "
        f"(1-min {load['after']['load1']:.2f})"
    )
    if load.get("wait_note"):
        lines.append(f"- Load wait: {load['wait_note']}")
    else:
        lines.append(
            f"- Load wait: none (1-min load at start was "
            f"{load['initial']['load1']:.2f} ≤ threshold "
            f"{load['threshold']:.2f})"
        )
    lines.append(f"- Kernel: {results['kernel']['sysname']} {results['kernel']['release']} ({results['kernel']['version']})")
    cpu = results["cpu"]
    lines.append(
        f"- CPU: {cpu.get('model')} ({cpu.get('logical_cpus')} logical CPUs, "
        f"{cpu.get('vendor_id')})"
    )
    lines.append(
        f"- Machine: {results['machine']['hostname']} "
        f"({results['machine']['system']} {results['machine']['machine']}, "
        f"memory {results['machine'].get('memory_total_bytes')} bytes)"
    )
    lines.append(
        f"- Python: {results['python']['version'].splitlines()[0]}"
    )
    launcher = results.get("launcher")
    if launcher:
        lines.append(
            f"- Launcher: `{launcher['path']}` (sha256 `{launcher.get('sha256')}`), "
            "built from `launch.c`"
        )
    lines.append(f"- Measurement units: wall/CPU times in milliseconds; peak RSS in MiB (`ru_maxrss`).")
    lines.append(
        f"- Ratios: median of each binary divided by median of the first binary "
        f"(`{results['binaries'][0]['label']}`), 95% percentile bootstrap CI with "
        f"{results['bootstrap']['replicates']} replicates (seed {results['bootstrap']['seed']}); "
        "resampling is over processes using each process's median; "
        "interval including 1.0 is labelled \"no clear difference\"."
    )
    lines.append(
        "- CPU is user + system target-process CPU time from `wait4` inside the launcher "
        "(median across measured processes); peak RSS is the target's `ru_maxrss` "
        "(median across measured processes)."
    )
    lines.append("")
    lines += render_summary(results)

    lines.append("## Binaries")
    lines.append("")
    lines.append("| # | Label | Path | Size (bytes) | SHA-256 | Version |")
    lines.append("|---:|---|---|---:|---|---|")
    for b in results["binaries"]:
        lines.append(
            f"| {b['index']} | {markdown_escape(b['label'])} | "
            f"`{markdown_escape(b['path'])}` | {b['size_bytes']} | "
            f"`{b['sha256']}` | {markdown_escape(b.get('version') or 'n/a')} |"
        )
    lines.append("")

    lines.append("## Binary size")
    lines.append("")
    lines.append("| Binary | Bytes | Ratio to first |")
    lines.append("|---|---:|---:|")
    ref_size = results["binaries"][0]["size_bytes"]
    for b in results["binaries"]:
        ratio = b["size_bytes"] / ref_size if ref_size else 0.0
        lines.append(
            f"| {markdown_escape(b['label'])} | {b['size_bytes']} | {ratio:.3f} |"
        )
    lines.append("")

    for case in results["cases"]:
        lines.append(f"## {case['id']}")
        lines.append("")
        lines.append(case["description"] + ".")
        rounds = case["rounds"]
        extra = case.get("adaptive_rounds_reason")
        warm = case["warmup"]
        fail_count = sum(
            1
            for p in case["processes"]
            if p.get("failure") or (p.get("exit_code") not in (0, None))
        )
        line = f"Rounds: {rounds} (minimum {case['min_rounds']}, maximum {case['max_rounds']})"
        if extra:
            line += f"; adaptive extension: {extra}"
        line += f". Measured failures: {fail_count}."
        lines.append(line)
        if case["kind"] == "process":
            same = warm.get("all_output_sha256_equal")
            sizes = warm.get("expected_output_sizes")
            line = f"Warmup: one unrecorded round; output sha256 equal across binaries: {same}"
            if sizes:
                line += f"; output size(s): {', '.join(str(x) for x in sizes)} bytes"
            line += "."
            lines.append(line)
        else:
            lines.append("Warmup: one unrecorded round.")
        if any(item.get("is_floor") for item in case["summary"]["by_binary"]):
            lines.append(
                "`/bin/true` is a floor row for the method/launcher cost and is not part of any ratio."
            )
        if case["kind"] == "key":
            lines.append(
                f"Each process sends {results.get('key_presses')} "
                "`j` presses; samples are individual key-to-repaint wall times."
            )
        if case["kind"] == "search":
            lines.append(
                f"Search query is `/{results.get('search_word', SEARCH_WORD)}`; "
                "timing starts immediately before sending Enter and ends when the next full frame has arrived."
            )
        lines.append("")
        lines.append(
            "| Binary | Samples | Processes | Failures | Median (ms) | IQR (ms) | Min (ms) | P95 (ms) | CPU med (ms) | Peak RSS med (MiB) | Ratio to first (95% CI) |"
        )
        lines.append(
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"
        )
        for item in case["summary"]["by_binary"]:
            wall = item["wall_s"]
            cpu = item["cpu_total_s"]
            rss = item["peak_rss_kb"]
            cpu_med = cpu["median"]
            rss_med = rss["median"]
            cpu_text = "n/a" if cpu_med is None else f"{cpu_med * 1000.0:.3f}"
            rss_text = "n/a" if rss_med is None else f"{rss_med / 1024.0:.2f}"
            lines.append(
                f"| {markdown_escape(item['binary'])} | {item['sample_count']} | "
                f"{item['process_count']} | {item['failed_process_count']} | "
                f"{fmt_ms(wall['median'])} | {fmt_ms(wall['iqr'])} | "
                f"{fmt_ms(wall['min'])} | {fmt_ms(wall['p95'])} | "
                f"{cpu_text} | {rss_text} | "
                f"{fmt_ratio_entry(item['ratio_to_first'])} |"
            )
        lines.append("")

    lines.append("## Problems")
    lines.append("")
    if results["problems"]:
        for p in results["problems"]:
            lines.append(f"- {p}")
    else:
        lines.append(
            "No failures, timeouts, nonzero exits, short outputs, warmup output mismatches, or load-wait problems."
        )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main


SELFTEST_HELPER_SOURCE = r"""#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static double cpu_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "touch50")) {
        size_t n = 50ul * 1024ul * 1024ul;
        volatile unsigned char *p = (volatile unsigned char *)malloc(n);
        if (!p) return 91;
        for (size_t i = 0; i < n; i += 4096)
            p[i] = 1;
        if (p[n - 4096] != 1) return 92;
        return 0;
    }
    if (!strcmp(argv[1], "sleep200")) {
        struct timespec ts = {0, 200000000L};
        while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
        return 0;
    }
    if (!strcmp(argv[1], "burn200")) {
        double start = cpu_now();
        volatile unsigned long long x = 0;
        while (cpu_now() - start < 0.200) {
            for (int i = 0; i < 20000; i++)
                x += (unsigned long long)i;
        }
        if (x == 123456789ull) return 93;
        return 0;
    }
    if (!strcmp(argv[1], "short")) {
        ssize_t r = write(1, "short\n", 6);
        (void)r;
        return 0;
    }
    if (!strcmp(argv[1], "exit3")) return 3;
    if (!strcmp(argv[1], "timeout")) {
        if (argc < 3) return 94;
        char buf[64];
        int n = snprintf(buf, sizeof buf, "%ld\n", (long)getpid());
        int fd = open(argv[2], O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0) {
            ssize_t w = write(fd, buf, (size_t)n);
            (void)w;
            close(fd);
        }
        for (;;) pause();
    }
    if (!strcmp(argv[1], "ctrlc")) {
        if (!isatty(0)) return 42;
        if (tcgetpgrp(0) != getpgrp()) return 43;
        ssize_t r = write(1, "ready\n", 6);
        (void)r;
        for (;;) pause();
    }
    return 95;
}
"""


def ensure_selftest_helper() -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    src = TMP / "bench-selftest-helper.c"
    exe = TMP / "bench-selftest-helper"
    need_write = True
    if src.exists():
        try:
            need_write = src.read_text() != SELFTEST_HELPER_SOURCE
        except OSError:
            need_write = True
    if need_write:
        src.write_text(SELFTEST_HELPER_SOURCE, encoding="utf-8")
    need_build = not exe.is_file() or not os.access(exe, os.X_OK)
    if not need_build:
        try:
            need_build = src.stat().st_mtime > exe.stat().st_mtime
        except OSError:
            need_build = True
    if need_build:
        compile_c(src, exe)
    return exe


def selftest_run(
    helper: Path,
    mode: str,
    extra_args: list[str] | None = None,
    timeout: float = 10.0,
    expected_size: int | None = None,
) -> dict[str, Any]:
    binary = {
        "index": 0,
        "label": f"selftest-{mode}",
        "path": str(helper),
        "size_bytes": helper.stat().st_size,
        "sha256": None,
        "version": None,
    }
    case = {
        "id": f"selftest-{mode}",
        "kind": "process",
        "args": [mode] + list(extra_args or []),
        "timeout": timeout,
    }
    return run_noninteractive_case(
        case, binary, 1, "measured", expected_size, timeout
    )


def selftest_true_run() -> dict[str, Any]:
    binary = {
        "index": 0,
        "label": "/bin/true",
        "path": "/bin/true",
        "size_bytes": Path("/bin/true").stat().st_size,
        "sha256": None,
        "version": None,
    }
    case = {"id": "selftest-true", "kind": "process", "args": [], "timeout": 10.0}
    return run_noninteractive_case(case, binary, 1, "measured", None, 10.0)


def run_self_test(args: argparse.Namespace) -> int:
    global LAUNCHER_PATH
    TMP.mkdir(parents=True, exist_ok=True)
    LAUNCHER_PATH = ensure_launcher(args.launcher)
    helper = ensure_selftest_helper()
    checks: list[bool] = []

    def report(ok: bool, name: str, detail: str) -> None:
        checks.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)

    # 1. /bin/true memory floor with and without 100 MiB held by Python.
    try:
        rec1 = selftest_true_run()
        peak1_kb = rec1.get("peak_rss_kb")
        held = bytearray(100 * 1024 * 1024)
        for i in range(0, len(held), 4096):
            held[i] = 1
        rec2 = selftest_true_run()
        peak2_kb = rec2.get("peak_rss_kb")
        del held
        if peak1_kb is None or peak2_kb is None:
            report(False, "/bin/true peak RSS", "missing peak_rss_kb")
            report(False, "/bin/true peak RSS with Python holding 100 MiB", "missing")
        else:
            mib1 = peak1_kb / 1024.0
            mib2 = peak2_kb / 1024.0
            change = abs(peak2_kb - peak1_kb) / 1024.0
            report(
                mib1 < 5.0 and mib2 < 5.0,
                "/bin/true peak RSS below 5 MiB",
                f"{mib1:.2f} MiB alone, {mib2:.2f} MiB with Python holding 100 MiB",
            )
            report(
                change < 1.0,
                "/bin/true peak RSS change with Python holding 100 MiB",
                f"{change:.3f} MiB (< 1 MiB)",
            )
    except Exception as exc:
        report(False, "/bin/true memory floor", f"exception: {exc}")

    # 2. Touch 50 MiB.
    try:
        rec = selftest_run(helper, "touch50", timeout=10.0)
        peak_kb = rec.get("peak_rss_kb")
        mib = (peak_kb / 1024.0) if peak_kb is not None else None
        ok = mib is not None and 50.0 <= mib <= 55.0 and rec.get("valid")
        detail = f"{mib:.2f} MiB" if mib is not None else "missing peak_rss_kb"
        if rec.get("failure"):
            detail += f" ({rec['failure']})"
        report(ok, "touch 50 MiB peak RSS in 50..55 MiB", detail)
    except Exception as exc:
        report(False, "touch 50 MiB peak RSS in 50..55 MiB", f"exception: {exc}")

    # 3. Sleep 200 ms wall time.
    try:
        rec = selftest_run(helper, "sleep200", timeout=5.0)
        wall_s = rec["samples"][0]["wall_s"] if rec.get("samples") else None
        wall_ms = wall_s * 1000.0 if wall_s is not None else None
        ok = wall_ms is not None and 200.0 <= wall_ms <= 215.0 and rec.get("valid")
        report(
            ok,
            "sleep 200 ms wall time in 200..215 ms",
            f"{wall_ms:.2f} ms" if wall_ms is not None else str(rec.get("failure")),
        )
    except Exception as exc:
        report(False, "sleep 200 ms wall time in 200..215 ms", f"exception: {exc}")

    # 4. Burn 200 ms CPU time.
    try:
        rec = selftest_run(helper, "burn200", timeout=5.0)
        cpu_s = rec.get("cpu_total_s")
        cpu_ms = cpu_s * 1000.0 if cpu_s is not None else None
        ok = (
            cpu_ms is not None
            and 180.0 <= cpu_ms <= 240.0
            and rec.get("valid")
        )
        report(
            ok,
            "burn 200 ms CPU time reported as about 200 ms",
            f"{cpu_ms:.2f} ms CPU" if cpu_ms is not None else str(rec.get("failure")),
        )
    except Exception as exc:
        report(False, "burn 200 ms CPU time reported as about 200 ms", f"exception: {exc}")

    # 5. Short output is a failed run.
    try:
        rec = selftest_run(helper, "short", timeout=5.0, expected_size=100)
        failure = rec.get("failure") or ""
        ok = (
            rec.get("valid") is False
            and "short output" in failure
            and rec.get("output_bytes") == 6
        )
        report(
            ok,
            "short output run reported as failed",
            f"{failure!r} (output_bytes={rec.get('output_bytes')})",
        )
    except Exception as exc:
        report(False, "short output run reported as failed", f"exception: {exc}")

    # 6. Exit code 3 is a failed run.
    try:
        rec = selftest_run(helper, "exit3", timeout=5.0)
        failure = rec.get("failure") or ""
        ok = (
            rec.get("valid") is False
            and "exit code 3" in failure
            and rec.get("exit_code") == 3
        )
        report(
            ok,
            "exit-3 run reported as failed",
            f"{failure!r} (exit_code={rec.get('exit_code')})",
        )
    except Exception as exc:
        report(False, "exit-3 run reported as failed", f"exception: {exc}")

    # 7. Timeout is a failed run and no process is left over.
    try:
        pidfile = TMP / "bench-selftest-timeout.pid"
        try:
            pidfile.unlink()
        except FileNotFoundError:
            pass
        rec = selftest_run(
            helper, "timeout", extra_args=[str(pidfile)], timeout=0.5
        )
        failure = rec.get("failure") or ""
        timeout_failed = rec.get("valid") is False and "timed out" in failure
        report(
            timeout_failed,
            "timeout run reported as failed",
            f"{failure!r}",
        )
        left_pid = None
        try:
            left_pid = int(pidfile.read_text().strip())
        except (OSError, ValueError):
            left_pid = None
        gone = False
        if left_pid is not None:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if not Path(f"/proc/{left_pid}").exists():
                    gone = True
                    break
                time.sleep(0.01)
        report(
            gone,
            "timeout left no process behind",
            (
                f"target pid {left_pid} is gone"
                if gone
                else f"target pid {left_pid} still present"
            ),
        )
    except Exception as exc:
        report(False, "timeout run reported as failed", f"exception: {exc}")
        checks.append(False)

    # 8. PTY child controls terminal and Ctrl-C reaches it through launcher.
    try:
        stats_path = TMP / "bench-selftest-pty.stats"
        sess = PtyFrameSession(
            helper,
            ["ctrlc"],
            BENCH,
            pty_env(),
            24,
            80,
            LAUNCHER_PATH,
            stats_path,
        )
        data = b""
        deadline = time.monotonic() + 3.0
        try:
            while b"ready" not in data and time.monotonic() < deadline:
                readable, _, _ = select.select([sess.master], [], [], 0.2)
                if not readable:
                    continue
                try:
                    chunk = os.read(sess.master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                data += chunk
            sess.send_bytes(b"\x03", 2.0)
            waitres = sess.wait_exit(5.0)
            stats = sess.target_stats
            ok = (
                b"ready" in data
                and waitres.get("timed_out") is False
                and stats is not None
                and stats.get("signal") == signal.SIGINT
                and stats.get("exit_code") == -signal.SIGINT
            )
            if stats is None:
                detail = f"stats missing: {sess.stats_error}"
            else:
                detail = (
                    f"child had tty, signal={stats.get('signal')}, "
                    f"exit_code={stats.get('exit_code')}"
                )
            report(ok, "PTY child owns terminal and Ctrl-C works", detail)
        finally:
            sess.close()
    except Exception as exc:
        report(False, "PTY child owns terminal and Ctrl-C works", f"exception: {exc}")

    passed = sum(1 for c in checks if c)
    failed = len(checks) - passed
    if failed == 0:
        print(f"SELF-TEST PASSED ({passed}/{len(checks)} checks)", flush=True)
        return 0
    print(
        f"SELF-TEST FAILED ({passed}/{len(checks)} checks passed, {failed} failed)",
        flush=True,
    )
    return 1


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Serial interleaved benchmark for mdview binaries; writes "
            "results/<date>-<label>/results.{json,md}."
        )
    )
    p.add_argument("binaries", nargs="*", help="mdview binaries (first is reference)")
    p.add_argument(
        "--self-test",
        action="store_true",
        help="run launcher/measurement self-test and exit",
    )
    p.add_argument(
        "--launcher",
        type=Path,
        default=None,
        help="path to launcher binary (default: launch next to this script)",
    )
    p.add_argument("--label", default="run", help="label for the result directory")
    p.add_argument(
        "--results-root",
        type=Path,
        default=BENCH / "results",
        help="directory under which <date>-<label> is written",
    )
    p.add_argument(
        "--cases",
        default=None,
        help="only these cases, separated by commas (default: all)",
    )
    p.add_argument("--date", default=None, help="override YYYY-MM-DD directory date")
    p.add_argument("--min-startup-rounds", type=int, default=30)
    p.add_argument("--max-startup-rounds", type=int, default=60)
    p.add_argument("--min-rounds", type=int, default=10)
    p.add_argument("--max-rounds", type=int, default=20)
    p.add_argument("--key-presses", type=int, default=200)
    p.add_argument("--search-word", default=SEARCH_WORD)
    p.add_argument("--bootstrap", type=int, default=2000)
    p.add_argument("--seed", type=int, default=20261224)
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--repaint-timeout", type=float, default=30.0)
    p.add_argument("--quiet-threshold", type=float, default=0.5)
    p.add_argument("--max-load-wait", type=float, default=180.0)
    return p.parse_args(argv)


def wait_for_quiet(
    threshold: float, max_wait: float
) -> tuple[dict[str, Any], dict[str, Any], float, str | None]:
    initial = read_loadavg()
    waited = 0.0
    note: str | None = None
    cur = initial
    if initial["load1"] > threshold:
        print(
            f"load average 1-min is {initial['load1']:.2f} > {threshold:.2f}; waiting...",
            file=sys.stderr,
            flush=True,
        )
        t0 = time.monotonic()
        while True:
            elapsed = time.monotonic() - t0
            if elapsed >= max_wait:
                break
            time.sleep(min(2.0, max(0.0, max_wait - elapsed)))
            cur = read_loadavg()
            if cur["load1"] <= threshold:
                break
        waited = time.monotonic() - t0
        cur = read_loadavg()
        if cur["load1"] > threshold:
            note = (
                f"load average 1-min stayed above {threshold:.2f} "
                f"({cur['load1']:.2f}) after waiting {waited:.1f}s; started anyway"
            )
        else:
            note = (
                f"waited {waited:.1f}s for load average 1-min to drop from "
                f"{initial['load1']:.2f} to {cur['load1']:.2f}"
            )
        print(note, file=sys.stderr, flush=True)
    else:
        cur = read_loadavg()
    return initial, cur, waited, note


def main(argv: list[str] | None = None) -> int:
    global LAUNCHER_PATH
    args = parse_args(argv)
    if args.self_test:
        return run_self_test(args)
    if not args.binaries:
        raise SystemExit("no binaries given (use --self-test for the self-test)")
    if args.bootstrap < 1:
        raise SystemExit("--bootstrap must be positive")
    if args.key_presses < 1:
        raise SystemExit("--key-presses must be positive")
    if args.timeout <= 0 or args.repaint_timeout <= 0:
        raise SystemExit("timeouts must be positive")

    TMP.mkdir(parents=True, exist_ok=True)
    LAUNCHER_PATH = ensure_launcher(args.launcher)
    binaries: list[dict[str, Any]] = []
    seen_labels: dict[str, int] = {}
    for idx, raw in enumerate(args.binaries):
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"binary not found: {path}")
        label = path.name
        if label in seen_labels:
            seen_labels[label] += 1
            label = f"{label}#{seen_labels[label]}"
        else:
            seen_labels[label] = 1
        binaries.append(
            {
                "index": idx,
                "label": label,
                "path": str(path),
                "size_bytes": path.stat().st_size,
                "sha256": None,
                "version": None,
            }
        )

    started_at = now_iso()
    start_mono = time.monotonic()
    initial_load, cur_load, waited_s, wait_note = wait_for_quiet(
        args.quiet_threshold, args.max_load_wait
    )
    wait_notes: list[str] = []
    if wait_note:
        wait_notes.append(wait_note)

    for b in binaries:
        print(f"hashing {b['label']}", file=sys.stderr, flush=True)
        b["sha256"] = sha256_file(Path(b["path"]))

    before_load = read_loadavg()
    if before_load["load1"] > args.quiet_threshold:
        print(
            f"load average 1-min is {before_load['load1']:.2f} > "
            f"{args.quiet_threshold:.2f} before measurements; waiting...",
            file=sys.stderr,
            flush=True,
        )
        t0 = time.monotonic()
        while True:
            elapsed = time.monotonic() - t0
            if elapsed >= args.max_load_wait:
                break
            time.sleep(min(2.0, max(0.0, args.max_load_wait - elapsed)))
            before_load = read_loadavg()
            if before_load["load1"] <= args.quiet_threshold:
                break
        extra_wait = time.monotonic() - t0
        waited_s += extra_wait
        before_load = read_loadavg()
        if before_load["load1"] > args.quiet_threshold:
            msg = (
                f"load average 1-min was still {before_load['load1']:.2f} "
                f"(above {args.quiet_threshold:.2f}) after waiting {extra_wait:.1f}s "
                "before measurements; started anyway"
            )
        else:
            msg = (
                f"waited {extra_wait:.1f}s before measurements for load average "
                f"1-min to drop to {before_load['load1']:.2f}"
            )
        wait_notes.append(msg)
        print(msg, file=sys.stderr, flush=True)

    cases_meta = make_cases(args)
    if args.cases:
        wanted = [c.strip() for c in args.cases.split(",")]
        known = [c["id"] for c in cases_meta]
        unknown = [c for c in wanted if c not in known]
        if unknown:
            print(f"unknown cases: {', '.join(unknown)}; known: {', '.join(known)}", file=sys.stderr)
            return 2
        cases_meta = [c for c in cases_meta if c["id"] in wanted]
    problems: list[str] = list(wait_notes if any(
        "stayed" in x or "still" in x for x in wait_notes
    ) else [])
    cases_out: list[dict[str, Any]] = []
    for case in cases_meta:
        t_case = time.monotonic()
        case_load_before = read_loadavg()
        case_out = run_case(case, binaries, args, problems)
        case_out["loadavg_before"] = case_load_before
        case_out["loadavg_after"] = read_loadavg()
        cases_out.append(case_out)
        print(
            f"case {case['id']}: done in {time.monotonic() - t_case:.1f}s "
            f"({case_out['rounds']} rounds)",
            file=sys.stderr,
            flush=True,
        )

    after_load = read_loadavg()
    finished_at = now_iso()
    duration_s = time.monotonic() - start_mono

    summaries: list[dict[str, Any]] = []
    for case_out in cases_out:
        print(f"summarizing {case_out['id']}", file=sys.stderr, flush=True)
        summary = summarize_case(
            case_out, binaries, args.bootstrap, args.seed
        )
        case_out["summary"] = summary

    date_str = args.date or dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    out_dir = (args.results_root / f"{date_str}-{args.label}").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {
        "schema_version": 1,
        "label": args.label,
        "date": date_str,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_s": duration_s,
        "argv": sys.argv,
        "cwd": str(Path.cwd()),
        "machine": machine_metadata(),
        "kernel": kernel_metadata(),
        "cpu": cpu_metadata(),
        "python": {
            "version": sys.version,
            "executable": sys.executable,
        },
        "launcher": {
            "path": str(LAUNCHER_PATH),
            "source": str(LAUNCH_SOURCE),
            "size_bytes": LAUNCHER_PATH.stat().st_size,
            "sha256": sha256_file(LAUNCHER_PATH),
        },
        "loadavg": {
            "threshold": args.quiet_threshold,
            "initial": initial_load,
            "waited_s": waited_s,
            "wait_note": "; ".join(wait_notes) if wait_notes else wait_note,
            "before": before_load,
            "after": after_load,
            "above_threshold_at_start": initial_load["load1"] > args.quiet_threshold,
            "still_above_after_wait": before_load["load1"] > args.quiet_threshold,
        },
        "bootstrap": {
            "replicates": args.bootstrap,
            "seed": args.seed,
            "method": (
                "percentile bootstrap of ratio of medians; resampling is over "
                "processes using each process's median, independently per binary"
            ),
        },
        "key_presses": args.key_presses,
        "search_word": args.search_word,
        "binaries": binaries,
        "cases": cases_out,
        "problems": problems,
    }

    json_path = out_dir / "results.json"
    md_path = out_dir / "results.md"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
        f.write("\n")
    md_path.write_text(render_markdown(results), encoding="utf-8")
    print(f"wrote {json_path}", file=sys.stderr, flush=True)
    print(f"wrote {md_path}", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
