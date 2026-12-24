"""No answer about the settings holds a password from them."""

from __future__ import annotations

import pytest

from hachi.core.config import load_effective_config
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

SECRET = "header-password"
MORE = f"""[providers.second]
kind = "openai-compatible"
model = "big"
base_url = "https://second.example/v1"
headers = {{ Authorization = "Bearer {SECRET}" }}
[mcp_servers.notes]
url = "https://notes.example/mcp"
headers = {{ Authorization = "Bearer {SECRET}" }}
env = {{ NOTES_TOKEN = "{SECRET}" }}
[capabilities.gmail]
enabled = false
secret_ref = "{SECRET}"
"""


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/config", None),
        ("PUT", "/config/provider", {"provider": {"model": "newer"}}),
        ("PUT", "/config/permissions", {"permissions": {"ask_before": {"delete_files": True}}}),
        ("PUT", "/config/memory", {"memory": {"enable_session_history": True}}),
        ("PUT", "/config/limits", {"daily_cap_usd": 5}),
    ],
)
def test_the_answer_names_the_headers_and_hides_their_values(
    chosen: ModelServer, method: str, path: str, body: dict[str, object] | None
) -> None:
    """BB-629: only GET hid the values, and a save of anything answered with all of them."""
    configure(chosen, "openai-compatible", "mine", more=MORE)

    with run_gateway() as gateway:
        answer = gateway.http.request(method, path, json=body)

    assert answer.status_code == 200, answer.text
    assert SECRET not in answer.text
    assert '"ours"' not in answer.text
    settings = answer.json()
    assert settings["provider"]["headers"] == {"X-Tenant": "***"}
    assert settings["mcp_servers"]["notes"]["headers"] == {"Authorization": "***"}
    saved = load_effective_config()
    assert saved.provider.headers == {"X-Tenant": "ours"}
    assert saved.providers["second"].headers == {"Authorization": f"Bearer {SECRET}"}
