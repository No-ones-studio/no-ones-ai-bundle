import re
from dataclasses import dataclass
from pathlib import Path

from notostack.textfile import apply_to_file

BLOCK_ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]+")
MARKER_TAG = "notostack"


class BlockError(ValueError):
    pass


@dataclass(frozen=True)
class MarkerStyle:
    prefix: str
    suffix: str = ""


HASH_STYLE = MarkerStyle("# ")
HTML_STYLE = MarkerStyle("<!-- ", " -->")


def block_style(path: Path) -> MarkerStyle:
    """The marker style of a file notostack puts a block in: HTML comments in Markdown, # lines elsewhere."""
    return HTML_STYLE if path.suffix == ".md" else HASH_STYLE


def is_valid_block_id(block_id: str) -> bool:
    return BLOCK_ID_PATTERN.fullmatch(block_id) is not None


def _begin_line(block_id: str, style: MarkerStyle) -> str:
    return f"{style.prefix}{MARKER_TAG}:begin {block_id}{style.suffix}"


def _end_line(block_id: str, style: MarkerStyle) -> str:
    return f"{style.prefix}{MARKER_TAG}:end {block_id}{style.suffix}"


def _strip_eol(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith("\n"):
        return line[:-1]
    return line


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _find_block(lines: list[str], block_id: str, style: MarkerStyle) -> tuple[int, int] | None:
    begin = _begin_line(block_id, style)
    end = _end_line(block_id, style)
    starts = [index for index, line in enumerate(lines) if _strip_eol(line) == begin]
    ends = [index for index, line in enumerate(lines) if _strip_eol(line) == end]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] > ends[0]:
        raise BlockError(f"malformed notostack block {block_id!r}")
    return starts[0], ends[0]


def _render_block(
    block_id: str, body: str, style: MarkerStyle, newline: str, final_newline: str
) -> list[str]:
    body_lines = [line + newline for line in body.splitlines()]
    return [
        _begin_line(block_id, style) + newline,
        *body_lines,
        _end_line(block_id, style) + final_newline,
    ]


def _check_body(block_id: str, body: str, style: MarkerStyle) -> None:
    if not is_valid_block_id(block_id):
        raise BlockError(f"invalid notostack block id {block_id!r}")
    markers = {_begin_line(block_id, style), _end_line(block_id, style)}
    if any(line in markers for line in body.splitlines()):
        raise BlockError(f"block body contains its own marker for {block_id!r}")


def upsert_block(text: str, block_id: str, body: str, style: MarkerStyle = HASH_STYLE) -> str:
    _check_body(block_id, body, style)
    lines = text.splitlines(keepends=True)
    newline = _detect_newline(text)
    found = _find_block(lines, block_id, style)
    if found is None:
        if not text or text.endswith("\n"):
            return text + "".join(_render_block(block_id, body, style, newline, newline))
        return text + newline + "".join(_render_block(block_id, body, style, newline, ""))
    start, end = found
    final_newline = lines[end][len(_strip_eol(lines[end])) :]
    block = _render_block(block_id, body, style, newline, final_newline)
    return "".join(lines[:start] + block + lines[end + 1 :])


def remove_block(text: str, block_id: str, style: MarkerStyle = HASH_STYLE) -> str:
    lines = text.splitlines(keepends=True)
    found = _find_block(lines, block_id, style)
    if found is None:
        return text
    start, end = found
    head = lines[:start]
    if start > 0 and lines[end] == _strip_eol(lines[end]):
        head[-1] = _strip_eol(head[-1])
    return "".join(head + lines[end + 1 :])


def upsert_block_in_file(
    path: Path, block_id: str, body: str, style: MarkerStyle = HASH_STYLE
) -> bool:
    return apply_to_file(path, lambda text: upsert_block(text, block_id, body, style))


def remove_block_in_file(path: Path, block_id: str, style: MarkerStyle = HASH_STYLE) -> bool:
    return apply_to_file(path, lambda text: remove_block(text, block_id, style))
