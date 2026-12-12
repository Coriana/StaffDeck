"""Parse a Markdown subset and render Feishu rich posts. Preserve unsupported text verbatim."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Span:
    """Inline text with optional formatting and a link target."""

    text: str
    styles: frozenset[str] = field(default_factory=frozenset)
    href: str = ""


@dataclass
class Heading:
    level: int
    spans: list[Span]


@dataclass
class Paragraph:
    spans: list[Span]


@dataclass
class CodeBlock:
    language: str
    text: str


@dataclass
class ListItem:
    ordered: bool
    index: int
    spans: list[Span]


@dataclass
class Quote:
    spans: list[Span]


@dataclass
class ThematicBreak:
    pass


@dataclass
class TableBlock:
    """Feishu posts render table rows as plain text."""

    lines: list[str]


Block = Heading | Paragraph | CodeBlock | ListItem | Quote | ThematicBreak | TableBlock


# Block markers
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*([\w+-]*)\s*$")
_UNORDERED_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_ORDERED_RE = re.compile(r"^\s*(\d+)\.\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_INDENT_CODE_RE = re.compile(r"^(    |\t)(.*)$")

# Recognize common code declarations even when the author omitted a fence.
_CODE_START_RE = re.compile(
    r"^(def |class |import |from \S+ import |if __name__|async def |@)"
)

# Inline formatting
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+?)\*\*|__([^_\n]+?)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)|(?<!_)_([^_\n]+?)_(?!_)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
_CODE_PLACEHOLDER_RE = re.compile(r"\x00CODE(\d+)\x00")

# Keep plain text on the original delivery path when no Markdown structure is present.
_MD_DETECT_PATTERNS = [
    re.compile(r"(?m)^\s{0,3}#{1,6}\s+\S"),  # Title
    re.compile(r"(?m)^\s{0,3}[-*+]\s+\S"),  # Unordered list
    re.compile(r"(?m)^\s{0,3}\d+\.\s+\S"),  # Ordered List
    re.compile(r"(?m)^\s{0,3}>\s?\S"),  # Citation
    re.compile(r"(?m)^\s{0,3}([-*_])\1{2,}\s*$"),  # Separator
    re.compile(r"(?m)^\s*```"),  # Fence code block
    re.compile(r"(?m)^(def |class |import |from \S+ import |if __name__|async def |@)"),  # Unfenced code
    re.compile(r"\*\*[^*\n]+\*\*|__[^_\n]+__"),  # Bold
    re.compile(r"`[^`\n]+`"),  # Line code
    re.compile(r"\[[^\]]*\]\([^)\s]+\)"),  # Link
]


def has_markdown(text: str) -> bool:
    """Check for Markdown syntax while ignoring isolated punctuation in plain text."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _MD_DETECT_PATTERNS)


def _is_markdown_block_line(line: str) -> bool:
    """Identify Markdown block boundaries."""
    return bool(
        _HEADING_RE.match(line)
        or _FENCE_RE.match(line)
        or _HR_RE.match(line)
        or _UNORDERED_RE.match(line)
        or _ORDERED_RE.match(line)
        or _QUOTE_RE.match(line)
    )


def _is_code_continuation(line: str) -> bool:
    """Recognize indentation, declarations, comments, assignments and calls in unfenced code."""
    if not line.strip():
        return False
    if _INDENT_CODE_RE.match(line):
        return True
    if _CODE_START_RE.match(line):
        return True
    # Treat a hash inside code as a comment rather than a heading.
    if re.match(r"^#\s", line):
        return True
    stripped = line.strip()
    if re.match(r"^\w[\w.]*\s*[:=]", stripped):
        return True
    if re.match(r"^(print|return|await|yield|raise|break|continue)\b", stripped):
        return True
    return bool(re.match(r"^\w[\w.]*\s*\(", stripped))


