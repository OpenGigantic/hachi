"""Settings, paths, and first-run setup.

Code outside this package imports only the names below. The modules inside are
private: ``_settings`` defines the settings models, ``_loader`` reads them from the
settings files and the environment (the one place that reads environment
variables), ``_saved_settings`` changes the settings file under a lock, ``_validate``
checks the loaded settings, ``_settings_problems`` finds misspelled keys and bad values in
the file, ``_cost_caps`` checks a spending cap that the
user sets, ``_enforced_caps`` adds the caps that the environment sets, ``_paths``
resolves Hachi's folders, ``_timezones`` resolves the user's timezone, ``_permission_tier``
saves the permission tier and tells which one is in force, ``_onboarding`` runs
first-run setup, ``_automatic_provider`` finds a provider that it may choose by itself,
``_first_start`` keeps it off a provider the user chose, ``_installation`` tells how Hachi
was installed, and ``_suggestion_chips`` picks the starter prompts.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.config._automatic_provider import find_chosen_provider, find_ready_provider
    from hachi.core.config._cost_caps import InvalidCostCapError, parse_cost_cap
    from hachi.core.config._enforced_caps import resolve_enforced_caps
    from hachi.core.config._first_start import (
        check_settings_text,
        load_saved_settings,
        load_usable_config,
        write_first_permissions,
    )
    from hachi.core.config._installation import (
        ONLY_THE_USER_INSTALLS,
        how_to_add,
        install_command,
    )
    from hachi.core.config._loader import (
        load_effective_config,
        read_env,
        set_env,
        set_env_default,
        unset_env,
        write_global_config,
    )
    from hachi.core.config._model_change import retarget_routing_candidates
    from hachi.core.config._onboarding import (
        PROVIDER_KEY_URLS,
        OnboardingService,
        ProviderProbeResult,
        SetupTier,
        default_api_key_env_for,
        default_model_for,
        forget_provider_api_key,
        is_own_server,
        key_variable_for,
        looks_like_env_var_name,
        persist_provider_api_key,
        persist_provider_api_key_with_fallback,
        probe_provider_connection,
        provider_requires_api_key,
        resolve_provider_model,
    )
    from hachi.core.config._paths import HachiPaths, ensure_directories, get_hachi_paths
    from hachi.core.config._permission_tier import (
        PermissionsInForce,
        permissions_in_force,
        save_permission_tier,
        write_missing_permissions,
    )
    from hachi.core.config._provider_answers import (
        HIDDEN_VALUE,
        apply_connection_answers,
        fill_hidden_headers,
        is_same_address,
    )
    from hachi.core.config._provider_keys import (
        ANTHROPIC_ADDRESS,
        locate_server,
        other_anthropic_address,
        sendable_key_variable,
        takes_anthropic_key,
    )
    from hachi.core.config._saved_settings import (
        edit_saved_settings,
        edit_settings_document,
        lock_settings,
        remove_mcp_server_setting,
        use_provider_in_force,
    )
    from hachi.core.config._settings import (
        DEFAULT_MODEL,
        EvalReportSettings,
        EventsSettings,
        JobsSettings,
        LimitsSettings,
        MemorySettings,
        ObservabilitySettings,
        PermissionTier,
        ProviderKind,
        ProviderSettings,
        ResolvedConfig,
        RetentionSettings,
        RoutingSettings,
        SearchSettings,
        VoiceSettings,
        default_config,
    )
    from hachi.core.config._settings_problems import (
        SettingsFileError,
        SettingsProblem,
        find_bad_values,
        find_unknown_keys,
    )
    from hachi.core.config._suggestion_chips import chips_for_context, render_chips_text
    from hachi.core.config._timezones import DEFAULT_TIMEZONE, resolve_timezone_name, resolve_tzinfo
    from hachi.core.config._validate import check_max_active_tokens_env, validate_config

_EXPORTS = {
    "find_chosen_provider": "_automatic_provider",
    "find_ready_provider": "_automatic_provider",
    "SettingsProblem": "_settings_problems",
    "find_bad_values": "_settings_problems",
    "find_unknown_keys": "_settings_problems",
    "InvalidCostCapError": "_cost_caps",
    "parse_cost_cap": "_cost_caps",
    "SettingsFileError": "_settings_problems",
    "resolve_enforced_caps": "_enforced_caps",
    "check_settings_text": "_first_start",
    "load_saved_settings": "_first_start",
    "load_usable_config": "_first_start",
    "write_first_permissions": "_first_start",
    "ONLY_THE_USER_INSTALLS": "_installation",
    "how_to_add": "_installation",
    "install_command": "_installation",
    "load_effective_config": "_loader",
    "read_env": "_loader",
    "set_env": "_loader",
    "set_env_default": "_loader",
    "unset_env": "_loader",
    "write_global_config": "_loader",
    "PermissionsInForce": "_permission_tier",
    "permissions_in_force": "_permission_tier",
    "save_permission_tier": "_permission_tier",
    "write_missing_permissions": "_permission_tier",
    "HIDDEN_VALUE": "_provider_answers",
    "apply_connection_answers": "_provider_answers",
    "fill_hidden_headers": "_provider_answers",
    "is_same_address": "_provider_answers",
    "ANTHROPIC_ADDRESS": "_provider_keys",
    "locate_server": "_provider_keys",
    "other_anthropic_address": "_provider_keys",
    "sendable_key_variable": "_provider_keys",
    "takes_anthropic_key": "_provider_keys",
    "OnboardingService": "_onboarding",
    "PROVIDER_KEY_URLS": "_onboarding",
    "ProviderProbeResult": "_onboarding",
    "SetupTier": "_onboarding",
    "default_api_key_env_for": "_onboarding",
    "default_model_for": "_onboarding",
    "is_own_server": "_onboarding",
    "key_variable_for": "_onboarding",
    "forget_provider_api_key": "_onboarding",
    "looks_like_env_var_name": "_onboarding",
    "persist_provider_api_key": "_onboarding",
    "persist_provider_api_key_with_fallback": "_onboarding",
    "probe_provider_connection": "_onboarding",
    "provider_requires_api_key": "_onboarding",
    "resolve_provider_model": "_onboarding",
    "retarget_routing_candidates": "_model_change",
    "HachiPaths": "_paths",
    "ensure_directories": "_paths",
    "get_hachi_paths": "_paths",
    "edit_saved_settings": "_saved_settings",
    "edit_settings_document": "_saved_settings",
    "lock_settings": "_saved_settings",
    "remove_mcp_server_setting": "_saved_settings",
    "use_provider_in_force": "_saved_settings",
    "DEFAULT_MODEL": "_settings",
    "EvalReportSettings": "_settings",
    "EventsSettings": "_settings",
    "JobsSettings": "_settings",
    "LimitsSettings": "_settings",
    "MemorySettings": "_settings",
    "ObservabilitySettings": "_settings",
    "PermissionTier": "_settings",
    "ProviderKind": "_settings",
    "ProviderSettings": "_settings",
    "ResolvedConfig": "_settings",
    "RetentionSettings": "_settings",
    "RoutingSettings": "_settings",
    "SearchSettings": "_settings",
    "VoiceSettings": "_settings",
    "default_config": "_settings",
    "chips_for_context": "_suggestion_chips",
    "render_chips_text": "_suggestion_chips",
    "DEFAULT_TIMEZONE": "_timezones",
    "resolve_timezone_name": "_timezones",
    "resolve_tzinfo": "_timezones",
    "check_max_active_tokens_env": "_validate",
    "validate_config": "_validate",
}

__all__ = [
    "ANTHROPIC_ADDRESS",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEZONE",
    "HIDDEN_VALUE",
    "ONLY_THE_USER_INSTALLS",
    "PROVIDER_KEY_URLS",
    "EvalReportSettings",
    "EventsSettings",
    "HachiPaths",
    "InvalidCostCapError",
    "JobsSettings",
    "LimitsSettings",
    "MemorySettings",
    "ObservabilitySettings",
    "OnboardingService",
    "PermissionTier",
    "PermissionsInForce",
    "ProviderKind",
    "ProviderProbeResult",
    "ProviderSettings",
    "ResolvedConfig",
    "RetentionSettings",
    "RoutingSettings",
    "SearchSettings",
    "SettingsFileError",
    "SettingsProblem",
    "SetupTier",
    "VoiceSettings",
    "apply_connection_answers",
    "check_max_active_tokens_env",
    "check_settings_text",
    "chips_for_context",
    "default_api_key_env_for",
    "default_config",
    "default_model_for",
    "edit_saved_settings",
    "edit_settings_document",
    "ensure_directories",
    "fill_hidden_headers",
    "find_bad_values",
    "find_chosen_provider",
    "find_ready_provider",
    "find_unknown_keys",
    "forget_provider_api_key",
    "get_hachi_paths",
    "how_to_add",
    "install_command",
    "is_own_server",
    "is_same_address",
    "key_variable_for",
    "load_effective_config",
    "load_saved_settings",
    "load_usable_config",
    "locate_server",
    "lock_settings",
    "looks_like_env_var_name",
    "other_anthropic_address",
    "parse_cost_cap",
    "permissions_in_force",
    "persist_provider_api_key",
    "persist_provider_api_key_with_fallback",
    "probe_provider_connection",
    "provider_requires_api_key",
    "read_env",
    "remove_mcp_server_setting",
    "render_chips_text",
    "resolve_enforced_caps",
    "resolve_provider_model",
    "resolve_timezone_name",
    "resolve_tzinfo",
    "retarget_routing_candidates",
    "save_permission_tier",
    "sendable_key_variable",
    "set_env",
    "set_env_default",
    "takes_anthropic_key",
    "unset_env",
    "use_provider_in_force",
    "validate_config",
    "write_first_permissions",
    "write_global_config",
    "write_missing_permissions",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
