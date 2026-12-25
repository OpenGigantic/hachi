"""Unit tests for the opt-in macOS vision desktop session and ADR-0011 receipts."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest

from hachi.core.devices import (
    DesktopActionResult,
    DesktopApprovalScope,
    DesktopClickRequest,
    DesktopControlMode,
    DesktopDisplaySummary,
    DesktopObserveRequest,
    DesktopSessionConfig,
    DesktopStepProposal,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionPipeTransport,
    DesktopVisionSession,
    DesktopVisionStatus,
    DesktopWindowFrame,
    DesktopWindowSummary,
    InMemoryReceiptSink,
    parse_desktop_step_proposal,
    picture_pixel_to_desktop_point,
)


class _FakeVisionTransport:
    """In-memory fake implementing DesktopVisionTransport for deterministic tests."""

    def __init__(self, tmp_path: Path) -> None:
        self._tmp_path = tmp_path
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.fail_next: DesktopVisionError | None = None
        self.closed = False
        self._gen = 0
        self.windows: tuple[DesktopWindowSummary, ...] = (
            DesktopWindowSummary(
                pid=101,
                window_id=501,
                owner="TextEdit",
                title="draft.txt",
                bounds=DesktopWindowFrame(x=100.0, y=50.0, width=600.0, height=400.0),
            ),
            DesktopWindowSummary(
                pid=202,
                window_id=999,
                owner="Keychain Access",
                title="Passwords",
                bounds=DesktopWindowFrame(x=200.0, y=80.0, width=500.0, height=350.0),
            ),
        )

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            exc = self.fail_next
            self.fail_next = None
            raise exc

    def status(self) -> DesktopVisionStatus:
        self.calls.append(("status", {}))
        return DesktopVisionStatus(
            screen_recording=True,
            post_event=True,
            accessibility=True,
            window_id=501,
            backing_scale=2.0,
            canvas_ax_actionable_count=0,
        )

    def list_windows(
        self,
        *,
        owner_contains: str | None = None,
    ) -> tuple[DesktopWindowSummary, ...]:
        self.calls.append(("list_windows", {"owner_contains": owner_contains}))
        if not owner_contains:
            return self.windows
        needle = owner_contains.lower()
        return tuple(w for w in self.windows if needle in w.owner.lower())

    def list_displays(self) -> tuple[DesktopDisplaySummary, ...]:
        self.calls.append(("list_displays", {}))
        return (
            DesktopDisplaySummary(
                display_id=1,
                is_main=True,
                backing_scale=2.0,
                bounds=DesktopWindowFrame(x=0.0, y=0.0, width=1512.0, height=982.0),
            ),
        )

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        self.calls.append(("switch_window", {"pid": pid, "window_id": window_id}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=12.5)

    def observe(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        opts = request or DesktopObserveRequest()
        self._gen += 1
        img = self._tmp_path / f"frame_{self._gen}.{opts.image_format}"
        img.write_bytes(b"fake-image-bytes")
        self.calls.append(
            (
                "observe",
                {
                    "mode": opts.mode,
                    "image_format": opts.image_format,
                    "max_dimension": opts.max_dimension,
                },
            )
        )
        return DesktopVisionObservation(
            observation=uuid4(),
            frame_generation=self._gen,
            mode=opts.mode,
            image_format=opts.image_format,
            image_path=str(img),
            image_width=600,
            image_height=400,
            image_bytes=16,
            window_frame=DesktopWindowFrame(x=100.0, y=50.0, width=600.0, height=400.0),
            backing_scale=2.0,
            capture_scale=opts.capture_scale or 1.0,
            capture_ms=0.0,
            encode_ms=1.1,
        )

    def observe_display(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        opts = request or DesktopObserveRequest(max_dimension=1440)
        self._gen += 1
        img = self._tmp_path / f"disp_{self._gen}.{opts.image_format}"
        img.write_bytes(b"fake-display-bytes")
        self.calls.append(("observe_display", {"display_id": opts.display_id}))
        return DesktopVisionObservation(
            observation=uuid4(),
            frame_generation=self._gen,
            mode=opts.mode,
            image_format=opts.image_format,
            image_path=str(img),
            image_width=1440,
            image_height=935,
            image_bytes=18,
            window_frame=DesktopWindowFrame(x=0.0, y=0.0, width=1512.0, height=982.0),
            backing_scale=2.0,
            capture_scale=opts.capture_scale or 1.0,
            capture_ms=0.0,
            encode_ms=2.3,
        )

    def rearm(
        self,
        *,
        scope: Literal["window", "display"] = "window",
        display_id: int | None = None,
        capture_scale: float | None = None,
        max_dimension: int | None = None,
    ) -> DesktopVisionObservation:
        self._gen += 1
        self.calls.append(("rearm", {"scope": scope, "max_dimension": max_dimension}))
        w, h = (1440, 935) if scope == "display" else (600, 400)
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
            capture_scale=capture_scale or 1.0,
            capture_ms=0.0,
            encode_ms=0.0,
        )

    def click(self, request: DesktopClickRequest) -> DesktopActionResult:
        self.calls.append(
            (
                "click",
                {
                    "x": request.x,
                    "y": request.y,
                    "button": request.button,
                    "verify": request.verify_visual_change,
                },
            )
        )
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=28.4)

    def drag(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        to_x: float,
        to_y: float,
    ) -> DesktopActionResult:
        self.calls.append(("drag", {"x": x, "y": y, "to_x": to_x, "to_y": to_y}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=42.0)

    def scroll(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        delta_x: int = 0,
        delta_y: int = 0,
    ) -> DesktopActionResult:
        self.calls.append(("scroll", {"x": x, "y": y, "delta_x": delta_x, "delta_y": delta_y}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=15.0)

    def type_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        self.calls.append(("type_text", {"text": text}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=22.0)

    def paste_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        self.calls.append(("paste_text", {"text": text}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=78.0)

    def hotkey(self, *, observation: UUID, combo: str) -> DesktopActionResult:
        self.calls.append(("hotkey", {"combo": combo}))
        self._maybe_fail()
        return DesktopActionResult(verified=True, dispatch_verify_ms=18.0)

    def release(self) -> DesktopActionResult:
        self.calls.append(("release", {}))
        return DesktopActionResult(verified=True, dispatch_verify_ms=1.0)

    def close(self) -> None:
        self.closed = True


class TestDesktopVisionTransformAndProposals:
    """Verify coordinate math and strict model proposal validation."""

    def test_retina_and_secondary_display_mapping(self) -> None:
        frame = DesktopWindowFrame(x=-1440.0, y=100.0, width=600.0, height=400.0)
        dx, dy = picture_pixel_to_desktop_point(
            pixel_x=600.0,
            pixel_y=400.0,
            image_width=1200,
            image_height=800,
            window_frame=frame,
        )
        assert dx == pytest.approx(-1140.0)
        assert dy == pytest.approx(300.0)

    def test_rejects_out_of_bounds_pixel(self) -> None:
        frame = DesktopWindowFrame(x=0.0, y=0.0, width=480.0, height=320.0)
        with pytest.raises(DesktopVisionError) as exc_info:
            picture_pixel_to_desktop_point(
                pixel_x=480.0,
                pixel_y=10.0,
                image_width=480,
                image_height=320,
                window_frame=frame,
            )
        assert exc_info.value.code == "desktop.out_of_bounds"

    def test_parses_fenced_proposal_and_coerces_ambiguous_click(self) -> None:
        ok = parse_desktop_step_proposal(
            '```json\n{"action":"paste_text","text":"Hachi","reason":"Exact"}\n```',
            image_width=600,
            image_height=400,
        )
        assert ok.action == "paste_text"
        assert ok.text == "Hachi"

        ambig = parse_desktop_step_proposal(
            '{"action":"click","x":100,"y":120,"candidates":2,"reason":"Two matches"}',
            image_width=600,
            image_height=400,
        )
        assert ambig.action == "refuse"
        assert ambig.candidates == 2

    def test_pipe_transport_rejects_relative_helper_path(self) -> None:
        with pytest.raises(DesktopVisionError) as exc_info:
            DesktopVisionPipeTransport(["./relative-helper"])
        assert exc_info.value.code == "desktop.invalid_helper_path"


class TestDesktopVisionSessionPolicyAndReceipts:
    """Verify opt-in approval scopes, ADR-0011 receipts, redaction, and stop behavior."""

    def test_read_only_calls_emit_zero_receipts_and_rotate_scratch_frames(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        scope = DesktopApprovalScope(approved_owners=frozenset({"TextEdit"}))

        with DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(
                scope=scope,
                mode=DesktopControlMode.VISION,
                session_id="sess-1",
                turn_id="turn-1",
            ),
            receipt_sink=sink,
        ) as session:
            assert session.mode is DesktopControlMode.VISION
            assert session.status().screen_recording is True
            assert len(session.list_windows()) == 2
            obs1 = session.observe()
            assert Path(obs1.image_path).exists()
            obs2 = session.observe()
            assert not Path(obs1.image_path).exists()
            assert Path(obs2.image_path).exists()
            assert sink.receipts == ()

        assert not Path(obs2.image_path).exists()
        assert transport.closed is True

    def test_switch_window_enforces_approval_scope_and_records_denied_receipt(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        scope = DesktopApprovalScope(approved_owners=frozenset({"textedit"}))
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(scope=scope),
            receipt_sink=sink,
        )

        approved, blocked = transport.windows
        receipt = session.switch_window(approved)
        assert receipt.effect_status == "succeeded"
        assert receipt.policy_decision == "allowed"
        assert receipt.receipt_id.startswith("rcpt_")
        assert receipt.schema_version == 1

        with pytest.raises(DesktopVisionError) as exc_info:
            session.switch_window(blocked)
        assert exc_info.value.code == "desktop.unapproved_app"
        assert len(sink.receipts) == 2
        denied = sink.receipts[-1]
        assert denied.policy_decision == "denied"
        assert denied.effect_status == "denied"
        assert denied.error_code == "desktop.unapproved_app"
        assert not any(
            op == "switch_window" and payload.get("window_id") == 999
            for op, payload in transport.calls
        )

    def test_execute_step_records_receipts_without_storing_raw_text_or_secrets(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        scope = DesktopApprovalScope(approved_owners=frozenset({"TextEdit"}))
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(scope=scope),
            receipt_sink=sink,
        )
        obs = session.observe()

        secret_like = "sk-ant-" + "api03-" + ("a" * 36)
        proposal = DesktopStepProposal(
            action="paste_text",
            text="Hachi confidential body text",
            reason=f"Paste note near token {secret_like}",
        )
        receipt = session.execute_step(obs, proposal)
        assert receipt.effect_status == "succeeded"
        assert receipt.operation == "paste_text"
        assert "Hachi confidential body text" not in receipt.reason
        assert secret_like not in receipt.reason
        assert len(receipt.input_hash) == 64

    def test_keyboard_and_paste_policies_and_action_budget_block_before_dispatch(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        scope = DesktopApprovalScope(
            approved_owners=frozenset({"TextEdit"}),
            allow_keyboard=False,
            allow_paste=False,
            max_actions=1,
        )
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(scope=scope),
            receipt_sink=sink,
        )
        obs = session.observe()

        with pytest.raises(DesktopVisionError) as kb_exc:
            session.execute_step(obs, DesktopStepProposal(action="type_text", text="abc"))
        assert kb_exc.value.code == "desktop.keyboard_disallowed"

        with pytest.raises(DesktopVisionError) as paste_exc:
            session.execute_step(obs, DesktopStepProposal(action="paste_text", text="abc"))
        assert paste_exc.value.code == "desktop.paste_disallowed"

        # One click allowed, second hits max_actions=1.
        click_prop = DesktopStepProposal(action="click", x=100.0, y=100.0, candidates=1)
        first = session.execute_step(obs, click_prop)
        assert first.verification.status == "passed"
        assert first.verification.passed == 1

        with pytest.raises(DesktopVisionError) as cap_exc:
            session.execute_step(obs, click_prop)
        assert cap_exc.value.code == "desktop.action_limit_reached"
        assert len(sink.receipts) == 4

    def test_helper_refusal_and_user_interruption_emit_structured_receipts(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(approved_owners=frozenset({"TextEdit"}))
            ),
            receipt_sink=sink,
        )
        obs = session.observe()

        transport.fail_next = DesktopVisionError("Moved", code="desktop.target_moved")
        with pytest.raises(DesktopVisionError):
            session.execute_step(
                obs,
                DesktopStepProposal(action="click", x=50.0, y=50.0, candidates=1),
            )
        assert sink.receipts[-1].effect_status == "failed"
        assert sink.receipts[-1].error_code == "desktop.target_moved"

        transport.fail_next = DesktopVisionError(
            "User moved mouse", code="desktop.user_interrupted"
        )
        with pytest.raises(DesktopVisionError):
            session.execute_step(
                obs,
                DesktopStepProposal(action="click", x=50.0, y=50.0, candidates=1),
            )
        assert sink.receipts[-1].effect_status == "cancelled"
        assert sink.receipts[-1].error_code == "desktop.user_interrupted"

    def test_stop_releases_held_inputs_and_permanently_blocks_further_actions(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        session = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(approved_owners=frozenset({"TextEdit"}))
            ),
            receipt_sink=sink,
        )
        obs = session.observe()
        stop_receipt = session.stop()
        assert session.is_stopped is True
        assert stop_receipt.operation == "release"
        assert stop_receipt.actor == "user"
        assert ("release", {}) in transport.calls

        with pytest.raises(DesktopVisionError) as obs_exc:
            session.observe()
        assert obs_exc.value.code == "desktop.session_stopped"

        with pytest.raises(DesktopVisionError) as act_exc:
            session.execute_step(
                obs,
                DesktopStepProposal(action="click", x=10.0, y=10.0, candidates=1),
            )
        assert act_exc.value.code == "desktop.session_stopped"
        assert sink.receipts[-1].effect_status == "cancelled"

    def test_full_display_capture_requires_explicit_opt_in_scope(
        self,
        tmp_path: Path,
    ) -> None:
        transport = _FakeVisionTransport(tmp_path)
        sink = InMemoryReceiptSink()
        restricted = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(scope=DesktopApprovalScope(allow_full_display=False)),
            receipt_sink=sink,
        )
        with pytest.raises(DesktopVisionError) as exc_info:
            restricted.observe_display()
        assert exc_info.value.code == "desktop.full_display_disallowed"

        allowed = DesktopVisionSession(
            transport,
            config=DesktopSessionConfig(scope=DesktopApprovalScope(allow_full_display=True)),
            receipt_sink=sink,
        )
        assert len(allowed.list_displays()) == 1
        disp_obs = allowed.observe_display(DesktopObserveRequest(display_id=1))
        assert disp_obs.image_width == 1440
        receipt = allowed.execute_step(
            disp_obs,
            DesktopStepProposal(action="click", x=720.0, y=12.0, candidates=1, reason="Menu bar"),
        )
        assert receipt.target.kind == "desktop_display"
        assert receipt.target.target_id == "display:1"
        assert receipt.effect_status == "succeeded"