def parse_markdown(text: str) -> list[Block]:
    """Return block objects, treating unrecognized lines as paragraphs."""
    if not text:
        return []
    lines = text.split("\n")
    blocks: list[Block] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        # Fenced code
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            fence_marker = fence_match.group(1)
            fence_char = re.escape(fence_marker[0])
            language = fence_match.group(2) or ""
            code_lines: list[str] = []
            i += 1
            while i < n:
                cur = lines[i]
                if re.match(rf"^\s*{fence_char}{{3,}}\s*$", cur):
                    i += 1
                    break
                code_lines.append(cur)
                i += 1
            # Preserve all remaining lines when the closing fence is missing.
            blocks.append(CodeBlock(language=language, text="\n".join(code_lines)))
            continue

        if _HR_RE.match(line):
            blocks.append(ThematicBreak())
            i += 1
            continue

        # Include the separator in the plain-text representation of the table.
        if "|" in line and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            table_lines: list[str] = []
            table_lines.append(line.strip())
            i += 1
            table_lines.append(lines[i].strip())  # Separator row
            i += 1
            while i < n and "|" in lines[i] and lines[i].strip():
                table_lines.append(lines[i].strip())
                i += 1
            blocks.append(TableBlock(lines=table_lines))
            continue

        # Heading
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            content = heading_match.group(2)
            spans = _parse_inline(content)
            blocks.append(Heading(level=level, spans=spans))
            i += 1
            continue

        # Combine consecutive quoted lines.
        quote_match = _QUOTE_RE.match(line)
        if quote_match:
            quote_text_parts: list[str] = [quote_match.group(1)]
            i += 1
            while i < n:
                qm = _QUOTE_RE.match(lines[i])
                if not qm:
                    break
                quote_text_parts.append(qm.group(1))
                i += 1
            spans = _parse_inline(" ".join(part for part in quote_text_parts if part))
            blocks.append(Quote(spans=spans))
            continue

        # Keep each list item on its own Feishu row.
        unordered_match = _UNORDERED_RE.match(line)
        if unordered_match:
            spans = _parse_inline(unordered_match.group(1))
            blocks.append(ListItem(ordered=False, index=0, spans=spans))
            i += 1
            continue

        ordered_match = _ORDERED_RE.match(line)
        if ordered_match:
            idx = int(ordered_match.group(1))
            spans = _parse_inline(ordered_match.group(2))
            blocks.append(ListItem(ordered=True, index=idx, spans=spans))
            i += 1
            continue

        if not line.strip():
            i += 1
            continue

        # Include blank lines between indented code lines.
        if _INDENT_CODE_RE.match(line):
            code_lines: list[str] = []
            while i < n:
                cur = lines[i]
                m = _INDENT_CODE_RE.match(cur)
                if m:
                    code_lines.append(m.group(2))
                    i += 1
                elif not cur.strip():
                    blank_start = i
                    while i < n and not lines[i].strip():
                        i += 1
                    if i < n and _INDENT_CODE_RE.match(lines[i]):
                        code_lines.extend([""] * (i - blank_start))
                    else:
                        i = blank_start
                        break
                else:
                    break
            blocks.append(CodeBlock(language="", text="\n".join(code_lines)))
            continue

        # Match unfenced code beginning with a declaration or decorator.
        if _CODE_START_RE.match(line):
            code_lines = [line]
            i += 1
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    # Keep intervening blank lines only when more code follows.
                    blank_start = i
                    while i < n and not lines[i].strip():
                        i += 1
                    if i < n and _is_code_continuation(lines[i]):
                        code_lines.extend([""] * (i - blank_start))
                    else:
                        i = blank_start
                        break
                elif _is_code_continuation(cur):
                    code_lines.append(cur)
                    i += 1
                else:
                    break
            blocks.append(CodeBlock(language="", text="\n".join(code_lines)))
            continue

        # Merge consecutive lines until a blank line or block marker.
        para_lines = [line]
        i += 1
        while i < n:
            cur = lines[i]
            if not cur.strip():
                break
            if (
                _HEADING_RE.match(cur)
                or _FENCE_RE.match(cur)
                or _HR_RE.match(cur)
                or _UNORDERED_RE.match(cur)
                or _ORDERED_RE.match(cur)
                or _QUOTE_RE.match(cur)
                or _INDENT_CODE_RE.match(cur)
                or _CODE_START_RE.match(cur)
            ):
                break
            para_lines.append(cur)
            i += 1
        spans = _parse_inline("\n".join(para_lines))
        blocks.append(Paragraph(spans=spans))
    return blocks


def _parse_inline(text: str) -> list[Span]:
    """Parse emphasis, inline code and links without interpreting markup inside code spans."""
    if not text:
        return []
    # Protect code spans before parsing nested markup.
    code_segments: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        code_segments.append(match.group(1))
        return f"\x00CODE{len(code_segments) - 1}\x00"

    work = _INLINE_CODE_RE.sub(_stash_code, text)
    spans = _parse_inline_recursive(work, code_segments, set())
    return spans


