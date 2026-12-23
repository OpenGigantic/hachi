"""Permissions, approvals, secrets, sandboxing, rate limits, and untrusted input."""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.security._approvals import (
        ActionApprover,
        HandlerApprover,
        PolicyApprover,
        RegistryApprover,
        get_approval_registry,
    )
    from hachi.core.security._archive_safety import ArchiveSecurityError, safe_extract
    from hachi.core.security._ask_before import AskBefore
    from hachi.core.security._bounded_store import (
        SECRET_STORE_TIMEOUT_S,
        SecretStoreTimeoutError,
        set_secret_with_timeout,
    )
    from hachi.core.security._command_policy import (
        command_words,
        path_candidates,
        refuse_command,
        refuse_launch,
        split_command,
    )
    from hachi.core.security._credential_vault import CredentialVault
    from hachi.core.security._dotenv_store import (
        read_dotenv_value,
        remove_dotenv_value,
        write_dotenv_value,
    )
    from hachi.core.security._memory_guard import scan
    from hachi.core.security._net_guard import (
        ValidationResult,
        ip_is_public,
        pin_url_candidates,
        pin_url_to_resolved_ip,
        validate_outbound_url,
    )
    from hachi.core.security._permissions import (
        InteractivePermissionGate,
        PermissionDecision,
        PermissionGate,
        PermissionRequest,
        PermissionResult,
        generate_permissions_og,
        permissions_hint,
    )
    from hachi.core.security._permissions_file import (
        TierChange,
        read_permissions_tier,
        set_permissions_tier,
    )
    from hachi.core.security._process_containment import run_contained
    from hachi.core.security._rate_limit import OutboundRateLimiter, RateLimiter
    from hachi.core.security._read_only_tier import ToolAccess, is_read_only
    from hachi.core.security._repository_exposure import (
        blocked_folder_in,
        is_harmless_git_command,
    )
    from hachi.core.security._sandbox import (
        SandboxBackend,
        container_backend_available,
        create_sandbox_backend,
        sandbox_audit_finding,
    )
    from hachi.core.security._secret_scanner import (
        ALLOWLIST_FILENAME,
        TreeScanError,
        load_allowlist,
        outbound_redaction_disabled,
        redact_outbound,
        redact_secrets,
        redact_structure,
        scan_tree,
        secret_fingerprint,
    )
    from hachi.core.security._secret_store import (
        SecretStore,
        create_default_secret_store,
        read_secret_store_backend,
    )
    from hachi.core.security._tier_descriptions import TIER_DESCRIPTIONS, TierDescription
    from hachi.core.security._turn_approvals import (
        APPROVAL_TIMEOUT_SECONDS,
        SwitchGate,
        TurnApprovals,
        build_session_permissions,
        person_attached,
        tool_approvals,
        turn_approvals,
    )
    from hachi.core.security._untrusted_content import (
        UNTRUSTED_MARK,
        guard_untrusted,
        take_guarded_part,
        truncate_guarded,
    )

