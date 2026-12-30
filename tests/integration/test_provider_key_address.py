"""A provider's text and key go to the address in its settings, and to no other (BB-1434)."""

from __future__ import annotations

import io
import json
import os
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.cli.wizard import run_guided_setup
from hachi.core.agent import SubAgentRuntime
from hachi.core.config import (
    get_hachi_paths,
    key_variable_for,
    load_effective_config,
    probe_provider_connection,
)
from hachi.core.llm import LLMNotConfiguredError, ToolCall, create_llm_client
from hachi.core.security import create_default_secret_store
from hachi.gateway import provider_admin
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import OWN_KEY, SECRET, ModelServer
from tests.integration.test_chat_provider import MAY_READ, image  # noqa: F401

Boot = Callable[[], AgentSession]
ELSEWHERE = "https://93.184.216.34"


def _save(settings: str) -> None:
    path = get_hachi_paths().global_config_toml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings + '[memory]\nbackend = "fts5_only"\n', encoding="utf-8")


def _provider(kind: str, address: str, *keys: str, section: str = "provider") -> str:
    lines = [f"[{section}]", f'kind = "{kind}"', 'model = "claude-haiku-4-5"', *keys]
    return "\n".join([*lines, f'base_url = "{address}"' if address else "", ""])


@pytest.fixture(params=["with-the-vendor-key", "without-it"])
def environment(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment, with and without a key for Anthropic itself."""
    if request.param == "without-it":
        monkeypatch.delenv("ANTHROPIC_API_KEY")


@pytest.mark.parametrize("path", ["", "/", "/v1"])
def test_chat_goes_to_the_address_in_the_settings(
    decoy: ModelServer, environment: None, chosen: ModelServer, boot: Boot, path: str
) -> None:
    """BB-1434: chat for a company's own server went to Anthropic, with that server's key."""
    _save(_provider("anthropic", chosen.url + path, 'api_key_env = "CHOSEN_KEY"'))

    boot().chat(SECRET)

    assert decoy.requests == []
    assert chosen.chats == [("claude-haiku-4-5", OWN_KEY)]


def test_an_image_goes_to_the_address_of_the_second_provider(
    decoy: ModelServer,
    environment: None,
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    second = start_server()
    chat = f'[provider]\nkind = "ollama"\nmodel = "gemma"\nbase_url = "{chosen.url}/v1"\n'
    more = _provider("anthropic", second.url, 'api_key_env = "CHOSEN_KEY"', section="providers.b")
    _save(chat + MAY_READ + "[routing]\nauto = true\n" + more)
    call = ToolCall(id="t1", name="view_image", input={"path": str(image)})

    boot().loop.registry.execute(call)

    assert decoy.requests == []
    assert [request["key"] for request in second.requests] == [OWN_KEY]


@pytest.mark.parametrize(
    "keys",
    [
        pytest.param((), id="no-key"),
        pytest.param(('api_key_env = "UNSET_KEY"',), id="a-missing-key"),
        pytest.param(
            # The web chat records the vendor's variable next to the key it stored.
            ('api_key_ref = "provider.x.api_key"', 'api_key_env = "ANTHROPIC_API_KEY"'),
            id="a-stored-key-that-is-gone",
        ),
    ],
)
def test_the_vendors_key_stays_away_from_another_address(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, keys: tuple[str, ...]
) -> None:
    """BB-1434: nothing is sent, and the message names the setting for the key."""
    _save(_provider("anthropic", chosen.url, *keys))

    with pytest.raises(LLMNotConfiguredError, match="api_key_env"):
        boot().loop.llm_client.generate([])

    assert (decoy.requests, chosen.requests) == ([], [])


@pytest.mark.parametrize("kind", ["openai-compatible", "groq"])
def test_a_key_that_is_gone_is_not_replaced_by_the_vendors_key(
    decoy: ModelServer, kind: str
) -> None:
    provider = {"kind": kind, "model": "m", "base_url": "http://127.0.0.1:1/v1"}
    names = {"openai-compatible": "OPENAI_API_KEY", "groq": "GROQ_API_KEY"}
    keys = {"api_key_ref": "provider.x.api_key", "api_key_env": names[kind]}

    client = create_llm_client({**provider, **keys}, secret_store=create_default_secret_store())

    assert not client.api_key  # type: ignore[attr-defined]  # both kinds build this client


@pytest.mark.parametrize("variable", ["GEMINI_API_KEY", "GOOGLE_AI_API_KEY"])
@pytest.mark.parametrize("keys", [(), ('api_key_env = "UNSET_KEY"',)], ids=["no-key", "missing"])
def test_googles_key_stays_away_from_another_address(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    keys: tuple[str, ...],
) -> None:
    """BB-590: a Gemini provider at another address got the key from the environment."""
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv(variable, "key-of-google")
    _save(_provider("gemini", f"{chosen.url}/v1", *keys))

    boot().chat(SECRET)

    assert {key for _model, key in chosen.chats} == {""}
    assert decoy.requests == []


@pytest.mark.parametrize("variable", ["GEMINI_API_KEY", "GOOGLE_AI_API_KEY"])
def test_google_gets_its_key_from_either_variable(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv(variable, "key-of-google")

    client = create_llm_client({"kind": "gemini", "model": "gemini-2.5-flash"})

    assert client.api_key == "key-of-google"  # type: ignore[attr-defined]


def test_a_named_key_wins_at_the_vendors_own_address(
    decoy: ModelServer, boot: Boot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1434: the key of a second Anthropic account was ignored."""
    monkeypatch.setenv("WORK_KEY", "key-for-work")
    _save(_provider("anthropic", "", 'api_key_env = "WORK_KEY"'))

    boot().chat(SECRET)

    assert [key for _model, key in decoy.chats] == ["key-for-work"]


def test_a_sub_agent_with_its_own_model_stays_at_the_address(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    client = create_llm_client(
        {"kind": "anthropic", "model": "m", "base_url": chosen.url, "api_key_env": "CHOSEN_KEY"}
    )

    SubAgentRuntime(role="analyst", task=SECRET, llm_client=client, model="claude-haiku-4-5").run()

    assert decoy.requests == []
    assert {request["key"] for request in chosen.requests} == {OWN_KEY}


@pytest.mark.parametrize("kind", ["anthropic", "openai-compatible", "groq"])
def test_setup_does_not_send_the_vendors_key_to_another_address(
    decoy: ModelServer, chosen: ModelServer, kind: str
) -> None:
    """BB-1434: the check of an address sent it the key that the vendor had issued."""
    assert probe_provider_connection(kind=kind, base_url=chosen.url).ok
    assert probe_provider_connection(kind=kind, base_url=chosen.url, api_key_env="CHOSEN_KEY").ok

    assert [request["key"] for request in chosen.requests] == ["", OWN_KEY]


def test_the_wizard_does_not_send_the_vendors_key_to_a_server_without_one(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1434: a local server received ``OPENAI_API_KEY`` when setup checked its address."""
    # The address, the model, no key, and the defaults after them.
    answers = iter([f"{chosen.url}/v1", "m", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_args, **_kwargs: next(answers, ""))

    run_guided_setup(
        console=Console(file=io.StringIO()),
        provider="custom",
        tier="sandbox",
        interactive_arrows=False,
    )

    assert [(r["body"], r["key"]) for r in chosen.requests] == [("/v1/models", "")]


def test_doctor_does_not_send_the_vendors_key_to_another_address(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    keys = ('api_key_ref = "provider.x.api_key"', 'api_key_env = "ANTHROPIC_API_KEY"')
    _save(_provider("anthropic", chosen.url, *keys))

    result = CliRunner().invoke(app, ["doctor", "--live", "--json"])

    assert json.loads(result.output)["provider_live_probe"]["ok"]
    assert [request["key"] for request in chosen.requests] == [""]


def test_the_web_test_sends_a_key_to_its_own_vendor(
    decoy: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1434: the Test button sent the key for Groq to OpenAI."""
    look_up = socket.getaddrinfo

    def answer(host: str, *args: Any, **options: Any) -> Any:
        return look_up("93.184.216.10" if host == "api.groq.com" else host, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", answer)
    _save(_provider("groq", "", 'api_key_env = "GROQ_API_KEY"'))

    provider_admin.test_connection("__primary__")

    # The request goes to the address that the name had when it was checked.
    assert [request["body"] for request in decoy.requests] == ["93.184.216.10:443"]


def test_the_web_test_calls_the_address_in_the_settings(decoy: ModelServer) -> None:
    """BB-1434: the Test button sent a key typed for another server to Anthropic."""
    _save(_provider("anthropic", ELSEWHERE, 'api_key_env = "CHOSEN_KEY"'))
    typed = {"kind": "anthropic", "base_url": ELSEWHERE, "api_key": "typed-key"}

    provider_admin.test_connection("__primary__")
    provider_admin.probe_provider(typed)
    unnamed = provider_admin.probe_provider({"kind": "anthropic", "base_url": ELSEWHERE})

    assert [request["body"] for request in decoy.requests] == ["93.184.216.34:443"] * 2
    assert unnamed["detail"] == "no API key configured"


@pytest.mark.parametrize(
    ("kind", "address", "key"),
    [
        pytest.param("anthropic", "", "key-of-another-provider", id="anthropic"),
        # Chats use the server in ANTHROPIC_BASE_URL also when the settings name Anthropic's own.
        pytest.param(
            "anthropic", "https://api.anthropic.com/v1", "key-of-another-provider", id="named"
        ),
        # OPENAI_API_KEY belongs to OpenAI, so chats don't send it to another server (BB-334).
        pytest.param("openai-compatible", "", "", id="openai-compatible"),
    ],
)
def test_doctor_checks_the_server_that_chats_use(
    decoy: ModelServer, boot: Boot, kind: str, address: str, key: str
) -> None:
    """BB-446: behind a company's gateway, doctor said that a key which works is wrong."""
    _save(_provider(kind, address))

    result = CliRunner().invoke(app, ["doctor", "--live", "--json"])
    boot().chat(SECRET)

    assert json.loads(result.output)["provider_live_probe"]["ok"]
    assert decoy.requests[0]["body"] == "/v1/models"
    assert {request["key"] for request in decoy.requests} == {key}


def test_setup_checks_the_server_that_chats_use(decoy: ModelServer) -> None:
    """BB-446: setup refused a good key, because it asked Anthropic about it."""
    probe = probe_provider_connection(kind="anthropic", api_key="typed-key")

    assert probe.ok
    assert [(r["body"], r["key"]) for r in decoy.requests] == [("/v1/models", "typed-key")]


def test_the_web_test_checks_the_server_that_chats_use(
    decoy: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Test button sent a company's key to OpenAI, whose address only stands in for it."""
    monkeypatch.setenv("OPENAI_BASE_URL", "https://93.184.216.77/v1")
    _save(_provider("openai-compatible", "", 'api_key_env = "CHOSEN_KEY"'))
    saved = {"kind": "openai-compatible", "name": "__primary__"}

    provider_admin.test_connection("__primary__")
    provider_admin.probe_provider(saved)
    moved = provider_admin.probe_provider({**saved, "base_url": "https://api.openai.com/v1"})

    assert [request["body"] for request in decoy.requests] == ["93.184.216.77:443"] * 2
    assert moved["detail"] == "no API key configured"


@pytest.fixture
def vendor_key(monkeypatch: pytest.MonkeyPatch) -> Callable[[], tuple[str | None, str | None]]:
    """Save a key for OpenAI, and return a function that reads it in both places."""
    store = create_default_secret_store()
    store.set("OPENAI_API_KEY", "key-for-openai")
    monkeypatch.setenv("OPENAI_API_KEY", "key-for-openai")
    return lambda: (os.environ.get("OPENAI_API_KEY"), store.get("OPENAI_API_KEY"))


def _change_provider(http: TestClient, provider: dict[str, Any]) -> None:
    http.put("/config/provider", json={"provider": provider}).raise_for_status()


def _run_setup(http: TestClient, provider: dict[str, Any]) -> None:
    plan = {"tier": "recommended", "answers": {"provider": provider}}
    http.post("/setup/apply", json={"plan": plan}).raise_for_status()


@pytest.mark.parametrize("save", [_change_provider, _run_setup], ids=["settings", "setup"])
def test_a_key_for_another_server_does_not_replace_the_vendors_key(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    monkeypatch: pytest.MonkeyPatch,
    vendor_key: Callable[[], tuple[str | None, str | None]],
    save: Callable[[TestClient, dict[str, Any]], None],
) -> None:
    """The key for OpenAI was gone, and OpenAI got the other server's key later."""
    _save(_provider("openai-compatible", "", 'api_key_env = "OPENAI_API_KEY"'))
    provider = {"kind": "openai-compatible", "model": "m", "base_url": f"{chosen.url}/v1"}

    with run_gateway() as gateway:
        save(gateway.http, {**provider, "api_key": "typed-key"})

    assert vendor_key() == ("key-for-openai", "key-for-openai")
    _forget_typed_keys(monkeypatch)
    boot().chat("Hello")
    assert {key for _model, key in chosen.chats} == {"typed-key"}


def _run_wizard(
    monkeypatch: pytest.MonkeyPatch, provider: str, *steps: str | Callable[[], str]
) -> str:
    """Answer the questions of the terminal wizard, the last ones with their defaults."""
    answers = iter(steps)

    def _answer(*_args: object, **_options: object) -> str:
        step = next(answers, "")
        return step if isinstance(step, str) else step()

    monkeypatch.setattr("rich.prompt.Prompt.ask", _answer)
    monkeypatch.setattr("rich.prompt.Confirm.ask", lambda *_args, **_options: True)
    output = io.StringIO()
    run_guided_setup(
        console=Console(file=output, width=200),
        provider=provider,
        model="m",
        tier="sandbox",
        interactive_arrows=False,
    )
    return output.getvalue()


def test_the_wizard_keeps_the_vendors_key_when_another_server_rejects_one(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    monkeypatch: pytest.MonkeyPatch,
    vendor_key: Callable[[], tuple[str | None, str | None]],
) -> None:
    """To try again deleted the key for OpenAI, and the next key took its name."""
    chosen.raw = (401, {}, "{}")

    def _accept_from_now_on() -> str:
        chosen.raw = None
        return "good-key"

    # The address, the model, a wrong key, "Try again", and a good key.
    output = _run_wizard(
        monkeypatch, "custom", f"{chosen.url}/v1", "m", "wrong-key", "1", _accept_from_now_on
    )

    assert vendor_key() == ("key-for-openai", "key-for-openai")
    assert "OPENAI_API_KEY" not in output
    _forget_typed_keys(monkeypatch)
    boot().chat("Hello")
    assert {key for _model, key in chosen.chats} == {"good-key"}


def _forget_typed_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty the environment of the keys that Hachi saved, as a restart does."""
    for name in [name for name in os.environ if name.startswith("HACHI_SERVER_")]:
        monkeypatch.delenv(name)


def _save_key_of(server: ModelServer) -> str:
    """Set up *server* with a key, and return the name that the key was saved under."""
    provider = {"kind": "openai-compatible", "model": "m", "base_url": f"{server.url}/v1"}
    with run_gateway() as gateway:
        _change_provider(gateway.http, {**provider, "api_key": "key-of-the-first"})
    name = load_effective_config().provider.api_key_env
    assert name
    return name


def test_a_server_never_gets_the_key_of_another_one(
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Boot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """You skipped the key in the wizard, and the second server got the one for the first."""
    second = start_server()
    name = _save_key_of(chosen)

    output = _run_wizard(monkeypatch, "openai-compatible", f"{second.url}/v1", "", "")

    assert "Skipped key entry" in output
    assert os.environ[name] == "key-of-the-first"
    boot().chat("Hello")
    assert {key for _model, key in second.chats} == {""}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("https://llm.example.com/team-a/v1", "https://llm.example.com/team-b/v1"),
        ("https://llm.example.com/v1", "https://llm-example.com/v1"),
        ("https://llm.example.com/v1", "http://llm.example.com/v1"),
        ("https://münchen.example/v1", "https://mönchen.example/v1"),
        ("https://日本.example/v1", "https://中国.example/v1"),
        ("llm.example.com/v1", "llm.example.org/v1"),
    ],
)
def test_each_address_has_a_key_name_of_its_own(first: str, second: str) -> None:
    """One company server with a path for each team got the key of the other team."""
    names = [key_variable_for("openai-compatible", address) for address in (first, second)]

    assert names[0] != names[1]
    assert all(re.fullmatch(r"HACHI_SERVER_[A-Z0-9_]+_API_KEY", name) for name in names)


def test_an_address_keeps_its_key_name_in_another_spelling() -> None:
    addresses = ("https://LLM.example.com/v1", "https://llm.example.com/v1/")

    assert len({key_variable_for("openai-compatible", address) for address in addresses}) == 1


def test_a_rejected_key_deletes_no_key_of_another_server(
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second = start_server()
    second.raw = (401, {}, "{}")
    name = _save_key_of(chosen)

    # The address, the model, a wrong key, "Try again", no key, and "Continue without checking".
    _run_wizard(monkeypatch, "custom", f"{second.url}/v1", "m", "wrong-key", "1", "", "3")

    assert create_default_secret_store().get(name) == "key-of-the-first"


def test_a_key_that_you_set_as_the_wizard_says_is_used(
    chosen: ModelServer, boot: Boot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hachi never read it from the keychain, because the settings didn't refer to it."""
    output = _run_wizard(monkeypatch, "openai-compatible", f"{chosen.url}/v1", "", "")
    advice = re.search(r"hachi secrets --set (\w+)=", output)
    assert advice

    result = CliRunner().invoke(app, ["secrets", "--set", f"{advice[1]}=set-later"])

    assert result.exit_code == 0
    _forget_typed_keys(monkeypatch)
    boot().chat("Hello")
    assert {key for _model, key in chosen.chats} == {"set-later"}
