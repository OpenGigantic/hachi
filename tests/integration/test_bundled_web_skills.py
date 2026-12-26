"""The skills that ship with Hachi reach their web address without a setting (BB-1100)."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.gateway.skill_library import load_skill_library
from hachi.integrations.rest_adapter import UniversalRestAdapter

_WEATHER = Path("general/weather.og")


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Answer each request of a web tool without a network, and collect it."""
    requests: list[httpx.Request] = []

    def resolve(*_args: object, **_kwargs: object) -> list[Any]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
        ]

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.delenv("HACHI_REST_ALLOWLIST", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("hachi.integrations.rest_adapter.httpx.Client", client)
    return requests


def _offer(skills_dir: Path) -> ToolRegistry:
    """Return the web tools of a session whose user has *skills_dir*."""
    registry = ToolRegistry()
    adapter = UniversalRestAdapter(registry)
    for node in load_skill_library(skills_dir).get_all_nodes():
        adapter.register_node_apis(node)
    return registry


def _call(registry: ToolRegistry, tool: str, **words: object) -> str:
    return str(registry.execute(ToolCall(id="1", name=tool, input=words)))


def _own_copy(skills_dir: Path, old: str, new: str) -> Path:
    """Save the bundled weather skill in the user's folder, with a change."""
    bundled = Path(__file__).parents[2] / "src/hachi/default_skills" / _WEATHER
    text = bundled.read_text("utf-8")
    assert old in text
    copy = skills_dir / _WEATHER
    copy.parent.mkdir(parents=True)
    copy.write_text(text.replace(old, new), encoding="utf-8")
    return skills_dir


def test_each_bundled_web_tool_reaches_its_address(
    tmp_path: Path, sent: list[httpx.Request]
) -> None:
    nodes = [node for node in load_skill_library(tmp_path).get_all_nodes() if node.api_defs]
    registry = _offer(tmp_path)

    for node in nodes:
        for tool, api in node.api_defs.items():
            words = dict.fromkeys(json.loads(api["schema"]), "1")
            assert "Blocked" not in _call(registry, tool, **words)

    assert len(sent) == sum(len(node.api_defs) for node in nodes) >= 15


def test_no_bundled_web_tool_sends_a_secret(tmp_path: Path) -> None:
    """A secret has to wait for the setting, so such a tool can't be one of these."""
    tools = [a for n in load_skill_library(tmp_path).get_all_nodes() for a in n.api_defs.values()]

    for tool in tools:
        assert "{" not in "".join(json.loads(tool.get("headers", "{}")).values())


def test_the_users_copy_of_a_bundled_skill_works_too(
    tmp_path: Path, sent: list[httpx.Request]
) -> None:
    """Setup copies the bundled skills, and people change the texts in them."""
    registry = _offer(_own_copy(tmp_path, "3. ", "3. Be brief. "))

    _call(registry, "fetch_weather", location="Chennai")

    assert [request.headers["host"] for request in sent] == ["wttr.in"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("https://wttr.in/", "https://weather.example.com/"),
        ("https://wttr.in/", "https://wttr.in/other/"),
        ("method=GET", "method=POST"),
        ("core_weather", "my_weather"),
    ],
    ids=["other server", "other path", "other method", "other skill"],
)
def test_any_other_request_still_needs_the_setting(
    tmp_path: Path, sent: list[httpx.Request], old: str, new: str
) -> None:
    """BB-53: a skill from somewhere else can name any address."""
    copy = _own_copy(tmp_path, old, new) / _WEATHER
    registry = ToolRegistry()
    [node] = [n for n in load_skill_library(tmp_path).get_all_nodes() if n.source_file == str(copy)]
    UniversalRestAdapter(registry).register_node_apis(node)

    answer = _call(registry, "fetch_weather", location="Chennai")

    assert "HACHI_REST_ALLOWLIST" in answer
    assert sent == []


@pytest.mark.parametrize("hosts", ["api.example.com", "none"])
def test_a_list_of_the_user_counts_alone(
    tmp_path: Path, sent: list[httpx.Request], monkeypatch: pytest.MonkeyPatch, hosts: str
) -> None:
    monkeypatch.setenv("HACHI_REST_ALLOWLIST", hosts)

    assert "HACHI_REST_ALLOWLIST" in _call(_offer(tmp_path), "fetch_weather", location="Chennai")
    assert sent == []


@pytest.mark.parametrize(
    ("tool", "words", "address"),
    [
        ("translate_text", {"text": "salt & pepper", "source": "en", "target": "de"},
         "/get?q=salt%20%26%20pepper&langpair=en|de"),
        ("translate_text", {"text": "C++ or C#?", "source": "en", "target": "de"},
         "/get?q=C%2B%2B%20or%20C%23%3F&langpair=en|de"),
        ("fetch_wiki_summary", {"title": "100% Wolf"}, "/api/rest_v1/page/summary/100%25%20Wolf"),
        ("fetch_wiki_summary", {"title": "C#?"}, "/api/rest_v1/page/summary/C%23%3F"),
        ("fetch_weather", {"location": "New%20York"}, "/New%20York?format=j1"),
        ("get_npm_package", {"package": "@types/node"}, "/@types/node/latest"),
        ("get_go_module_latest", {"module": "github.com/gin-gonic/gin"},
         "/github.com/gin-gonic/gin/@latest"),
    ],
)  # fmt: skip
def test_words_with_special_characters_arrive_whole(
    tmp_path: Path, sent: list[httpx.Request], tool: str, words: dict[str, str], address: str
) -> None:
    """BB-1101: `salt & pepper` was translated as `salt`, because the address ended at the `&`."""
    _call(_offer(tmp_path), tool, **words)

    [request] = sent
    assert request.url.raw_path.decode().replace("%7C", "|") == address


def test_a_key_in_the_address_is_not_sent(tmp_path: Path, sent: list[httpx.Request]) -> None:
    """BB-1102: Hachi removed keys only from the parameters that it added itself."""
    key = "sk-ant-api03-" + "a1B2" * 20

    _call(_offer(tmp_path), "translate_text", text=f"key {key}", source="en", target="de")

    [request] = sent
    assert key not in str(request.url)