_EXPORTS = {
    "ActionApprover": "_approvals",
    "HandlerApprover": "_approvals",
    "PolicyApprover": "_approvals",
    "RegistryApprover": "_approvals",
    "get_approval_registry": "_approvals",
    "ArchiveSecurityError": "_archive_safety",
    "AskBefore": "_ask_before",
    "safe_extract": "_archive_safety",
    "SECRET_STORE_TIMEOUT_S": "_bounded_store",
    "SecretStoreTimeoutError": "_bounded_store",
    "set_secret_with_timeout": "_bounded_store",
    "command_words": "_command_policy",
    "path_candidates": "_command_policy",
    "refuse_command": "_command_policy",
    "refuse_launch": "_command_policy",
    "split_command": "_command_policy",
    "CredentialVault": "_credential_vault",
    "remove_dotenv_value": "_dotenv_store",
    "write_dotenv_value": "_dotenv_store",
    "scan": "_memory_guard",
    "ValidationResult": "_net_guard",
    "ip_is_public": "_net_guard",
    "pin_url_candidates": "_net_guard",
    "pin_url_to_resolved_ip": "_net_guard",
    "validate_outbound_url": "_net_guard",
    "InteractivePermissionGate": "_permissions",
    "PermissionDecision": "_permissions",
    "PermissionGate": "_permissions",
    "PermissionRequest": "_permissions",
    "PermissionResult": "_permissions",
    "generate_permissions_og": "_permissions",
    "permissions_hint": "_permissions",
    "blocked_folder_in": "_repository_exposure",
    "is_harmless_git_command": "_repository_exposure",
    "TIER_DESCRIPTIONS": "_tier_descriptions",
    "TierDescription": "_tier_descriptions",
    "TierChange": "_permissions_file",
    "read_permissions_tier": "_permissions_file",
    "set_permissions_tier": "_permissions_file",
    "run_contained": "_process_containment",
    "OutboundRateLimiter": "_rate_limit",
    "RateLimiter": "_rate_limit",
    "ToolAccess": "_read_only_tier",
    "is_read_only": "_read_only_tier",
    "SandboxBackend": "_sandbox",
    "container_backend_available": "_sandbox",
    "create_sandbox_backend": "_sandbox",
    "sandbox_audit_finding": "_sandbox",
    "ALLOWLIST_FILENAME": "_secret_scanner",
    "TreeScanError": "_secret_scanner",
    "load_allowlist": "_secret_scanner",
    "outbound_redaction_disabled": "_secret_scanner",
    "redact_outbound": "_secret_scanner",
    "redact_secrets": "_secret_scanner",
    "redact_structure": "_secret_scanner",
    "scan_tree": "_secret_scanner",
    "secret_fingerprint": "_secret_scanner",
    "SecretStore": "_secret_store",
    "create_default_secret_store": "_secret_store",
    "read_dotenv_value": "_dotenv_store",
    "read_secret_store_backend": "_secret_store",
    "APPROVAL_TIMEOUT_SECONDS": "_turn_approvals",
    "SwitchGate": "_turn_approvals",
    "TurnApprovals": "_turn_approvals",
    "build_session_permissions": "_turn_approvals",
    "person_attached": "_turn_approvals",
    "tool_approvals": "_turn_approvals",
    "turn_approvals": "_turn_approvals",
    "UNTRUSTED_MARK": "_untrusted_content",
    "guard_untrusted": "_untrusted_content",
    "take_guarded_part": "_untrusted_content",
    "truncate_guarded": "_untrusted_content",
}

__all__ = [
    "ALLOWLIST_FILENAME",
    "APPROVAL_TIMEOUT_SECONDS",
    "SECRET_STORE_TIMEOUT_S",
    "TIER_DESCRIPTIONS",
    "UNTRUSTED_MARK",
    "ActionApprover",
    "ArchiveSecurityError",
    "AskBefore",
    "CredentialVault",
    "HandlerApprover",
    "InteractivePermissionGate",
    "OutboundRateLimiter",
    "PermissionDecision",
    "PermissionGate",
    "PermissionRequest",
    "PermissionResult",
    "PolicyApprover",
    "RateLimiter",
    "RegistryApprover",
    "SandboxBackend",
    "SecretStore",
    "SecretStoreTimeoutError",
    "SwitchGate",
    "TierChange",
    "TierDescription",
    "ToolAccess",
    "TreeScanError",
    "TurnApprovals",
    "ValidationResult",
    "blocked_folder_in",
    "build_session_permissions",
    "command_words",
    "container_backend_available",
    "create_default_secret_store",
    "create_sandbox_backend",
    "generate_permissions_og",
    "get_approval_registry",
    "guard_untrusted",
    "ip_is_public",
    "is_harmless_git_command",
    "is_read_only",
    "load_allowlist",
    "outbound_redaction_disabled",
    "path_candidates",
    "permissions_hint",
    "person_attached",
    "pin_url_candidates",
    "pin_url_to_resolved_ip",
    "read_dotenv_value",
    "read_permissions_tier",
    "read_secret_store_backend",
    "redact_outbound",
    "redact_secrets",
    "redact_structure",
    "refuse_command",
    "refuse_launch",
    "remove_dotenv_value",
    "run_contained",
    "safe_extract",
    "sandbox_audit_finding",
    "scan",
    "scan_tree",
    "secret_fingerprint",
    "set_permissions_tier",
    "set_secret_with_timeout",
    "split_command",
    "take_guarded_part",
    "tool_approvals",
    "truncate_guarded",
    "turn_approvals",
    "validate_outbound_url",
    "write_dotenv_value",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
