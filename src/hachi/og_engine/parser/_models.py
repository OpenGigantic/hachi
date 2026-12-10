"""The parsed ObjectGraph structures: the file, its metadata, index, changelog, and nodes."""

from pydantic import BaseModel, Field


class OGIndexEntry(BaseModel):
    """A single row in the ::index routing table.

    Each entry maps a node ID to its type, scope, confidence score,
    and searchable keywords, enabling O(1) query routing without
    reading any node content.
    """

    node_id: str = Field(..., description="The unique node identifier this entry routes to.")
    node_type: str = Field(
        default="step", description="Content type (step, concept, warning, example, etc.)."
    )
    scope: str = Field(
        default="all", description="Access scope (all, orchestrator, worker, readonly, admin)."
    )
    confidence: float = Field(
        default=1.0,
        description="Reliability score: 1.0=verified, 0.5=experimental, <0.3=deprecated.",
    )
    keywords: list[str] = Field(
        default_factory=list, description="Searchable keywords for query matching."
    )


class OGFileMeta(BaseModel):
    """File-level metadata parsed from the ::meta block.

    Contains identity, versioning, domain classification, and integrity
    information for the entire .og file.
    """

    title: str = Field(default="", description="Human-readable title of the file.")
    version: str = Field(default="", description="Semantic version string.")
    author: str = Field(default="", description="Author or team identifier.")
    created: str = Field(default="", description="Creation date (ISO format).")
    updated: str = Field(default="", description="Last update date (ISO format).")
    domain: str = Field(
        default="", description="Pipe-separated domain tags (e.g., 'deployment|python|devops')."
    )
    scope: str = Field(default="all", description="Default access scope for the file.")
    tools: str = Field(
        default="",
        description="Pipe-separated tool prefix patterns this role needs "
        "(e.g., 'google_*|slack_*|run_terminal_command').",
    )
    min_agent_version: str = Field(default="", description="Minimum OG Reader version required.")
    checksum: str = Field(default="", description="Integrity verification hash.")


class OGChangelogEntry(BaseModel):
    """A single entry in the ::changelog block.

    Enables delta loading: agents that have previously read this file
    can check only the changelog (~30 tokens) to discover what changed,
    then fetch only the modified nodes.
    """

    date: str = Field(..., description="Date of the change (YYYY-MM-DD).")
    action: str = Field(..., description="Change type: added, updated, deprecated, removed.")
    target: str = Field(..., description="The node ID or reference that was changed.")
    description: str = Field(default="", description="Brief description of the change.")


class OGNode(BaseModel):
    """Represents a single parsed node from an .og file.

    Each node is a self-contained unit of knowledge, behavior, or integration.
    Nodes are the fundamental atomic unit of ObjectGraph: every piece of
    content lives inside a node, and every node is independently addressable.
    """

    name: str = Field(..., description="The unique identifier of the node.")
    source_file: str = Field(
        default="", description="The absolute path to the .og file this node was parsed from."
    )

    # Metadata extracted from ->[:key=value] edges
    role: str = Field(
        default="general",
        description="The functional role (e.g., 'skill', 'rule', 'integration', 'env').",
    )
    scope: str = Field(
        default="public", description="Access scope (e.g., 'public', 'private', 'internal')."
    )
    keywords: list[str] = Field(
        default_factory=list, description="Searchable keywords for O(1) routing."
    )
    requires: list[str] = Field(
        default_factory=list, description="Names of other nodes this node depends on."
    )
    requires_auth: list[str] = Field(
        default_factory=list,
        description="Auth tokens required for this node (from ->[:requires_auth=...]).",
    )

    # Content blocks (ordered by reading pass depth)
    dense: str = Field(
        default="", description="Compressed keyword summary for Pass 2 (~10-15 tokens)."
    )
    full: str = Field(default="", description="Complete human-readable prose for Pass 3.")
    summary: str = Field(default="", description="Pre-written human summary of a long node.")
    code_blocks: dict[str, str] = Field(
        default_factory=dict,
        description="Executable code blocks keyed by language (e.g., {'python': '...'}).",
    )
    steps: list[str] = Field(
        default_factory=list, description="Ordered sequence of steps the agent must follow."
    )
    list_items: list[str] = Field(default_factory=list, description="Unordered enumerable items.")
    table: str = Field(default="", description="Structured data table (never paraphrased by LLM).")
    warning: str = Field(
        default="", description="Critical callout (always read, even in dense-only passes)."
    )
    note: str = Field(default="", description="Informational aside (lower priority than warning).")
    example: str = Field(
        default="", description="Concrete illustration (skippable via skip-if-known)."
    )
    reference: dict[str, str] = Field(
        default_factory=dict, description="External link or citation (url, title, accessed)."
    )

    # Agent behavior blocks
    assertions: list[str] = Field(
        default_factory=list, description="Executable validation conditions the agent MUST verify."
    )

    # Navigation blocks
    edges: list[str] = Field(
        default_factory=list,
        description="Typed relationship declarations (e.g., '->[:requires] install').",
    )
    traverse: dict[str, str] = Field(
        default_factory=dict, description="Traversal hints (entry, depth-limit, priority, avoid)."
    )

    # Integration blocks (for role=integration and role=env nodes)
    config: dict[str, str] = Field(
        default_factory=dict, description="Key-value configuration for integrations."
    )
    tool_def: dict[str, str] = Field(
        default_factory=dict, description="Tool definition for LLM registration."
    )

    # API definitions for Universal REST Adapter
    api_defs: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="API definitions parsed from ::api[name] blocks."
    )


