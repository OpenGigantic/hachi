"""Durable job handlers for background work, registered with the JobRegistry.

Handlers are registered under stable names so jobs survive process restarts.
Each handler receives keyword arguments from the serializable payload dict
(no live closures).

JobContext is a lightweight service locator rebuilt from the payload for each
handler invocation, which avoids closure capture of live runtime state.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.events import EventBus
    from hachi.core.memory import FactSource, MemoryNode, MemoryWriter
    from hachi.core.storage import FileMeta

logger = logging.getLogger(__name__)


@dataclass
class JobContext:
    """Service locator for durable job handlers.

    Built from a serializable ``{session_id, ...}`` payload so handlers can
    reconstruct all necessary services without live closure capture.
    """

    session_id: str | None = None
    # Lazily resolved services, populated by build_job_context
    memory_manager: Any = None
    # LLM client reconstructed from config for durable fact-extraction.
    llm_client: Any = None
    # MemoryWriter reconstructed from paths.
    memory_writer: Any = None


def build_job_context(
    payload: dict[str, Any],
    *,
    _llm_client_factory: Any = None,
    _memory_writer_factory: Any = None,
) -> JobContext:
    """Reconstruct a JobContext from a serializable payload dict.

    Imports are deferred to avoid circular dependencies at module load time.
    Services that are unavailable (e.g., the provider has no key)
    are left as None; handlers are expected to guard against None.

    The ``_llm_client_factory`` and ``_memory_writer_factory``
    keyword arguments are injection points for tests.  When provided they are called
    with no arguments and their return value is used instead of the real service.
    This avoids monkeypatching module globals and keeps tests hermetic.

    Args:
        payload:                 Serializable job payload dict (``session_id``, and the
                                 ``provider_id`` that the conversation used).
        _llm_client_factory:     Optional 0-arg callable that returns a fake LLM client.
        _memory_writer_factory:  Optional 0-arg callable that returns a fake MemoryWriter.

    Returns:
        A populated :class:`JobContext` (any unresolvable services remain ``None``).
    """
    session_id = payload.get("session_id")
    ctx = JobContext(session_id=session_id)

    # --- LLM client ---
    # Reconstructed from app config so fact-extraction survives a restart.
    # Goes to the provider that the conversation used, in any process (BB-1420).
    if _llm_client_factory is not None:
        try:
            ctx.llm_client = _llm_client_factory()
        except Exception:
            logger.debug("build_job_context: injected LLM client factory failed")
    else:
        try:
            from hachi.core.agent import cap_job_client
            from hachi.core.memory import get_llm_client

            client = get_llm_client(str(payload.get("provider_id", "")))
            if client is not None:
                purpose = "saving facts to memory"
                ctx.llm_client = cap_job_client(
                    client, session_id or "", purpose, ledger_feature="extraction"
                )
        except Exception:
            logger.warning("build_job_context: LLM client not available", exc_info=True)

    # --- MemoryWriter over the memory files ---
    if _memory_writer_factory is not None:
        try:
            ctx.memory_writer = _memory_writer_factory()
        except Exception:
            logger.debug("build_job_context: injected MemoryWriter factory failed")
    else:
        try:
            from hachi.core.config import get_hachi_paths
            from hachi.core.memory import MemoryIndex, MemoryRecords, MemoryWriter

            paths = get_hachi_paths()
            # Refresh the keyword index that sessions search, so recall sees the
            # new facts without a restart (BB-138).
            index = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
            # The memory records keep what the guard blocks (BB-148).
            records = MemoryRecords(paths.memory_records_db)
            ctx.memory_writer = MemoryWriter(paths.memory_dir, graph_index=index, records=records)
        except Exception:
            logger.debug("build_job_context: MemoryWriter not available; nothing is extracted")

    return ctx


# ---------------------------------------------------------------------------
# Handler: extract_fact
# ---------------------------------------------------------------------------


def handle_extract_fact(
    session_id: str = "",
    text: str = "",
    _llm_client_factory: Any = None,
    _memory_writer_factory: Any = None,
    provider_id: str = "",
    said_on: str = "",
    message_id: int = 0,
    **more: Any,
) -> str:
    """Durable handler for background fact extraction into the memory files.

    Rebuilds the LLM client and the MemoryWriter from config via
    ``build_job_context`` so jobs survive a process restart.  No closures or live
    runtime state are captured in the job payload.

    Service resolution order (all lazy, guarded):
      1. llm_client: ``get_llm_client(provider_id)``, built from the settings and closed
                     when the job ends.
      2. memory_writer: ``MemoryWriter(paths.memory_dir)``.

    Graceful degradation: if the writer OR llm_client cannot be resolved (no key, or
    the user changed the provider since the job was queued) the handler logs a WARNING
    and returns a ``"skipped:..."`` status; it does NOT raise.  A raise would mark the
    job FAILED and trigger an unhelpful retry loop on every restart.

    Injection points (for tests; pass as keyword args):
      _llm_client_factory:     0-arg callable returning a fake LLM client.
      _memory_writer_factory:  0-arg callable returning a fake MemoryWriter.
    """
    if not text:
        logger.debug("handle_extract_fact: empty text; skipping")
        return "skipped:empty_text"

    payload: dict[str, Any] = {"session_id": session_id, "provider_id": provider_id}
    ctx = build_job_context(
        payload,
        _llm_client_factory=_llm_client_factory,
        _memory_writer_factory=_memory_writer_factory,
    )

    # Typed extraction writes the memory files through the MemoryWriter (BB-138).
    if ctx.memory_writer is None:
        logger.warning(
            "handle_extract_fact: memory writer not available; skipping. session=%r text_len=%d",
            session_id,
            len(text),
        )
        return "skipped:no_writer"

    if ctx.llm_client is None:
        logger.warning(
            "handle_extract_fact: no usable model provider; skipping. session=%r text_len=%d",
            session_id,
            len(text),
        )
        return "skipped:no_llm_client"

    from hachi.core.agent import SpendCapReachedError

    try:
        has_reminder = more.get("has_reminder") is True  # Older jobs in the queue don't say.
        result = _extract_unless_forgotten(
            ctx, text, message_id, said_on=said_on, has_reminder=has_reminder
        )
        logger.debug("handle_extract_fact: completed session=%r result=%r", session_id, result)
        return result
    except SpendCapReachedError:
        return "skipped:spend_cap"  # the client logged the cap
    except Exception as exc:
        # Catch-all so a transient LLM error doesn't permanently fail the job.
        # The exception is logged at WARNING (not ERROR) so operators see it without
        # triggering high-severity alerts for routine API hiccups.
        logger.warning(
            "handle_extract_fact: extraction failed session=%r: %s",
            session_id,
            exc,
            exc_info=True,
        )
        return f"error:{type(exc).__name__}"
    finally:
        close = getattr(ctx.llm_client, "close", None)
        if callable(close):
            close()


def _extract_unless_forgotten(
    ctx: JobContext, text: str, message_id: int, *, said_on: str, has_reminder: bool
) -> str:
    """Save the facts in a message, but none when the user takes it back before or meanwhile."""
    from hachi.core.memory import FactSource, extract_facts

    session_id = ctx.session_id or ""
    source = FactSource(session_id, message_id) if message_id else None
    if source and _is_taken_back(source):
        return "skipped:forgotten"
    ctx.memory_writer.source = source
    writer = _CarefulWriter(ctx.memory_writer, source) if source else ctx.memory_writer
    result: str = extract_facts(
        text,
        llm_client=ctx.llm_client,
        memory_writer=writer,
        session_id=session_id,
        said_on=said_on,
        has_reminder=has_reminder,
        known=_read_known(ctx.memory_writer, source) if source else {},
    )
    return "skipped:forgotten" if source and _is_taken_back(source) else result


def _read_known(writer: MemoryWriter, message: FactSource) -> dict[str, str]:
    """Return the facts that a message has already taught through a tool, by their ids."""
    known = {}
    for fact_id, text in writer.read_facts_of([message.session_id]).items():
        fact = writer.read_fact(fact_id)
        if fact is not None and message in fact.sources:
            known[fact_id] = text
    return known


@dataclass(frozen=True, slots=True)
class _CarefulWriter:
    """Saves the facts that a model found in a message, unless the user takes it back.

    What a tool saved from the same message stays, because only the user knows whether that
    should go too (BB-851). So does what another message says too (BB-861).
    """

    writer: MemoryWriter
    message: FactSource

    def write_nodes(self, nodes: list[MemoryNode], session_id: str = "") -> int:
        """Save *nodes*, and return how many there are."""
        if _is_taken_back(self.message):
            return 0
        sessions = [self.message.session_id]
        before = self.writer.read_facts_of(sessions)
        written: int = self.writer.write_nodes(nodes, session_id=session_id)
        if _is_taken_back(self.message):  # Between the two lines above.
            names = {node.name for node in nodes}
            for fact_id in self.writer.read_facts_of(sessions):
                is_new = fact_id not in before or fact_id.rpartition(":")[2] in names
                fact = self.writer.read_fact(fact_id) if is_new else None
                if fact is not None and set(fact.sources) == {self.message}:
                    self.writer.forget_fact(fact_id)
        return written

    def edit_node(self, node_id: str, change: Callable[[str, str], str]) -> bool:
        """Change a saved fact, unless it is gone, and return whether that changed anything."""
        return bool(self.writer.edit_node(node_id, change))


def _is_taken_back(message: FactSource) -> bool:
    """Return whether the user deleted a message or made Hachi forget it."""
    from hachi.core.sessions import SessionStore

    store = SessionStore()
    try:
        turn = store.turns.find(message.session_id, message.message_id)
    finally:
        store.shutdown()
    return turn is None or turn.is_forgotten


class FactExtractionError(HachiError):
    """The search for facts in a message failed, and may work later."""


def retry_extract_fact(**payload: Any) -> str:
    """Run :func:`handle_extract_fact`, and raise if it failed, so the worker tries again.

    Raises:
        FactExtractionError: If the model call or the write failed (BB-1447).
    """
    result = handle_extract_fact(**payload)
    if result.startswith("error:"):
        raise FactExtractionError(f"no facts were saved from a message ({result[6:]})")
    return result


# ---------------------------------------------------------------------------
# Handler: generate_title
# ---------------------------------------------------------------------------


def handle_generate_title(
    session_id: str = "",
    user_message: str = "",
    assistant_message: str = "",
    **_kwargs: Any,
) -> str:
    """Durable handler for background session title generation.

    Replaces the former ``func=`` closure in orchestrator.py so title jobs survive restart.

    The durable path does NOT have an LLM client in the serializable payload, so
    it uses :func:`~hachi.core.sessions.fallback_title` (deterministic
    truncation of the first user message line) rather than an LLM call.  This is
    an acceptable degradation: the goal is a non-empty title on restart, not a
    perfect one.  If an LLM-generated title was produced and stored *before* the
    restart, ``set_session_title`` is idempotent and the stored title wins.

    Payload keys (serializable):
        session_id:        Target session.
        user_message:      First user turn text (primary signal for title).
        assistant_message: First assistant reply (used as context).
    """
    if not session_id or not user_message:
        logger.debug("handle_generate_title: missing session_id or user_message; skipping")
        return "skipped"
    try:
        from hachi.core.sessions import SessionStore, fallback_title

        # Durable context: no LLM client available; use deterministic fallback.
        title = fallback_title(user_message)
        store = SessionStore()
        existing = store.get_session(session_id) if hasattr(store, "get_session") else None
        if existing and existing.get("title"):
            return str(existing["title"])
        if title:
            store.set_session_title(session_id, title)
            logger.debug("handle_generate_title: set title %r for session %r", title, session_id)
        return title or "no title generated"
    except Exception as exc:
        logger.error("handle_generate_title: failed: %s", exc)
        raise


# ---------------------------------------------------------------------------
# Handler: auto_extract (reactive file pipeline seam)
# ---------------------------------------------------------------------------


def handle_auto_extract(
    event_name: str = "",
    event_payload: dict[str, Any] | None = None,
    event_timestamp: str = "",
    event_sequence: int = 0,
    event_bus: EventBus | None = None,
    **_kwargs: Any,
) -> str:
    """Reactive handler for ``file.uploaded`` events.

    Runs the ContentExtractor pipeline on the uploaded file:
      1. Resolve FileMetaStore + LocalStorageProvider from paths.
      2. Extract the text, guard_untrusted-wrap it, store as a sidecar (.txt) blob.
      3. Update FileMeta status → ``extracted``. A file without readable text stays
         ``stored``, and a damaged one becomes ``failed``; both get a ``problem``.
      4. Leave a picture as it is, because the model looks at it with ``view_image``.
      5. Publish ``file.extracted`` on *event_bus*, which ``boot_agent`` binds to the
         session's bus when it registers the handler (BB-158).

    Failures in any step are logged; the handler always returns a status string
    so the JobRegistry marks the job completed (not failed), preventing spurious
    retries on configuration-level mismatches (e.g. extractor unavailable).
    """
    payload = event_payload or {}
    file_id: str = payload.get("file_id", "")
    media_type: str = payload.get("media_type", "")
    name: str = payload.get("name", "")

    if not file_id:
        logger.warning("handle_auto_extract: missing file_id in payload; skipping")
        return "skipped: missing file_id"

    logger.info(
        "handle_auto_extract: processing file_id=%r name=%r media_type=%r seq=%d",
        file_id,
        name,
        media_type,
        event_sequence,
    )

    try:
        from hachi.core.config import get_hachi_paths
        from hachi.core.llm import repair_text
        from hachi.core.security import guard_untrusted
        from hachi.core.storage import (
            DamagedFileError,
            FileMetaStore,
            LocalStorageProvider,
            UnreadableFileError,
            extract_text,
            is_picture,
        )

        paths = get_hachi_paths()
        meta_store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)
        if is_picture(media_type):
            return f"skipped: the model looks at a picture itself: {file_id}"

        try:
            with storage.open(file_id) as blob_stream:
                raw_text = repair_text(extract_text(blob_stream, media_type))
        except DamagedFileError:
            raise
        except UnreadableFileError as exc:
            logger.info("handle_auto_extract: no text in file_id=%r: %s", file_id, exc)
            meta_store.update_status(file_id, "stored", problem=str(exc))
            return f"degraded:no_extractor:{file_id}"

        # Wrap extracted text with guard_untrusted before it can reach the model.
        source = " ".join(f"file:{name or file_id}".split())
        guarded_text, flagged = guard_untrusted(raw_text, source=source)
        if flagged:
            logger.warning(
                "handle_auto_extract: guard_untrusted flagged possible injection in %r",
                file_id,
            )

        # Store guarded text as a sidecar blob under "<file_id>.txt".
        import io as _io

        sidecar_id = f"{file_id}.txt"
        storage.put(sidecar_id, _io.BytesIO(guarded_text.encode("utf-8")))
        meta_store.update_status(file_id, "extracted", extracted_text_ref=sidecar_id)

        logger.info(
            "handle_auto_extract: extracted %d chars from %r → sidecar %r",
            len(guarded_text),
            file_id,
            sidecar_id,
        )

        # Emit file.extracted event.
        _emit_file_extracted(event_bus, file_id, name, media_type, sidecar_id)

        return f"extracted:{file_id}"

    except Exception as exc:
        logger.error("handle_auto_extract: failed for file_id=%r: %s", file_id, exc, exc_info=True)
        # Mark as failed in the meta store (best-effort).
        try:
            from hachi.core.config import get_hachi_paths
            from hachi.core.storage import FileMetaStore, UnreadableFileError

            known = isinstance(exc, UnreadableFileError)
            problem = str(exc) if known else "Hachi couldn't read this file."
            store = FileMetaStore(get_hachi_paths().files_db)
            store.update_status(file_id, "failed", problem=problem)
        except Exception:
            pass
        return f"error:{file_id}:{exc}"


def extract_now(meta: FileMeta) -> FileMeta:
    """Read the text of a stored file at once, and return its updated record.

    Args:
        meta: The record that storing the file returned.
    """
    from hachi.core.config import get_hachi_paths
    from hachi.core.storage import FileMetaStore

    if meta.status == "quarantined":
        return meta
    handle_auto_extract(event_name="file.uploaded", event_payload=meta.model_dump())
    return FileMetaStore(get_hachi_paths().files_db).get(meta.file_id) or meta


def _emit_file_extracted(
    bus: EventBus | None, file_id: str, name: str, media_type: str, sidecar_id: str
) -> None:
    """Publish ``file.extracted`` on *bus*; without one, nobody is listening."""
    if bus is None:
        return
    from hachi.core.events import FILE_EXTRACTED, RuntimeEvent, now_iso

    event = RuntimeEvent(
        name=FILE_EXTRACTED,
        payload={
            "file_id": file_id,
            "name": name,
            "media_type": media_type,
            "sidecar_id": sidecar_id,
        },
        timestamp=now_iso(),
    )
    try:
        bus.publish(event)
    except Exception:
        # Boundary: a failing subscriber doesn't undo the extraction, which is stored.
        logger.warning("_emit_file_extracted: publish failed for %r", file_id, exc_info=True)


# ---------------------------------------------------------------------------
# Handler: resume_run (wake a WAITING run)
# ---------------------------------------------------------------------------


def handle_resume_run(
    run_id: str = "",
    result: dict[str, Any] | None = None,
    retry_of: str = "",
    **_kwargs: Any,
) -> str:
    """Durable handler to resume a WAITING run.

    Dispatched by WaitConditionRegistry.resolve() → job queue so the wake is
    durable and survives a restart between wake scheduling and execution. If no turn can
    start now, the job runs again later, so the task isn't lost (BB-716).
    """
    if not run_id:
        logger.warning("handle_resume_run: missing run_id")
        return "error: missing run_id"
    from hachi.core.runtime.resume import HonestResumeError, resume_run
    from hachi.jobs.queue import JobPostponedError

    try:
        resume_run(run_id, result or {}, *filter(None, [retry_of]))
    except HonestResumeError as exc:
        raise JobPostponedError(str(exc), exc.retry_seconds) from exc
    except Exception as exc:
        logger.error("handle_resume_run: failed to resume %r: %s", run_id, exc)
        raise
    return f"resumed:{run_id}"
