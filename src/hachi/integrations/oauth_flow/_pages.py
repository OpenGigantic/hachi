"""The HTML pages the OAuth callback returns to the browser."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# HTML helpers for the callback page
# ---------------------------------------------------------------------------


def _callback_html_ok(connector_id: str) -> str:
    """Return the success HTML page.

    The connector_id is safe to embed: it is sourced from the server-side
    state store (not the query string) and must be a known registry slug.
    """
    # Escape just in case (should only ever be an alphanumeric slug).
    safe_id = connector_id.replace('"', "").replace("'", "").replace("<", "").replace(">", "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Connected</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:60px;">
<h2 style="color:#4CAF50;">Connected successfully!</h2>
<p>You can close this window and return to Hachi.</p>
<script>
try {{
  window.opener && window.opener.postMessage(
    {{ type: "hachi_oauth_done", id: "{safe_id}", ok: true }},
    "*"
  );
}} catch(_) {{}}
window.close();
</script>
</body>
</html>
"""


def _callback_html_error(connector_id: str, message: str) -> str:
    """Return the error HTML page.

    Neither connector_id nor message is interpolated raw; both are sanitized.
    The message is displayed to the user but NOT injected into the postMessage
    payload to avoid any reflected-XSS vector.
    """
    safe_id = connector_id.replace('"', "").replace("'", "").replace("<", "").replace(">", "")
    # Sanitize for HTML display only: escape <, >, &, "
    safe_msg = (
        message.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Connection failed</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:60px;">
<h2 style="color:#F44336;">Connection failed</h2>
<p>{safe_msg}</p>
<p style="margin-top:24px;"><a href="javascript:window.close()">Close this window</a></p>
<script>
try {{
  window.opener && window.opener.postMessage(
    {{ type: "hachi_oauth_done", id: "{safe_id}", ok: false,
       message: "OAuth error. See Hachi integrations settings." }},
    "*"
  );
}} catch(_) {{}}
</script>
</body>
</html>
"""