class OGFile(BaseModel):
    """Represents a fully parsed .og file with file-level metadata and all nodes.

    This is the top-level container returned by parse_og_file(). It separates
    file-level concerns (meta, index, schema, changelog) from node-level content,
    enabling the 3-Pass Reading Model:

        Pass 1: Agent reads OGFile.index (~30 tokens) to know what exists.
        Pass 2: Agent reads specific OGNode.dense blocks for compressed context.
        Pass 3: Agent reads OGNode.full blocks for complete execution details.
    """

    source_file: str = Field(default="", description="Absolute path to the .og file.")
    meta: OGFileMeta = Field(
        default_factory=OGFileMeta, description="File-level metadata from ::meta block."
    )
    index: list[OGIndexEntry] = Field(
        default_factory=list, description="Query routing table from ::index block."
    )
    og_schema: dict[str, str] = Field(
        default_factory=dict, description="Domain type definitions from ::schema block."
    )
    changelog: list[OGChangelogEntry] = Field(
        default_factory=list, description="Delta loading entries from ::changelog block."
    )
    nodes: list[OGNode] = Field(default_factory=list, description="All parsed content nodes.")

    def get_index_prompt(self) -> str:
        """Format the index as a compact routing table for a sub-agent's system prompt.

        Returns a token-efficient string that gives the agent a complete map of
        the file's contents without reading any node bodies.

        Returns:
            A formatted string like:
            # node-id       | type    | scope  | conf | keywords
            install         | step    | all    | 0.99 | install, setup, pip
        """
        if not self.index:
            return ""

        lines = ["# node-id | type | scope | conf | keywords"]
        for entry in self.index:
            kw_str = ", ".join(entry.keywords)
            lines.append(
                f"  {entry.node_id} | {entry.node_type} | {entry.scope} | "
                f"{entry.confidence} | {kw_str}"
            )
        return "\n".join(lines)

    def get_node_by_id(self, node_id: str) -> OGNode | None:
        """Retrieve a specific node by its name/ID.

        Args:
            node_id: The unique identifier of the node.

        Returns:
            The matching OGNode, or None if not found.
        """
        for node in self.nodes:
            if node.name == node_id:
                return node
        return None

    def filter_by_scope(self, agent_role: str = "all") -> "OGFile":
        """Return a filtered copy of this file containing only nodes visible to the given role.

        Implements Role-Based Access Control (RBAC) at the file level. Nodes with
        scope='all' are always included. Other nodes are only included if their
        scope matches the agent_role.

        Args:
            agent_role: The role of the requesting agent (e.g., 'orchestrator', 'worker').

        Returns:
            A new OGFile with filtered nodes and index entries.
        """
        filtered_nodes = [n for n in self.nodes if n.scope in ("all", "public", agent_role)]
        filtered_index = [e for e in self.index if e.scope in ("all", agent_role)]
        return OGFile(
            source_file=self.source_file,
            meta=self.meta,
            index=filtered_index,
            og_schema=self.og_schema,
            changelog=self.changelog,
            nodes=filtered_nodes,
        )
