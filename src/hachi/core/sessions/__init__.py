"""Session persistence and titles.

Code outside this package imports only the names below. The modules inside are
private: ``_store`` keeps each session's messages, tool calls, costs, and metadata
in SQLite, ``_session_links`` keeps which gateway session a saved one belongs to,
``_turn_search`` finds messages by their words, ``_turn_pieces`` does so for text without
spaces, ``_repeats`` finds those that say the same as a fact, ``_forgotten`` keeps which of
them the user took back, ``_turn_spans`` says when a turn ran, and ``_titler`` names a
session from its first exchange.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.sessions._forgotten import ERASED
    from hachi.core.sessions._receipt_models import (
        ActionError,
        ActionResult,
        ActionTarget,
        ApprovalRecord,
        CostRecord,
        EvidenceRef,
        PolicyRecord,
        Receipt,
        UndoSummary,
        UndoTokenRecord,
        VerificationCheck,
        VerificationSummary,
    )
    from hachi.core.sessions._receipt_redaction import (
        RECEIPT_REDACTION_VERSION,
        RECEIPT_SCHEMA_VERSION,
        ReceiptImmutabilityError,
        ReceiptStorageError,
        StateSnapshot,
        bounded_snapshot,
        compute_input_hash,
        new_check_id,
        new_receipt_id,
        new_undo_token_id,
    )
    from hachi.core.sessions._receipts import ReceiptStore, aggregate_verification
    from hachi.core.sessions._session_links import ReopenedSession, SavedSession
    from hachi.core.sessions._store import SessionStore
    from hachi.core.sessions._titler import fallback_title, generate_title
    from hachi.core.sessions._turn_search import (
        ATTACHED_FILE,
        RESUMED_TASK,
        Period,
        Turn,
        TurnStore,
    )
    from hachi.core.sessions._turn_spans import TurnSpan

_EXPORTS = {
    "ATTACHED_FILE": "_turn_search",
    "ERASED": "_forgotten",
    "RECEIPT_REDACTION_VERSION": "_receipt_redaction",
    "RECEIPT_SCHEMA_VERSION": "_receipt_redaction",
    "RESUMED_TASK": "_turn_search",
    "ActionError": "_receipt_models",
    "ActionResult": "_receipt_models",
    "ActionTarget": "_receipt_models",
    "ApprovalRecord": "_receipt_models",
    "CostRecord": "_receipt_models",
    "EvidenceRef": "_receipt_models",
    "Period": "_turn_search",
    "PolicyRecord": "_receipt_models",
    "Receipt": "_receipt_models",
    "ReceiptImmutabilityError": "_receipt_redaction",
    "ReceiptStorageError": "_receipt_redaction",
    "ReceiptStore": "_receipts",
    "ReopenedSession": "_session_links",
    "SavedSession": "_session_links",
    "SessionStore": "_store",
    "StateSnapshot": "_receipt_redaction",
    "Turn": "_turn_search",
    "TurnSpan": "_turn_spans",
    "TurnStore": "_turn_search",
    "UndoSummary": "_receipt_models",
    "UndoTokenRecord": "_receipt_models",
    "VerificationCheck": "_receipt_models",
    "VerificationSummary": "_receipt_models",
    "aggregate_verification": "_receipts",
    "bounded_snapshot": "_receipt_redaction",
    "compute_input_hash": "_receipt_redaction",
    "fallback_title": "_titler",
    "generate_title": "_titler",
    "new_check_id": "_receipt_redaction",
    "new_receipt_id": "_receipt_redaction",
    "new_undo_token_id": "_receipt_redaction",
}

__all__ = [
    "ATTACHED_FILE",
    "ERASED",
    "RECEIPT_REDACTION_VERSION",
    "RECEIPT_SCHEMA_VERSION",
    "RESUMED_TASK",
    "ActionError",
    "ActionResult",
    "ActionTarget",
    "ApprovalRecord",
    "CostRecord",
    "EvidenceRef",
    "Period",
    "PolicyRecord",
    "Receipt",
    "ReceiptImmutabilityError",
    "ReceiptStorageError",
    "ReceiptStore",
    "ReopenedSession",
    "SavedSession",
    "SessionStore",
    "StateSnapshot",
    "Turn",
    "TurnSpan",
    "TurnStore",
    "UndoSummary",
    "UndoTokenRecord",
    "VerificationCheck",
    "VerificationSummary",
    "aggregate_verification",
    "bounded_snapshot",
    "compute_input_hash",
    "fallback_title",
    "generate_title",
    "new_check_id",
    "new_receipt_id",
    "new_undo_token_id",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