def _parse_inline_recursive(
    text: str, code_segments: list[str], styles: frozenset[str]
) -> list[Span]:
    """Parse nested inline markers recursively."""
    spans: list[Span] = []
    pos = 0
    # Match the earliest opening marker.
    patterns = [
        ("bold", _BOLD_RE),
        ("italic", _ITALIC_RE),
        ("link", _LINK_RE),
    ]
    while pos < len(text):
        earliest: tuple[int, str, re.Match[str]] | None = None
        for kind, pattern in patterns:
            match = pattern.search(text, pos)
            if match and (earliest is None or match.start() < earliest[0]):
                earliest = (match.start(), kind, match)
        code_placeholder_match = _CODE_PLACEHOLDER_RE.search(text, pos)
        if code_placeholder_match:
            cp_start = code_placeholder_match.start()
            if earliest is None or cp_start < earliest[0]:
                earliest = (cp_start, "code", code_placeholder_match)

        if earliest is None:
            rest = text[pos:]
            if rest:
                spans.append(Span(text=_restore_code(rest, code_segments), styles=styles))
            break

        start, kind, match = earliest
        if start > pos:
            leading = text[pos:start]
            if leading:
                spans.append(Span(text=_restore_code(leading, code_segments), styles=styles))

        if kind == "code":
            idx = int(match.group(1))
            spans.append(
                Span(text=code_segments[idx], styles=styles | frozenset({"code"}))
            )
            pos = match.end()
        elif kind == "bold":
            inner = match.group(1) if match.group(1) is not None else match.group(2)
            spans.extend(
                _parse_inline_recursive(inner, code_segments, styles | frozenset({"bold"}))
            )
            pos = match.end()
        elif kind == "italic":
            inner = match.group(1) if match.group(1) is not None else match.group(2)
            spans.extend(
                _parse_inline_recursive(inner, code_segments, styles | frozenset({"italic"}))
            )
            pos = match.end()
        elif kind == "link":
            label = match.group(1)
            href = match.group(2)
            label_spans = _parse_inline_recursive(label, code_segments, styles)
            if label_spans:
                for sp in label_spans:
                    sp.href = href
                spans.extend(label_spans)
            else:
                spans.append(Span(text=href, styles=styles, href=href))
            pos = match.end()
    return spans


def _restore_code(text: str, code_segments: list[str]) -> str:
    """Restore the original inline code in place of a placeholder."""
    return _CODE_PLACEHOLDER_RE.sub(
        lambda m: code_segments[int(m.group(1))],
        text,
    )


# ---------------------------------------------------------------------------
# Feishu rich posts
# ---------------------------------------------------------------------------

def render_feishu_post(blocks: list[Block]) -> dict:
    """Render each block as a row of tags in the en_us Feishu post envelope."""
    content_rows: list[list[dict]] = []
    for block in blocks:
        row = _block_to_feishu_row(block)
        if row is not None:
            content_rows.append(row)
    return {"en_us": {"title": "", "content": content_rows}}


def _span_to_feishu_tag(span: Span) -> dict:
    styles = span.styles
    style_flags = []
    if "bold" in styles:
        style_flags.append("bold")
    if "italic" in styles:
        style_flags.append("italic")
    if span.href:
        tag: dict = {"tag": "a", "text": span.text, "href": span.href}
    elif "code" in styles:
        tag = {"tag": "text", "text": span.text, "un_escape": False, "style": ["code"]}
        return tag
    else:
        tag = {"tag": "text", "text": span.text, "un_escape": False}
    if style_flags:
        tag["style"] = style_flags
    return tag


def _spans_to_feishu_tags(spans: list[Span]) -> list[dict]:
    tags: list[dict] = []
    for span in spans:
        if not span.text and not span.href:
            continue
        tags.append(_span_to_feishu_tag(span))
    return tags


def _block_to_feishu_row(block: Block) -> list[dict] | None:
    if isinstance(block, Heading):
        tags = _spans_to_feishu_tags(block.spans)
        for tag in tags:
            existing = tag.get("style") or []
            tag["style"] = list(dict.fromkeys(["bold", *existing]))
        return tags or [{"tag": "text", "text": "", "un_escape": False}]
    if isinstance(block, Paragraph):
        tags = _spans_to_feishu_tags(block.spans)
        if not tags:
            return [{"tag": "text", "text": "", "un_escape": False}]
        return _split_paragraph_newlines(tags)
    if isinstance(block, Quote):
        tags = _spans_to_feishu_tags(block.spans)
        return [{"tag": "text", "text": "> ", "un_escape": False}, *tags]
    if isinstance(block, ListItem):
        prefix = f"{block.index}. " if block.ordered else "• "
        tags = _spans_to_feishu_tags(block.spans)
        if tags:
            first = tags[0]
            first["text"] = f"{prefix}{first.get('text', '')}"
        else:
            tags = [{"tag": "text", "text": prefix, "un_escape": False}]
        return tags
    if isinstance(block, CodeBlock):
        return [
            {
                "tag": "code_block",
                "language": block.language or "",
                "text": block.text,
            }
        ]
    if isinstance(block, ThematicBreak):
        return [{"tag": "text", "text": "———", "un_escape": False}]
    if isinstance(block, TableBlock):
        return [{"tag": "text", "text": "\n".join(block.lines), "un_escape": False}]
    return None


