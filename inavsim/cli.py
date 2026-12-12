"""INAV's CLI over the MSP port: apply a configuration file, read the diff, save (the board or SITL restarts)."""
import time

from .msp import Link

ERROR_MARKERS = ("Invalid", "invalid", "ERROR", "Unknown command", "Parse error", "out of range", "not found")


def read_lines(path):
    """The commands of a CLI file: blank lines and # comments dropped."""
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _until_prompt(link, wait_s):
    text = b""
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        text += link.read()
        if text.endswith(b"\n# ") or text.endswith(b"\r\n# "):
            break
        time.sleep(0.005)
    return text.decode(errors="replace")


def _enter(link):
    # a blank line after #: the first line after entering the CLI can be lost
    link.write(b"#\r\n")
    _until_prompt(link, 3.0)
    link.write(b"\r\n")
    _until_prompt(link, 1.0)


def run(link, lines, log=print, save=True):
    """Sends lines on an open link, then saves; returns the lines INAV refused, with its message."""
    refused = []
    _enter(link)
    for line in lines:
        if line.lower() in ("save", "exit", "defaults"):
            continue
        link.write(line.encode() + b"\r\n")
        answer = _until_prompt(link, 2.0)
        bad = [a.strip() for a in answer.splitlines() if any(m in a for m in ERROR_MARKERS)]
        if bad:
            refused.append("%s -> %s" % (line, " / ".join(bad)))
    if save:
        link.write(b"save\r\n")
        time.sleep(0.5)
    for r in refused:
        log("CLI refused: %s" % r)
    return refused


def apply(target, lines, baud=115200, log=print):
    link = Link(target, baud)
    try:
        return run(link, lines, log)
    finally:
        link.close()


def diff(link, what="diff"):
    """The board's diff as text (the CLI is left with save, which keeps what changed in flight, as AUTO TUNE's)."""
    _enter(link)
    link.write(what.encode() + b"\r\n")
    text = _until_prompt(link, 10.0)
    link.write(b"save\r\n")
    time.sleep(0.5)
    lines = text.splitlines()
    return "\n".join(line.rstrip() for line in lines[1:] if line.strip() != "#") + "\n"
