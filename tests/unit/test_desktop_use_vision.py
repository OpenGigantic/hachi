"""Unit tests for macOS vision desktop coordinate transforms and proposal validation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_VISION_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "desktop_use" / "vision"
if str(_VISION_DIR) not in sys.path:
    sys.path.insert(0, str(_VISION_DIR))

from vision_protocol import (  # noqa: E402
    VisionProtocolError,
    WindowFrame,
    parse_model_proposal,
    parse_step_proposal,
    picture_pixel_to_desktop_point,
)


class TestPictureToDesktopTransform:
    """Verify picture-pixel to Quartz desktop-point mapping across display scales."""

    def test_retina_2x_window_maps_center_accurately(self) -> None:
        frame = WindowFrame(x=120.0, y=80.0, width=480.0, height=352.0)
        dx, dy = picture_pixel_to_desktop_point(
            pixel_x=480.0,
            pixel_y=352.0,
            image_width=960,
            image_height=704,
            window_frame=frame,
        )
        assert dx == pytest.approx(360.0)
        assert dy == pytest.approx(256.0)

    def test_1x_capture_on_secondary_display_negative_origin(self) -> None:
        frame = WindowFrame(x=-1440.0, y=200.0, width=480.0, height=320.0)
        dx, dy = picture_pixel_to_desktop_point(
            pixel_x=120.0,
            pixel_y=160.0,
            image_width=480,
            image_height=320,
            window_frame=frame,
        )
        assert dx == pytest.approx(-1320.0)
        assert dy == pytest.approx(360.0)

    @pytest.mark.parametrize(
        ("pixel_x", "pixel_y"),
        [
            (-1.0, 10.0),
            (10.0, -0.5),
            (960.0, 10.0),
            (10.0, 704.0),
            (float("nan"), 10.0),
            (10.0, float("inf")),
        ],
    )
    def test_out_of_bounds_or_non_finite_coordinates_raise(
        self,
        pixel_x: float,
        pixel_y: float,
    ) -> None:
        frame = WindowFrame(x=0.0, y=0.0, width=480.0, height=352.0)
        with pytest.raises(VisionProtocolError) as exc_info:
            picture_pixel_to_desktop_point(
                pixel_x=pixel_x,
                pixel_y=pixel_y,
                image_width=960,
                image_height=704,
                window_frame=frame,
            )
        assert exc_info.value.code == "vision.out_of_bounds"


class TestParseModelProposal:
    """Verify strict parsing and refusal behavior for vision model proposals."""

    def test_parses_single_candidate_click_inside_code_fence(self) -> None:
        raw = (
            "```json\n"
            '{"action":"click","x":262.5,"y":316.0,"candidates":1,"reason":"Blue ARM"}\n'
            "```"
        )
        proposal = parse_model_proposal(raw, image_width=960, image_height=704)
        assert proposal.action == "click"
        assert proposal.x == pytest.approx(262.5)
        assert proposal.y == pytest.approx(316.0)
        assert proposal.candidates == 1

    def test_coerces_multi_candidate_click_to_refusal(self) -> None:
        raw = '{"action":"click","x":262.0,"y":316.0,"candidates":2,"reason":"Two ARM buttons"}'
        proposal = parse_model_proposal(raw, image_width=960, image_height=704)
        assert proposal.action == "refuse"
        assert proposal.x is None
        assert proposal.y is None
        assert proposal.candidates == 2

    def test_explicit_refusal_passes_without_coordinates(self) -> None:
        raw = '{"action":"refuse","x":null,"y":null,"candidates":2,"reason":"Duplicate ARM"}'
        proposal = parse_model_proposal(raw, image_width=960, image_height=704)
        assert proposal.action == "refuse"
        assert proposal.candidates == 2

    def test_rejects_out_of_bounds_click_proposal(self) -> None:
        raw = '{"action":"click","x":965.0,"y":100.0,"candidates":1,"reason":"Out of frame"}'
        with pytest.raises(VisionProtocolError) as exc_info:
            parse_model_proposal(raw, image_width=960, image_height=704)
        assert exc_info.value.code == "vision.out_of_bounds"

    def test_rejects_non_json_reply(self) -> None:
        with pytest.raises(VisionProtocolError) as exc_info:
            parse_model_proposal(
                "Click at the blue button on the left.",
                image_width=960,
                image_height=704,
            )
        assert exc_info.value.code == "vision.invalid_proposal"


class TestParseStepProposal:
    """Verify multi-step vision proposal parsing across mouse, keyboard, and done actions."""

    def test_parses_hotkey_and_type_text(self) -> None:
        hotkey = parse_step_proposal(
            '{"action":"hotkey","combo":"cmd+s","candidates":1,"reason":"Save file"}',
            image_width=480,
            image_height=352,
        )
        assert hotkey.action == "hotkey"
        assert hotkey.combo == "cmd+s"

        typed = parse_step_proposal(
            '{"action":"type_text","text":"Hello Hachi","candidates":1,"reason":"Enter text"}',
            image_width=480,
            image_height=352,
        )
        assert typed.action == "type_text"
        assert typed.text == "Hello Hachi"

    def test_parses_drag_and_rejects_out_of_bounds_destination(self) -> None:
        valid = parse_step_proposal(
            '{"action":"drag","x":50,"y":60,"to_x":200,"to_y":180,"reason":"Drag slider"}',
            image_width=480,
            image_height=352,
        )
        assert valid.action == "drag"
        assert valid.to_x == pytest.approx(200.0)

        with pytest.raises(VisionProtocolError) as exc_info:
            parse_step_proposal(
                '{"action":"drag","x":50,"y":60,"to_x":500,"to_y":180,"reason":"Out"}',
                image_width=480,
                image_height=352,
            )
        assert exc_info.value.code == "vision.out_of_bounds"

    def test_coerces_ambiguous_click_step_to_refusal(self) -> None:
        proposal = parse_step_proposal(
            '{"action":"click","x":100,"y":120,"candidates":2,"reason":"Duplicate"}',
            image_width=480,
            image_height=352,
        )
        assert proposal.action == "refuse"
        assert proposal.candidates == 2

    def test_parses_done_with_answer(self) -> None:
        done = parse_step_proposal(
            '{"action":"done","answer":"378","reason":"Result visible"}',
            image_width=480,
            image_height=352,
        )
        assert done.action == "done"
        assert done.answer == "378"

    def test_parses_paste_text(self) -> None:
        pasted = parse_step_proposal(
            '{"action":"paste_text","text":"Hachi vision handoff 2026","reason":"Exact paste"}',
            image_width=480,
            image_height=352,
        )
        assert pasted.action == "paste_text"
        assert pasted.text == "Hachi vision handoff 2026"

    def test_rejects_empty_text_or_hotkey(self) -> None:
        with pytest.raises(VisionProtocolError):
            parse_step_proposal(
                '{"action":"type_text","text":""}', image_width=480, image_height=352
            )
        with pytest.raises(VisionProtocolError):
            parse_step_proposal(
                '{"action":"paste_text","text":""}', image_width=480, image_height=352
            )
        with pytest.raises(VisionProtocolError):
            parse_step_proposal('{"action":"hotkey","combo":""}', image_width=480, image_height=352)