def _split_paragraph_newlines(tags: list[dict]) -> list[dict]:
    """Split embedded newlines into rows because Feishu does not render them inside tags."""
    out: list[dict] = []
    for tag in tags:
        text = tag.get("text", "")
        if "\n" not in text:
            out.append(tag)
            continue
        parts = text.split("\n")
        for part in parts:
            new_tag = dict(tag)
            new_tag["text"] = part
            out.append(new_tag)
    return out if out else [{"tag": "text", "text": "", "un_escape": False}]


def _detect_fence(line: str) -> tuple[str, str] | None:
    """Return the fence marker and optional language, or None for an ordinary line."""
    match = _FENCE_RE.match(line)
    if not match:
        return None
    return match.group(1), match.group(2) or ""


def _is_fence_close(line: str, fence_marker: str) -> bool:
    """Check whether this line closes the active code fence."""
    fence_char = re.escape(fence_marker[0])
    return bool(re.match(rf"^\s*{fence_char}{{3,}}\s*$", line))


def _fence_overhead(fence_marker: str, lang: str) -> int:
    """Count the opening and closing markers and both newlines."""
    open_fence = f"{fence_marker}{lang}" if lang else fence_marker
    return len(open_fence) + 1 + 1 + len(fence_marker)


def _wrap_in_fence(content: str, fence_marker: str, lang: str) -> str:
    """Wrap the content in a self-contained fenced Markdown block."""
    open_fence = f"{fence_marker}{lang}" if lang else fence_marker
    return f"{open_fence}\n{content}\n{fence_marker}"


def split_markdown_by_lines(text: str, limit: int) -> list[str]:
    """Split Markdown at line boundaries, reopening code fences with the same language."""
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    lines = text.split("\n")
    chunks: list[str] = []
    current_lines: list[str] = []
    # Count the closing fence before flushing so the final chunk fits the limit.
    current_len = 0
    fence_state: tuple[str, str] | None = None  # (fence_marker, language)

    def _close_fence_len() -> int:
        """Return the reserved space for the closing fence and newline."""
        if fence_state is None:
            return 0
        return 1 + len(fence_state[0])

    def _flush() -> None:
        nonlocal current_lines, current_len
        if not current_lines:
            return
        chunk_lines = list(current_lines)
        # Keep each chunk independently renderable.
        if fence_state is not None:
            chunk_lines.append(fence_state[0])
        chunks.append("\n".join(chunk_lines).rstrip("\n"))
        current_lines = []
        current_len = 0

    def _start_chunk_with_fence(line: str, line_len: int) -> None:
        """Start another chunk inside the same code fence."""
        nonlocal current_lines, current_len
        fence_marker, lang = fence_state  # type: ignore[misc]
        open_fence = f"{fence_marker}{lang}" if lang else fence_marker
        current_lines = [open_fence, line]
        # open_fence + \n + line + \n + close_fence
        current_len = len(open_fence) + 1 + len(line) + 1 + len(fence_marker)

    for line in lines:
        line_with_newline = line + "\n"
        line_len = len(line_with_newline)

        if fence_state is None:
            fence_open = _detect_fence(line)
        else:
            fence_open = None

        # Flush accumulated lines before splitting an oversized line.
        if line_len > limit:
            _flush()
            remaining = line
            if fence_state is not None:
                # Wrap each slice of a long code line in its own fence.
                fence_marker, lang = fence_state
                overhead = _fence_overhead(fence_marker, lang)
                if overhead >= limit:
                    # If the markers alone exceed the limit, send plain text.
                    while len(remaining) > limit:
                        chunks.append(remaining[:limit])
                        remaining = remaining[limit:]
                else:
                    # Reserve space for the markers when choosing the slice length.
                    content_budget = limit - overhead
                    while len(remaining) > content_budget:
                        chunk_content = remaining[:content_budget]
                        chunks.append(_wrap_in_fence(chunk_content, fence_marker, lang))
                        remaining = remaining[content_budget:]
                if remaining:
                    # Keep the last slice open so following code can share this chunk.
                    _start_chunk_with_fence(remaining, len(remaining) + 1)
            else:
                while len(remaining) > limit:
                    chunks.append(remaining[:limit])
                    remaining = remaining[limit:]
                if remaining:
                    current_lines = [remaining]
                    current_len = len(remaining) + 1
            continue

        # The reserved closing marker is already included in current_len.
        if current_len + line_len > limit:
            _flush()
            if fence_state is not None:
                fence_marker, lang = fence_state
                open_fence = f"{fence_marker}{lang}" if lang else fence_marker
                # A reopened fence can push an otherwise valid line over the limit.
                full_len = len(open_fence) + 1 + len(line) + 1 + len(fence_marker)
                if full_len > limit:
                    overhead = _fence_overhead(fence_marker, lang)
                    if overhead < limit:
                        content_budget = limit - overhead
                        remaining = line
                        while len(remaining) > content_budget:
                            chunk_content = remaining[:content_budget]
                            chunks.append(_wrap_in_fence(chunk_content, fence_marker, lang))
                            remaining = remaining[content_budget:]
                        if remaining:
                            _start_chunk_with_fence(remaining, len(remaining) + 1)
                        if fence_open is not None:
                            fence_state = fence_open
                        elif fence_state is not None and _is_fence_close(line, fence_state[0]):
                            fence_state = None
                        continue
                    else:
                        current_lines = [line]
                        current_len = line_len
                else:
                    _start_chunk_with_fence(line, line_len)
            else:
                current_lines = [line]
                current_len = line_len
        else:
            current_lines.append(line)
            current_len += line_len

        if fence_open is not None:
            fence_state = fence_open
            # Reserve a newline and a closing marker.
            current_len += 1 + len(fence_open[0])
        elif fence_state is not None and _is_fence_close(line, fence_state[0]):
            # The actual closing line replaced the reservation, so remove the extra count.
            current_len -= 1 + len(fence_state[0])
            fence_state = None

    _flush()
    return [c for c in chunks if c]


