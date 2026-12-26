"""Chat, images, and sub-agents reach only a provider that the settings name (BB-1366).

Each test boots a real session. The user's providers and the decoys are model servers on
this machine, and every key and address in the environment belongs to a decoy.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.core.security import generate_permissions_og
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import OWN_KEY, SECRET, ModelServer, configure

Boot = Callable[[], AgentSession]
CLOUD_KEY = "key-of-the-cloud-provider"
MAY_READ = '[permissions]\ntier = "guided"\n'
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def cloud(start_server: Callable[[], ModelServer], monkeypatch: pytest.MonkeyPatch) -> ModelServer:
    """The server of a second provider that a test can name in ``[providers]``."""
    monkeypatch.setenv("CLOUD_KEY", CLOUD_KEY)
    return start_server()


def _cloud_section(server: ModelServer) -> str:
    return (
        '[providers.cloud]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CLOUD_KEY"\n'
    )


@pytest.fixture
def image(isolated_hachi_home: Path) -> Path:
    """An image in a folder that the guided tier may read."""
    folder = isolated_hachi_home / "pictures"
    folder.mkdir()
    rules = generate_permissions_og("guided", [str(folder)])
    permissions = get_hachi_paths().permissions_file
    permissions.parent.mkdir(parents=True, exist_ok=True)
    permissions.write_text(rules, encoding="utf-8")
    (folder / "pixel.png").write_bytes(PIXEL)
    return folder / "pixel.png"


def _use_tool(session: AgentSession, name: str, **arguments: str) -> str:
    return str(session.loop.registry.execute(ToolCall(id="t1", name=name, input=arguments)))


# Each name but the last looks like another provider's model.
@pytest.mark.parametrize(
    ("kind", "model"),
    [
        ("ollama", "gpt-oss:20b"),
        ("openai-compatible", "claude-haiku-4-5"),
        ("openai-compatible", "gemini-2.5-flash"),
        ("groq", "gemini-2.5-pro"),
        ("deepseek", "deepseek-chat"),
    ],
)
def test_chat_goes_to_the_configured_provider_whatever_the_model_is_called(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, kind: str, model: str
) -> None:
    """BB-1366: chat went to the vendor that the model's name suggests."""
    configure(chosen, kind, model)

    boot().chat(f"Please remember this. {SECRET}")

    assert decoy.requests == []
    assert chosen.chats == [(model, OWN_KEY)]


@pytest.mark.parametrize(
    "routing",
    [
        '[routing]\ndefault_model = "claude-haiku-4-5"\n',
        "[routing]\nauto = true\n",
        '[routing]\ndefault_model = "llama3.1:8b"\n',
        '[routing]\ndefault_model = "llama3.1:8b"\nauto = true\n',
        '[routing.capabilities]\nreasoning = ["claude-opus-4-8", "gpt-4o", "gemini-2.5-pro"]\n',
    ],
    ids=["default-model", "auto", "own-default", "own-default-auto", "capabilities"],
)
def test_routing_cannot_send_chat_to_a_provider_that_is_not_configured(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, routing: str
) -> None:
    """BB-1366: a key in the environment made its provider a candidate."""
    configure(chosen, more=routing)

    boot().chat(f"Please remember this. {SECRET}")

    assert decoy.requests == []
    assert chosen.chats == [("llama3.1:8b", OWN_KEY)]


def test_an_unusable_default_model_leaves_the_users_own_model(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1366: the router must not pick a third model that the user never named."""
    configure(chosen, "anthropic", "claude-opus-4-8", more='[routing]\ndefault_model = "gpt-4o"\n')
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)

    boot().chat(f"Please remember this. {SECRET}")

    assert decoy.requests == []
    assert [model for model, _key in chosen.chats] == ["claude-opus-4-8"]


def test_a_second_provider_of_the_same_kind_does_not_replace_the_first(
    decoy: ModelServer, chosen: ModelServer, cloud: ModelServer, boot: Boot
) -> None:
    """BB-1366: chat for a local server went to the OpenAI account in ``[providers]``."""
    configure(chosen, "openai-compatible", "qwen3", more=_cloud_section(cloud))

    boot().chat(f"Please remember this. {SECRET}")

    assert (decoy.requests, cloud.requests) == ([], [])
    assert chosen.chats == [("qwen3", OWN_KEY)]


@pytest.mark.parametrize("kind", ["openai-compatible", "deepseek"])
def test_default_model_sends_chat_to_the_configured_provider_that_serves_it(
    decoy: ModelServer, chosen: ModelServer, cloud: ModelServer, boot: Boot, kind: str
) -> None:
    routing = '[routing]\ndefault_model = "gpt-4o"\n'
    configure(chosen, kind, "qwen3", more=routing + _cloud_section(cloud))

    boot().chat(f"Please remember this. {SECRET}")

    assert decoy.requests == []
    assert chosen.chats == []
    assert cloud.chats == [("gpt-4o", CLOUD_KEY)]


@pytest.mark.parametrize("auto", ["true", "false"])
def test_an_image_never_goes_to_a_provider_that_is_not_configured(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, image: Path, auto: str
) -> None:
    """BB-1366: automatic routing sent images to whichever vendor had a key."""
    configure(chosen, more=f'[routing]\ndefault_model = "llama3.1:8b"\nauto = {auto}\n{MAY_READ}')

    result = _use_tool(boot(), "view_image", path=str(image))

    assert decoy.requests == []
    assert "[providers]" in result
    assert "routing.capabilities" in result


def test_an_image_goes_to_a_configured_provider_that_can_read_it(
    decoy: ModelServer, chosen: ModelServer, cloud: ModelServer, boot: Boot, image: Path
) -> None:
    configure(chosen, more="[routing]\nauto = true\n" + MAY_READ + _cloud_section(cloud))

    result = _use_tool(boot(), "view_image", path=str(image))

    assert decoy.requests == []
    assert cloud.models == {"gpt-4o"}
    assert "Vision analysis" in result


def test_an_image_for_a_second_anthropic_provider_has_anthropics_format(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-1366: the second provider's name in the registry is not its kind."""
    second = (
        '[routing.capabilities]\nvision = ["claude-opus-4-8"]\n[providers.second]\n'
        'kind = "anthropic"\nmodel = "claude-opus-4-8"\n'
    )
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    configure(chosen, "anthropic", "a-model-without-vision", more=MAY_READ + second)

    result = _use_tool(boot(), "view_image", path=str(image))

    assert "Vision analysis" in result
    [request] = chosen.requests
    assert request["model"] == "claude-opus-4-8"
    assert '"media_type":"image/png"' in request["body"].replace(" ", "")
    assert "image_url" not in request["body"]


@pytest.mark.parametrize("model", ["", "claude-haiku-4-5"])
def test_a_sub_agent_stays_with_the_configured_provider(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, model: str
) -> None:
    configure(chosen)
    session = boot()

    _use_tool(session, "delegate_task", role="analyst", task=SECRET, model=model)

    assert decoy.requests == []
    assert chosen.models == {model or "llama3.1:8b"}


def test_with_no_provider_set_the_first_key_found_picks_it(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first run works from a key alone, and later calls stay with that provider."""
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OWN_KEY)

    boot().chat(f"Please remember this. {SECRET}")

    assert decoy.requests == []
    assert chosen.chats == [("claude-haiku-5-5", OWN_KEY)]
