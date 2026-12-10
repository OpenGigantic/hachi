"""Read Gmail content safely: attachment paths, HTML bodies, and API errors."""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Attachment safety
# ---------------------------------------------------------------------------

#: Maximum allowed attachment size in bytes (25 MiB, Gmail's own hard limit).
_MAX_ATTACHMENT_BYTES: int = 25 * 1024 * 1024


def _safe_attachment_path(path_str: str) -> tuple[bool, Path | str]:
    """Resolve and validate an attachment path before opening it.

    Checks:
    - The path must be absolute.
    - The resolved path must not be a symlink that escapes the declared parent
      directory (symlink-traversal guard).
    - The file must exist and be a regular file (not a directory / device node).
    - The file size must not exceed :data:`_MAX_ATTACHMENT_BYTES`.

    Args:
        path_str: Raw path string supplied by the model or user.

    Returns:
        ``(True, resolved_path)`` on success;
        ``(False, error_message)`` on any failure.
    """
    try:
        raw = Path(path_str)
        if not raw.is_absolute():
            return (
                False,
                f"Attachment not found (path is not absolute): {path_str!r}. "
                "Supply an absolute path to attach a file.",
            )

        resolved = raw.resolve(strict=False)

        # Guard against symlinks that point outside the declared parent.
        # We require the resolved path to stay within the same root as the
        # original path's declared parent.
        declared_parent = raw.parent.resolve(strict=False)
        try:
            resolved.relative_to(declared_parent)
        except ValueError:
            return (
                False,
                f"Attachment {path_str!r} resolves outside its declared directory "
                f"(symlink traversal rejected).",
            )

        if not resolved.is_file():
            problem = (
                "Attachment path is not a regular file"
                if resolved.exists()
                else "Attachment not found"
            )
            return False, f"{problem}: {path_str!r}"

        size = resolved.stat().st_size
        if size > _MAX_ATTACHMENT_BYTES:
            mb = size / (1024 * 1024)
            return (
                False,
                f"Attachment {path_str!r} is {mb:.1f} MiB, exceeding the "
                f"{_MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB limit.",
            )

        return True, resolved

    except (OSError, ValueError) as exc:
        return False, f"Cannot access attachment {path_str!r}: {exc}"


# ---------------------------------------------------------------------------
# HTML → plain-text (UC-MAIL-006)
# ---------------------------------------------------------------------------

# A non-greedy paired-tag regex for single-level <script>/<style> removal.
# For nested tags we use a stack-based approach (_strip_script_style below).
_HTML_SCRIPT_OPEN_RE = re.compile(r"<(script|style)\b[^>]*>", re.IGNORECASE)
_HTML_SCRIPT_CLOSE_RE = re.compile(r"</(script|style)>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RUNS_RE = re.compile(r"[ \t]{2,}")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def _strip_script_style(text: str) -> str:
    """Remove ALL <script>/<style> blocks, including nested ones.

    A single non-greedy regex substitution stops at the *first* ``</script>``
    it finds, leaking the body of outer nested tags.  A loop of such subs also
    fails: after removing ``<script>inner</script>`` the inner body text of the
    outer block is left as free text between the consumed inner close-tag and
    the outer close-tag.

    Instead we use a stack-based algorithm:
    1. Scan for all open- and close-tag positions in document order.
    2. Maintain a stack of open-tag starts; on each close-tag pop the deepest
       matching entry.
    3. When the stack empties (outermost pair matched), record the full span
       from outermost open to current close for removal.
    4. Build the output string by skipping the recorded spans.

    This correctly handles nesting of any depth and multiple separate blocks
    in a single pass, without an expensive iterative loop.
    """
    # Collect all open and close tag events in document order.
    events: list[tuple[str, str, int, int]] = [
        ("open", m.group(1).lower(), m.start(), m.end())
        for m in _HTML_SCRIPT_OPEN_RE.finditer(text)
    ]
    events.extend(
        ("close", m.group(1).lower(), m.start(), m.end())
        for m in _HTML_SCRIPT_CLOSE_RE.finditer(text)
    )
    events.sort(key=lambda e: e[2])

    # Stack-based matching: each entry is (tag_name, outermost_start_pos).
    spans_to_remove: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []  # (tag_name, outermost_block_start)

    for kind, tag, start, end in events:
        if kind == "open":
            # Push outermost start only; nested opens inherit the outer start.
            outer_start = stack[0][1] if stack else start
            stack.append((tag, outer_start))
        elif kind == "close" and stack:
            # Walk back to find the deepest matching open.
            for i in range(len(stack) - 1, -1, -1):
                if stack[i][0] == tag:
                    outer_start = stack[i][1]
                    del stack[i:]  # pop this and any inner unmatched opens
                    if not stack:
                        # We've closed the outermost block: record the full span.
                        spans_to_remove.append((outer_start, end))
                    break

    if not spans_to_remove:
        return text

    result: list[str] = []
    pos = 0
    for rm_start, rm_end in sorted(spans_to_remove):
        result.append(text[pos:rm_start])
        result.append(" ")
        pos = rm_end
    result.append(text[pos:])
    return "".join(result)


def _html_to_text(raw: str) -> str:
    """Reduce an HTML email body to readable plain text (no extra deps).

    Tag soup in tool results overflows the TUI and is useless to the model, so
    we strip markup, unescape entities, and collapse runaway whitespace.
    """
    text = _strip_script_style(raw)
    # Keep line structure for common block-level breaks before nuking tags.
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|table|li|h[1-6])>", "\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    text = _WS_RUNS_RE.sub(" ", text)
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Base64 / message helpers
# ---------------------------------------------------------------------------


def _decode_b64(data: str) -> str:
    """URL-safe base64-decode a Gmail body part, tolerating missing padding."""
    padding = len(data) % 4
    if padding:
        data += "=" * (4 - padding)
    return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")


def _extract_message_text(payload: dict[str, Any]) -> str:
    """Walk a Gmail message payload and return its best-effort plain text.

    Prefers ``text/plain``; falls back to ``text/html`` (stripped to text) so
    single-part HTML newsletters render cleanly instead of dumping raw markup.
    Recurses through nested multipart parts.
    """
    plain: str | None = None
    html_body: str | None = None

    def _walk(part: dict[str, Any]) -> None:
        nonlocal plain, html_body
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data:
            if mime == "text/plain" and plain is None:
                plain = _decode_b64(data)
            elif mime == "text/html" and html_body is None:
                html_body = _decode_b64(data)
        for sub in part.get("parts", []) or []:
            _walk(sub)

    _walk(payload)
    if plain and plain.strip():
        return plain.strip()
    if html_body and html_body.strip():
        return _html_to_text(html_body)
    return "[No readable body found]"


# ---------------------------------------------------------------------------
# UC-MAIL-005: 404 detection from the parsed HTTP status code
# ---------------------------------------------------------------------------

_API_ERROR_STATUS_RE = re.compile(r"Google API error (\d+)")


def _is_404_error(exc: Exception) -> bool:
    """Return True only when *exc* carries an actual HTTP 404 status code.

    A plain ``"404" in str(e)`` check fires on any error message that happens
    to contain the digits "404", including thread IDs, error detail text, or
    other status codes whose decimal representation contains "404" as a
    substring (e.g. a hypothetical "40400").  We instead parse the status code
    that :class:`~hachi.integrations.google.client.GoogleHTTPClient` embeds
    at the start of its RuntimeError messages (``"Google API error <N> for …"``).
    """
    match = _API_ERROR_STATUS_RE.search(str(exc))
    if match:
        return int(match.group(1)) == 404
    return False