def extract_dingtalk_title(text: str, *, max_length: int = 20) -> str:
    """Use the first heading, first nonempty line or a default title for DingTalk."""
    if not text or not text.strip():
        return "Message"
    for line in text.split("\n"):
        match = _HEADING_RE.match(line)
        if match:
            title = match.group(2).strip()
            if title:
                return title[:max_length]
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped[:max_length]
    return "Message"


def ensure_code_fences(text: str) -> str:
    """Add missing fences for chat clients that require explicit Markdown code blocks."""
    if not text or not text.strip():
        return text
    blocks = parse_markdown(text)
    lines = text.split("\n")
    # Store half-open ranges in original line coordinates.
    fence_ranges: list[tuple[int, int, str]] = []
    idx = 0
    for block in blocks:
        if not isinstance(block, CodeBlock):
            continue
        block_text_lines = block.text.split("\n") if block.text else []
        block_line_count = len(block_text_lines)
        start = _find_block_start(lines, idx, block, block_text_lines)
        if start is None:
            continue
        end = start + block_line_count
        if _has_fence_before(lines, start):
            idx = end
            continue
        language = block.language or ""
        fence_ranges.append((start, end, language))
        idx = end

    if not fence_ranges:
        return text

    # Insert from the end to preserve earlier line numbers.
    result_lines = list(lines)
    for start, end, language in reversed(fence_ranges):
        fence_open = f"```{language}" if language else "```"
        result_lines.insert(end, "```")
        result_lines.insert(start, fence_open)
    return "\n".join(result_lines)


def _find_block_start(
    lines: list[str], from_idx: int, block: CodeBlock, block_lines: list[str]
) -> int | None:
    """Locate a parsed code block in the original lines, starting at from_idx."""
    if not block_lines:
        return None
    first_code_line = block_lines[0].rstrip()
    for i in range(from_idx, len(lines)):
        if lines[i].rstrip() == first_code_line:
            match = True
            for j, bl in enumerate(block_lines):
                if i + j >= len(lines):
                    match = False
                    break
                if lines[i + j].rstrip() != bl.rstrip():
                    match = False
                    break
            if match:
                return i
    return None


def _has_fence_before(lines: list[str], code_start: int) -> bool:
    """Check for an existing fence before the block."""
    for i in range(code_start - 1, -1, -1):
        if not lines[i].strip():
            continue
        return bool(_FENCE_RE.match(lines[i]))
    return False
