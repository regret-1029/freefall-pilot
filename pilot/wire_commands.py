"""Parser for canonical Freefall `computer.commands` wire protocol lines."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


def _unescape_quoted(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    out: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            elif nxt in ('"', "\\"):
                out.append(nxt)
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


@dataclass
class ParsedWireCommand:
    verb: str
    args: dict[str, Any]
    raw: str


_QUOTED_CMD = re.compile(r'^(type|open|say|done|note)\s+(".*")$', re.S)


def parse_wire_command(line: str) -> ParsedWireCommand:
    """Parse canonical Freefall computer.commands line."""
    raw = line.strip()
    if not raw:
        raise ValueError("empty command")
    m = _QUOTED_CMD.match(raw)
    if m:
        return ParsedWireCommand(m.group(1), {"text": _unescape_quoted(m.group(2))}, raw)

    parts = raw.split()
    verb = parts[0].lower()
    rest = parts[1:]

    if verb in ("move", "double"):
        if len(rest) < 2:
            raise ValueError(f"{verb} needs x y")
        return ParsedWireCommand(verb, {"x": int(float(rest[0])), "y": int(float(rest[1]))}, raw)
    if verb == "click":
        if len(rest) < 2:
            raise ValueError("click needs x y")
        x, y = int(float(rest[0])), int(float(rest[1]))
        button = "left"
        count = 1
        for tok in rest[2:]:
            tl = tok.lower()
            if tl in ("left", "right", "middle"):
                button = tl
            elif tl.startswith("x") and tl[1:].isdigit():
                count = max(1, min(3, int(tl[1:])))
        return ParsedWireCommand("click", {"x": x, "y": y, "button": button, "count": count}, raw)
    if verb == "drag":
        if len(rest) < 4:
            raise ValueError("drag needs x1 y1 x2 y2")
        return ParsedWireCommand(
            "drag",
            {
                "x1": int(float(rest[0])),
                "y1": int(float(rest[1])),
                "x2": int(float(rest[2])),
                "y2": int(float(rest[3])),
            },
            raw,
        )
    if verb == "scroll":
        if len(rest) < 4:
            raise ValueError("scroll needs x y dx dy")
        return ParsedWireCommand(
            "scroll",
            {
                "x": int(float(rest[0])),
                "y": int(float(rest[1])),
                "dx": int(float(rest[2])),
                "dy": int(float(rest[3])),
            },
            raw,
        )
    if verb == "press":
        if not rest:
            raise ValueError("press needs key combo")
        keys = [k.strip().lower() for k in rest[0].split("+") if k.strip()]
        return ParsedWireCommand("press", {"keys": keys}, raw)
    if verb in ("hold", "release"):
        if not rest:
            raise ValueError(f"{verb} needs target")
        return ParsedWireCommand(verb, {"key": rest[0].lower()}, raw)
    if verb == "wait":
        ms = int(float(rest[0])) if rest else 250
        return ParsedWireCommand("wait", {"ms": max(0, min(10_000, ms))}, raw)
    if verb in ("copy", "inspect", "highlight", "point", "circle", "arrow", "ink", "task", "say", "done", "note"):
        return ParsedWireCommand(verb, {"rest": rest}, raw)
    if verb in ("type", "open"):
        text = raw[len(verb):].strip()
        return ParsedWireCommand(verb, {"text": _unescape_quoted(text)}, raw)
    raise ValueError(f"unsupported verb: {verb}")
