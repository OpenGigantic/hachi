"""Tests for telling the processes of the app from all others."""

from __future__ import annotations

from benchmarks.desktop.processes import Process, Role, attribute

LAUNCHD = 1
TERMINAL = 50
APP = 100
GATEWAY = 110
WEBKIT = "/System/Library/Frameworks/WebKit.framework/XPCServices/com.apple.WebKit"


def test_webkit_helpers_belong_to_the_app_that_is_responsible_for_them() -> None:
    processes = [
        Process(APP, TERMINAL, APP, "/Hachi.app/Contents/MacOS/hachi-desktop"),
        Process(101, LAUNCHD, APP, f"{WEBKIT}.WebContent.xpc/com.apple.WebKit.WebContent"),
        Process(102, LAUNCHD, APP, f"{WEBKIT}.GPU.xpc/com.apple.WebKit.GPU"),
        Process(103, LAUNCHD, APP, f"{WEBKIT}.Networking.xpc/com.apple.WebKit.Networking"),
        Process(104, LAUNCHD, APP, "/System/Library/SetStoreUpdateService"),
        # The same helpers of an app that a shell started, and of Safari.
        Process(201, LAUNCHD, TERMINAL, f"{WEBKIT}.WebContent.xpc/com.apple.WebKit.WebContent"),
        Process(202, LAUNCHD, 300, f"{WEBKIT}.GPU.xpc/com.apple.WebKit.GPU"),
    ]

    roles = attribute(processes, APP, GATEWAY)

    assert roles == {
        APP: Role.APP,
        101: Role.CONTENT,
        102: Role.GPU,
        103: Role.NETWORK,
        104: Role.OTHER,
    }


def test_the_gateway_and_what_it_starts_are_counted_once_and_apart() -> None:
    processes = [
        Process(APP, TERMINAL, APP, "hachi-desktop"),
        Process(GATEWAY, APP, APP, "python hachi serve"),
        Process(111, GATEWAY, APP, "node an-mcp-server"),
        Process(112, 111, APP, "a-tool"),
    ]

    roles = attribute(processes, APP, GATEWAY)

    assert roles.pop(APP) == Role.APP
    assert roles == {GATEWAY: Role.GATEWAY, 111: Role.GATEWAY, 112: Role.GATEWAY}


def test_a_gateway_that_the_app_did_not_start_still_counts() -> None:
    processes = [
        Process(APP, TERMINAL, APP, "Google Chrome"),
        Process(GATEWAY, TERMINAL, GATEWAY, "python hachi serve"),
    ]

    assert attribute(processes, APP, GATEWAY) == {APP: Role.APP, GATEWAY: Role.GATEWAY}


def test_chrome_helpers_are_told_apart_by_their_arguments() -> None:
    helper = "Google Chrome Helper"
    network = "--type=utility --utility-sub-type=network.mojom.NetworkService"
    processes = [
        Process(APP, TERMINAL, APP, "Google Chrome"),
        Process(101, APP, APP, f"{helper} (Renderer) --type=renderer"),
        Process(102, APP, APP, f"{helper} (GPU) --type=gpu-process"),
        Process(103, APP, APP, f"{helper} {network}"),
        Process(104, LAUNCHD, APP, "chrome_crashpad_handler"),
    ]

    roles = attribute(processes, APP, GATEWAY)

    assert [roles[pid] for pid in range(101, 105)] == [
        Role.CONTENT,
        Role.GPU,
        Role.NETWORK,
        Role.OTHER,
    ]
