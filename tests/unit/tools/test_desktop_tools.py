"""Unit tests for opt-in LLM-callable macOS desktop vision tools."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from hachi.core.agent import ToolRegistry, ToolResultBlocks
from hachi.core.devices import (
    DesktopActionResult,
    DesktopApprovalScope,
    DesktopClickRequest,
    DesktopDisplaySummary,
    DesktopInspectRegionRequest,
    DesktopObserveRequest,
    DesktopSessionConfig,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionSession,
    DesktopVisionStatus,
    DesktopWaitResult,
    DesktopWindowFrame,
    DesktopWindowSummary,
    InMemoryReceiptSink,
    is_risky_desktop_action,
    recommend_reasoning_effort,
    recommend_settle_ms,
)
from hachi.core.llm import ToolCall
from hachi.tools.desktop_tools import register_desktop_tools


@dataclass
class _StubGate:
    tier: str


class _ToolFakeTransport:
    def __init__(self, tmp_path: Path) -> None:
        self._tmp = tmp_path
        self._gen = 0
        self.calls: list[str] = []
        self.windows = (
            DesktopWindowSummary(
                pid=42,
                window_id=700,
                owner="Spotify",
                title="Track",
                bounds=DesktopWindowFrame(x=0.0, y=0.0, width=1200.0, height=700.0),
            ),
            DesktopWindowSummary(
                pid=99,
                window_id=800,
                owner="Keychain Access",
                title="Secrets",
                bounds=DesktopWindowFrame(x=0.0, y=0.0, width=500.0, height=400.0),
            ),
        )

    def status(self) -> DesktopVisionStatus:
        return DesktopVisionStatus(
            screen_recording=True,
            post_event=True,
            accessibility=True,
            window_id=700,
            backing_scale=2.0,
            canvas_ax_actionable_count=0,
        )

    def list_windows(
        self,
        *,
        owner_contains: str | None = None,
    ) -> tuple[DesktopWindowSummary, ...]:
        if not owner_contains:
            return self.windows
        return tuple(w for w in self.windows if owner_contains.lower() in w.owner.lower())

    def list_displays(self) -> tuple[DesktopDisplaySummary, ...]:
        return (
            DesktopDisplaySummary(
                display_id=1,
                is_main=True,
                backing_scale=2.0,
                bounds=DesktopWindowFrame(x=0.0, y=0.0, width=1512.0, height=982.0),
            ),
        )

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=10.0)

    def _obs(self, prefix: str, w: int, h: int) -> DesktopVisionObservation:
        self._gen += 1
        path = self._tmp / f"{prefix}_{self._gen}.jpg"
        path.write_bytes(b"jpg")
        return DesktopVisionObservation(
            observation=uuid4(),
            frame_generation=self._gen,
            mode="warm_stream",
            image_format="jpeg",
            image_path=str(path),
            image_width=w,
            image_height=h,
            image_bytes=3,
            window_frame=DesktopWindowFrame(x=0.0, y=0.0, width=float(w), height=float(h)),
            backing_scale=2.0,
            capture_scale=1.0,
            capture_ms=0.0,
            encode_ms=1.2,
        )

    def observe(self, request: DesktopObserveRequest | None = None) -> DesktopVisionObservation:
        self.calls.append("observe:window")
        return self._obs("win", 1200, 700)

    def observe_display(
        self, request: DesktopObserveRequest | None = None
    ) -> DesktopVisionObservation:
        self.calls.append("observe:display")
        return self._obs("disp", 1440, 935)

    def rearm(
        self,
        *,
        scope: str = "window",
        display_id: int | None = None,
        capture_scale: float | None = None,
        max_dimension: int | None = None,
    ) -> DesktopVisionObservation:
        del display_id, capture_scale, max_dimension
        self._gen += 1
        self.calls.append(f"rearm:{scope}")
        w, h = (1440, 935) if scope == "display" else (1200, 700)
        return DesktopVisionObservation(
            observation=uuid4(),
            frame_generation=self._gen,
            mode="warm_stream",
            image_format="jpeg",
            image_path="",
            image_width=w,
            image_height=h,
            image_bytes=0,
            window_frame=DesktopWindowFrame(x=0.0, y=0.0, width=float(w), height=float(h)),
            backing_scale=2.0,
            capture_scale=1.0,
            capture_ms=0.0,
            encode_ms=0.0,
        )

    def click(self, request: DesktopClickRequest) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=26.5)

    def drag(
        self, *, observation: UUID, x: float, y: float, to_x: float, to_y: float
    ) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=35.0)

    def scroll(
        self, *, observation: UUID, x: float, y: float, delta_x: int = 0, delta_y: int = 0
    ) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=14.0)

    def type_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=20.0)

    def paste_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=70.0)

    def hotkey(self, *, observation: UUID, combo: str) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=15.0)

    def launch_app(self, *, app: str) -> DesktopWindowSummary:
        return self.windows[0]

    def inspect_region(self, request: DesktopInspectRegionRequest) -> DesktopVisionObservation:
        return self._obs("crop", int(request.width * 2), int(request.height * 2))

    def wait(self, *, timeout_ms: int = 500) -> DesktopWaitResult:
        return DesktopWaitResult(changed=True, elapsed_ms=12.5)

    def symbolic_hotkey(self, *, observation: UUID, name: str) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=11.0)

    def set_overlay_state(
        self,
        *,
        state: str,
        caption: str | None = None,
        mic_level: float | None = None,
    ) -> DesktopActionResult:
        del state, caption, mic_level
        return DesktopActionResult(verified=True, dispatch_verify_ms=0.5)

    def release(self) -> DesktopActionResult:
        return DesktopActionResult(verified=True, dispatch_verify_ms=1.0)

    def close(self) -> None:
        return


def _exec(registry: ToolRegistry, name: str, args: dict[str, object]) -> dict[str, object]:
    raw = registry.execute(ToolCall(id=f"call-{name}", name=name, input=args))
    return dict(json.loads(str(raw)))


def _build_registry(
    tmp_path: Path,
    *,
    allow_full_display: bool = False,
    tier: str = "guided",
    inline_images: bool = False,
) -> tuple[ToolRegistry, InMemoryReceiptSink]:
    registry = ToolRegistry()
    sink = InMemoryReceiptSink()
    scope = DesktopApprovalScope(
        approved_owners=frozenset({"Spotify"}),
        allow_full_display=allow_full_display,
    )
    session = DesktopVisionSession(
        _ToolFakeTransport(tmp_path),
        config=DesktopSessionConfig(scope=scope, session_id="tool-test"),
        receipt_sink=sink,
    )
    register_desktop_tools(
        registry,
        session=session,
        gate=_StubGate(tier=tier),
        inline_images=inline_images,
    )
    return registry, sink


class TestDesktopTools:
    """Verify tool registration, permission gating, full-display opt-in, and receipts."""

    def test_sandbox_tier_blocks_all_desktop_tools(self, tmp_path: Path) -> None:
        registry, sink = _build_registry(tmp_path, tier="sandbox")
        for tool_name, args in (
            ("desktop_list_windows", {}),
            ("desktop_observe", {}),
            ("desktop_act", {"action": "click", "x": 10, "y": 10}),
            ("desktop_stop", {}),
        ):
            out = _exec(registry, tool_name, args)
            assert out["ok"] is False
            assert out["code"] == "permission.denied"
        assert sink.receipts == ()

    def test_list_observe_click_and_stop_flow_records_receipts(self, tmp_path: Path) -> None:
        registry, sink = _build_registry(tmp_path, allow_full_display=True)
        listed = _exec(registry, "desktop_list_windows", {"owner_contains": "Spot"})
        assert listed["ok"] is True
        assert isinstance(listed["windows"], list) and len(listed["windows"]) == 1
        assert isinstance(listed["displays"], list) and len(listed["displays"]) == 1

        obs = _exec(registry, "desktop_observe", {"scope": "display"})
        assert obs["ok"] is True
        assert obs["image_width"] == 1440
        assert sink.receipts == ()

        clicked = _exec(
            registry,
            "desktop_act",
            {
                "action": "click",
                "observation": obs["observation"],
                "x": 640,
                "y": 700,
                "reason": "Click Play",
            },
        )
        assert clicked["ok"] is True
        assert str(clicked["receipt_id"]).startswith("rcpt_")
        assert clicked["effect_status"] == "succeeded"

        # Reusing the same observation token must fail as stale without dispatching.
        replayed = _exec(
            registry,
            "desktop_act",
            {"action": "click", "observation": obs["observation"], "x": 640, "y": 700},
        )
        assert replayed["ok"] is False
        assert replayed["code"] == "desktop.stale_observation"

        stopped = _exec(registry, "desktop_stop", {"reason": "Done"})
        assert stopped["ok"] is True
        assert stopped["operation"] == "release"
        assert len(sink.receipts) == 2

    def test_unapproved_switch_and_disallowed_display_return_structured_errors(
        self,
        tmp_path: Path,
    ) -> None:
        registry, sink = _build_registry(tmp_path, allow_full_display=False)
        disp_err = _exec(registry, "desktop_observe", {"scope": "display"})
        assert disp_err["ok"] is False
        assert disp_err["code"] == "desktop.full_display_disallowed"

        switch_err = _exec(
            registry,
            "desktop_act",
            {"action": "switch_window", "pid": 99, "window_id": 800},
        )
        assert switch_err["ok"] is False
        assert switch_err["code"] == "desktop.unapproved_app"
        assert str(switch_err["receipt_id"]).startswith("rcpt_")
        assert len(sink.receipts) == 1
        assert sink.receipts[0].effect_status == "denied"

    def test_inline_images_batch_launch_inspect_and_default_scroll(self, tmp_path: Path) -> None:
        registry, sink = _build_registry(
            tmp_path,
            allow_full_display=True,
            inline_images=True,
        )

        # Unapproved launch_app records a denied receipt.
        denied_launch = _exec(registry, "desktop_act", {"action": "launch_app", "app": "Keychain"})
        assert denied_launch["ok"] is False
        assert denied_launch["code"] == "desktop.app_not_approved"
        assert len(sink.receipts) == 1

        # Approved launch_app returns ToolResultBlocks with settled frame.
        launched = registry.execute(
            ToolCall(
                id="call-launch",
                name="desktop_act",
                input={"action": "launch_app", "app": "Spotify"},
            )
        )
        assert isinstance(launched, ToolResultBlocks)
        assert launched.blocks[1]["type"] == "image"
        launch_meta = json.loads(launched.blocks[0]["text"].splitlines()[0])
        assert launch_meta["ok"] is True
        obs_id = launch_meta["observation"]

        # High-resolution desktop_inspect returns a 2x Retina crop block.
        cropped = registry.execute(
            ToolCall(
                id="call-inspect",
                name="desktop_inspect",
                input={"x": 100, "y": 100, "width": 200, "height": 80, "observation": obs_id},
            )
        )
        assert isinstance(cropped, ToolResultBlocks)
        crop_meta = json.loads(cropped.blocks[0]["text"].splitlines()[0])
        assert crop_meta["image_width"] == 400
        assert crop_meta["image_height"] == 160
        crop_obs = crop_meta["observation"]

        # Ordered batch (click + scroll without x/y + symbolic_hotkey + wait) records 3 receipts
        # and returns one settled frame.
        batched = registry.execute(
            ToolCall(
                id="call-batch",
                name="desktop_act",
                input={
                    "observation": crop_obs,
                    "actions": [
                        {"action": "click", "x": 50, "y": 40},
                        {"action": "scroll", "delta_y": -120},
                        {"action": "symbolic_hotkey", "name": "spotlight"},
                        {"action": "wait", "timeout_ms": 150},
                    ],
                },
            )
        )
        assert isinstance(batched, ToolResultBlocks)
        batch_meta = json.loads(batched.blocks[0]["text"].splitlines()[0])
        assert batch_meta["ok"] is True
        assert batch_meta["completed"] == 3
        assert len(sink.receipts) == 5

    def test_batch_stops_fail_fast_on_transport_refusal(self, tmp_path: Path) -> None:
        class _FailSecondTransport(_ToolFakeTransport):
            def __init__(self, tmp: Path) -> None:
                super().__init__(tmp)
                self.clicks = 0

            def click(self, request: DesktopClickRequest) -> DesktopActionResult:
                self.clicks += 1
                if self.clicks == 2:
                    raise DesktopVisionError("target moved", code="desktop.target_moved")
                return super().click(request)

        registry = ToolRegistry()
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            _FailSecondTransport(tmp_path),
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(approved_owners=frozenset({"Spotify"})),
                session_id="batch-fail-fast",
            ),
            receipt_sink=sink,
        )
        register_desktop_tools(registry, session=session, inline_images=False)
        obs = _exec(registry, "desktop_observe", {"scope": "window"})
        out = _exec(
            registry,
            "desktop_act",
            {
                "observation": obs["observation"],
                "auto_observe": False,
                "actions": [
                    {"action": "click", "x": 100, "y": 100},
                    {"action": "click", "x": 200, "y": 200},
                    {"action": "click", "x": 300, "y": 300},
                ],
            },
        )
        assert out["ok"] is False
        assert out["code"] == "desktop.target_moved"
        assert out["stopped_index"] == 1
        assert out["completed"] == 1

    def test_wrong_window_error_attaches_visible_windows_hint(self, tmp_path: Path) -> None:
        class _WrongWindowTransport(_ToolFakeTransport):
            def observe(
                self, request: DesktopObserveRequest | None = None
            ) -> DesktopVisionObservation:
                del request
                raise DesktopVisionError("wrong window", code="desktop.wrong_window")

        registry = ToolRegistry()
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            _WrongWindowTransport(tmp_path),
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(approved_owners=frozenset({"Spotify"})),
                session_id="wrong-window-hint",
            ),
            receipt_sink=sink,
        )
        register_desktop_tools(registry, session=session, inline_images=False)
        out = _exec(registry, "desktop_observe", {"scope": "window"})
        assert out["ok"] is False
        assert out["code"] == "desktop.wrong_window"
        windows = out.get("visible_windows")
        assert isinstance(windows, list) and len(windows) == 2

    def test_risky_action_confirmation_gate_and_adaptive_reasoning(self, tmp_path: Path) -> None:
        registry = ToolRegistry()
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            _ToolFakeTransport(tmp_path),
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(
                    approved_owners=frozenset({"Spotify"}),
                    require_confirm_for_risky=True,
                ),
                session_id="risky-gate",
            ),
            receipt_sink=sink,
        )
        register_desktop_tools(registry, session=session, inline_images=False)
        obs = _exec(registry, "desktop_observe", {"scope": "window"})

        blocked = _exec(
            registry,
            "desktop_act",
            {
                "action": "hotkey",
                "combo": "cmd+backspace",
                "observation": obs["observation"],
                "reason": "Delete selected file",
            },
        )
        assert blocked["ok"] is False
        assert blocked["code"] == "desktop.confirmation_required"
        assert sink.receipts[-1].policy_decision == "needs_approval"

        # Same observation token stays valid once the user explicitly confirms.
        allowed = _exec(
            registry,
            "desktop_act",
            {
                "action": "hotkey",
                "combo": "cmd+backspace",
                "observation": obs["observation"],
                "reason": "Delete selected file",
                "confirmed": True,
            },
        )
        assert allowed["ok"] is True
        assert is_risky_desktop_action(action="hotkey", combo="cmd+return")
        assert not is_risky_desktop_action(action="click", reason="Click Play")
        assert recommend_reasoning_effort() == "low"
        assert recommend_reasoning_effort(consecutive_failures=1) == "medium"
        assert recommend_reasoning_effort(repeated_target=True) == "medium"

    def test_batch_uses_zero_encode_rearm_and_large_paste_text(self, tmp_path: Path) -> None:
        transport = _ToolFakeTransport(tmp_path)
        registry = ToolRegistry()
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(approved_owners=frozenset({"Spotify"})),
                session_id="batch-rearm",
            ),
            receipt_sink=sink,
        )
        register_desktop_tools(registry, session=session, inline_images=False)
        obs = _exec(registry, "desktop_observe", {"scope": "window"})
        transport.calls.clear()

        long_brief = "A" * 3800
        out = _exec(
            registry,
            "desktop_act",
            {
                "observation": obs["observation"],
                "auto_observe": True,
                "actions": [
                    {"action": "click", "x": 120, "y": 140, "reason": "Focus editor"},
                    {"action": "paste_text", "text": long_brief, "reason": "Paste research brief"},
                    {"action": "hotkey", "combo": "cmd+s", "reason": "Save document"},
                ],
            },
        )
        assert out["ok"] is True
        assert out["completed"] == 3
        # Between steps 1->2 and 2->3 only zero-encode rearm runs; observe runs once at the end.
        assert transport.calls == ["rearm:window", "rearm:window", "observe:window"]

        # type_text stays bounded at 512 bytes while paste_text allows up to 16 KiB.
        too_long_type = _exec(
            registry,
            "desktop_act",
            {
                "action": "type_text",
                "text": "x" * 600,
                "observation": out["observation"],
                "reason": "Too long for keystroke typing",
            },
        )
        assert too_long_type["ok"] is False
        assert too_long_type["code"] == "desktop.invalid_proposal"
        assert recommend_settle_ms("paste_text") == 50
        assert recommend_settle_ms("scroll") == 60
        assert recommend_settle_ms("click") == 120
        assert recommend_settle_ms("launch_app") == 350
