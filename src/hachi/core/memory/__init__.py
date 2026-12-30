"""Storing, indexing, and recalling memory (ADR-0009).

Code outside this package imports only the names below. The modules inside are
private: ``_session`` keeps a session's conversation and extracts facts from it,
``_writer`` and ``_index`` write and search the
``.og`` memory files, ``_vectors`` and ``_embeddings`` add vector search, and
``_provider`` is the interface the rest of Hachi talks to, and ``_backends``
picks the backend that implements it.
"""

from hachi.core.memory._backends import (
    SEMANTIC_MEMORY_INSTALL,
    describe_backend,
    effective_backend,
    open_memory,
    resolve_provider,
)
from hachi.core.memory._backup import MEMORY_FOLDER, RECORDS_FILE, back_up_memory
from hachi.core.memory._conversation import ConversationMemory, IterationState
from hachi.core.memory._embeddings import (
    MINILM_NAME,
    EmbeddingError,
    EmbeddingModelNotDownloadedError,
    MiniLMEmbedder,
    download_minilm,
)
from hachi.core.memory._episodes import (
    add_episodes,
    save_missing_episodes,
    save_session_episode,
)
from hachi.core.memory._fact_sources import FactHistory, FactSource
from hachi.core.memory._file_providers import FTS5MemoryProvider, SqliteMemoryProvider
from hachi.core.memory._gardener import (
    GardeningProposal,
    GardeningResult,
    MemoryGardener,
    ProposalKind,
)
from hachi.core.memory._graph import (
    GraphNode,
    compose_resume_pack,
    expand_graph,
    parse_memory_file,
    retrieve_and_compose,
)
from hachi.core.memory._graph_recall import build_graph_recall_section
from hachi.core.memory._history_window import parse_active_token_budget
from hachi.core.memory._importer import ImportResult, ingest, parse_file
from hachi.core.memory._in_memory_provider import InMemoryProvider
from hachi.core.memory._index import MemoryIndex, rrf_merge
from hachi.core.memory._llm_client import get_llm_client
from hachi.core.memory._open_questions import separate_questions
from hachi.core.memory._own_text import is_own_text
from hachi.core.memory._profiles import (
    LIMIT_REACHED,
    PROFILE_CATEGORIES,
    PROFILE_LIMIT,
    Profile,
    profile_file,
)
from hachi.core.memory._provider import MemoryCounts, MemoryProvider, MemoryUnavailableError
from hachi.core.memory._recall import (
    MemorySources,
    RecalledItem,
    message_texts,
    recall_for_message,
    recall_turns,
    render_recall,
)
from hachi.core.memory._records import (
    Delegation,
    LoggedDelegation,
    MemoryRecords,
    QuarantinedWrite,
    delegation_fact,
)
from hachi.core.memory._redaction import redact_text
from hachi.core.memory._rewind import TurnCheckpoint
from hachi.core.memory._session import MemoryManager, build_episode_summary, extract_facts
from hachi.core.memory._snapshot import continue_snapshot, file_snapshot
from hachi.core.memory._turn_changes import (
    MemoryChanges,
    current_changes,
    note_forgotten_fact,
    note_reminder,
    watch_memory,
)
from hachi.core.memory._vectors import VectorStore, vector_search_supported
from hachi.core.memory._writer import MemoryNode, MemoryWriter

__all__ = [
    "LIMIT_REACHED",
    "MEMORY_FOLDER",
    "MINILM_NAME",
    "PROFILE_CATEGORIES",
    "PROFILE_LIMIT",
    "RECORDS_FILE",
    "SEMANTIC_MEMORY_INSTALL",
    "ConversationMemory",
    "Delegation",
    "EmbeddingError",
    "EmbeddingModelNotDownloadedError",
    "FTS5MemoryProvider",
    "FactHistory",
    "FactSource",
    "GardeningProposal",
    "GardeningResult",
    "GraphNode",
    "ImportResult",
    "InMemoryProvider",
    "IterationState",
    "LoggedDelegation",
    "MemoryChanges",
    "MemoryCounts",
    "MemoryGardener",
    "MemoryIndex",
    "MemoryManager",
    "MemoryNode",
    "MemoryProvider",
    "MemoryRecords",
    "MemorySources",
    "MemoryUnavailableError",
    "MemoryWriter",
    "MiniLMEmbedder",
    "Profile",
    "ProposalKind",
    "QuarantinedWrite",
    "RecalledItem",
    "SqliteMemoryProvider",
    "TurnCheckpoint",
    "VectorStore",
    "add_episodes",
    "back_up_memory",
    "build_episode_summary",
    "build_graph_recall_section",
    "compose_resume_pack",
    "continue_snapshot",
    "current_changes",
    "delegation_fact",
    "describe_backend",
    "download_minilm",
    "effective_backend",
    "expand_graph",
    "extract_facts",
    "file_snapshot",
    "get_llm_client",
    "ingest",
    "is_own_text",
    "message_texts",
    "note_forgotten_fact",
    "note_reminder",
    "open_memory",
    "parse_active_token_budget",
    "parse_file",
    "parse_memory_file",
    "profile_file",
    "recall_for_message",
    "recall_turns",
    "redact_text",
    "render_recall",
    "resolve_provider",
    "retrieve_and_compose",
    "rrf_merge",
    "save_missing_episodes",
    "save_session_episode",
    "separate_questions",
    "vector_search_supported",
    "watch_memory",
]
