"""Backends that act on the user's machine: the browser, audio, and notifications.

Code outside this package imports only the names below. The modules inside are
private: ``_browser`` drives a headless browser through Playwright, ``_voice``
transcribes, speaks, and plays audio, and ``_notifier`` sends desktop
notifications and email digests.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.devices._browser import BrowserController, BrowserUnavailable
    from hachi.core.devices._desktop_receipts import (
        DesktopActionReceipt,
        DesktopApprovalScope,
        DesktopControlMode,
        DesktopReceiptContext,
        DesktopReceiptOutcome,
        DesktopReceiptTarget,
        DesktopReceiptVerification,
        InMemoryReceiptSink,
        ReceiptSink,
    )
    from hachi.core.devices._desktop_vision import DesktopSessionConfig, DesktopVisionSession
    from hachi.core.devices._desktop_vision_protocol import (
        DesktopActionResult,
        DesktopClickRequest,
        DesktopDisplaySummary,
        DesktopObserveRequest,
        DesktopStepProposal,
        DesktopVisionError,
        DesktopVisionObservation,
        DesktopVisionStatus,
        DesktopVisionTransport,
        DesktopWindowFrame,
        DesktopWindowSummary,
        parse_desktop_step_proposal,
        picture_pixel_to_desktop_point,
    )
    from hachi.core.devices._desktop_vision_transport import DesktopVisionPipeTransport
    from hachi.core.devices._notifier import DesktopNotifier, DigestBuffer, EmailNotifier
    from hachi.core.devices._voice import (
        AudioPlayer,
        SpeechToText,
        TextToSpeech,
        VoiceError,
        probe_audio_info,
        summarize_transcript,
    )

_EXPORTS = {
    "BrowserController": "_browser",
    "BrowserUnavailable": "_browser",
    "DesktopActionReceipt": "_desktop_receipts",
    "DesktopApprovalScope": "_desktop_receipts",
    "DesktopControlMode": "_desktop_receipts",
    "DesktopReceiptContext": "_desktop_receipts",
    "DesktopReceiptOutcome": "_desktop_receipts",
    "DesktopReceiptTarget": "_desktop_receipts",
    "DesktopReceiptVerification": "_desktop_receipts",
    "InMemoryReceiptSink": "_desktop_receipts",
    "ReceiptSink": "_desktop_receipts",
    "DesktopActionResult": "_desktop_vision_protocol",
    "DesktopClickRequest": "_desktop_vision_protocol",
    "DesktopDisplaySummary": "_desktop_vision_protocol",
    "DesktopObserveRequest": "_desktop_vision_protocol",
    "DesktopStepProposal": "_desktop_vision_protocol",
    "DesktopVisionError": "_desktop_vision_protocol",
    "DesktopVisionObservation": "_desktop_vision_protocol",
    "DesktopVisionPipeTransport": "_desktop_vision_transport",
    "DesktopSessionConfig": "_desktop_vision",
    "DesktopVisionSession": "_desktop_vision",
    "DesktopVisionStatus": "_desktop_vision_protocol",
    "DesktopVisionTransport": "_desktop_vision_protocol",
    "DesktopWindowFrame": "_desktop_vision_protocol",
    "DesktopWindowSummary": "_desktop_vision_protocol",
    "parse_desktop_step_proposal": "_desktop_vision_protocol",
    "picture_pixel_to_desktop_point": "_desktop_vision_protocol",
    "DesktopNotifier": "_notifier",
    "DigestBuffer": "_notifier",
    "EmailNotifier": "_notifier",
    "AudioPlayer": "_voice",
    "SpeechToText": "_voice",
    "TextToSpeech": "_voice",
    "VoiceError": "_voice",
    "probe_audio_info": "_voice",
    "summarize_transcript": "_voice",
}

__all__ = [
    "AudioPlayer",
    "BrowserController",
    "BrowserUnavailable",
    "DesktopActionReceipt",
    "DesktopActionResult",
    "DesktopApprovalScope",
    "DesktopClickRequest",
    "DesktopControlMode",
    "DesktopDisplaySummary",
    "DesktopNotifier",
    "DesktopObserveRequest",
    "DesktopReceiptContext",
    "DesktopReceiptOutcome",
    "DesktopReceiptTarget",
    "DesktopReceiptVerification",
    "DesktopSessionConfig",
    "DesktopStepProposal",
    "DesktopVisionError",
    "DesktopVisionObservation",
    "DesktopVisionPipeTransport",
    "DesktopVisionSession",
    "DesktopVisionStatus",
    "DesktopVisionTransport",
    "DesktopWindowFrame",
    "DesktopWindowSummary",
    "DigestBuffer",
    "EmailNotifier",
    "InMemoryReceiptSink",
    "ReceiptSink",
    "SpeechToText",
    "TextToSpeech",
    "VoiceError",
    "parse_desktop_step_proposal",
    "picture_pixel_to_desktop_point",
    "probe_audio_info",
    "summarize_transcript",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
