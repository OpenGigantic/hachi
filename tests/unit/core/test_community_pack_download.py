"""Community skill packs download from GitHub, which redirects its archive links."""

from __future__ import annotations

import io
import re
import socket
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.skills import install_pack

SKILL = b"::node[demo]\n->[:role=skill]\n::dense\ndemo\n"


def _archive(kind: str) -> bytes:
    buffer = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("skills-main/demo.og", SKILL)
        return buffer.getvalue()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        member = tarfile.TarInfo("skills-main/demo.og")
        member.size = len(SKILL)
        tf.addfile(member, io.BytesIO(SKILL))
    return buffer.getvalue()


# Every name here is a branch or tag of the fake repository, in the forms GitHub accepts.
REFS = {"main", "refs/heads/main", "v1.2.0", "refs/tags/v1.2.0", "release/2.x", "fix.zip"}
ADDRESSES = {"github.com": "140.82.112.3", "codeload.github.com": "140.82.112.9"}


def _github(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
    """Answer the way GitHub does: github.com redirects, and codeload serves the file."""
    host, path = request.headers["host"], request.url.path
    if request.url.host != ADDRESSES[host]:
        return httpx.Response(421, request=request)
    archive = re.fullmatch(r"/alice/skills/archive/(.+)\.(tar\.gz|zip)", path)
    if host == "github.com" and archive:
        location = f"https://codeload.github.com/alice/skills/{archive[2]}/{archive[1]}"
        return httpx.Response(302, headers={"location": location}, request=request)
    served = re.fullmatch(r"/alice/skills/(tar\.gz|zip)/(.+)", path)
    if host == "codeload.github.com" and served and served[2] in REFS:
        return httpx.Response(200, content=_archive(served[1]), request=request)
    return httpx.Response(404, request=request)


@pytest.fixture(autouse=True)
def _network(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(host: str, *_: Any, **__: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ADDRESSES[host], 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _github)


@pytest.mark.parametrize(
    "spec",
    [
        "alice/skills",
        "alice/skills@v1.2.0",
        "alice/skills@release/2.x",
        "alice/skills@fix.zip",
        "https://github.com/alice/skills/archive/refs/heads/main.tar.gz",
        "https://github.com/alice/skills/archive/refs/tags/v1.2.0.zip",
    ],
)
def test_a_github_pack_installs(tmp_path: Path, spec: str) -> None:
    """BB-1451: the download follows no redirect, so it has to ask the host that serves the file."""
    pack = install_pack(spec, tmp_path)

    assert pack.file_count == 1
    assert (pack.installed_path / "demo.og").read_bytes() == SKILL


def test_the_download_host_is_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(ADDRESSES, "codeload.github.com", "10.0.0.7")

    with pytest.raises(ValueError, match="blocked by security policy"):
        install_pack("alice/skills", tmp_path)
