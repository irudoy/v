"""Public facade for the CAN Telemetry v3 firmware feature."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches.core.facade import resolve_facade

if TYPE_CHECKING:
    from patches.can_telemetry.can_telemetry import (
        CONFIG_INTEGRITY,
        CONFIG_MAGIC,
        CONFIG_SIZE,
        CONFIG_VERSION,
        CONTROL_CAN_ID_OFFSET,
        MAX_BASE_CAN_ID,
        STOCK_MAILBOX_RECORD,
        Configuration,
        default_configuration,
    )
    from patches.can_telemetry.can_telemetry_assembly import (
        DEFAULT_PAYLOADS,
        SOURCE_LABELS,
        load_payloads,
        render_payloads,
        validate_assembly_sources,
        validate_instruction_semantics,
    )
    from patches.can_telemetry.can_telemetry_compose import (
        Composition,
        ExpectedComposition,
        build_base_composition,
        build_expected,
        compose,
        composition_write_ranges,
        validate_composed,
        validated_blobs,
        validated_configuration,
    )
    from patches.can_telemetry.can_telemetry_layout import (
        DEFAULT_MANIFEST,
        Layout,
        RamLayout,
        export_romviz,
        load_layout,
        validate_assembled_blob,
        validate_base_composition,
        validate_structure,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        ZERO_SHA256,
        LockError,
        Locks,
        UnitLock,
        locks_of,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        apply as apply_locks,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        changes as lock_changes,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        counted as counted_locks,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        derive as derive_locks,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        load_text as load_layout_text,
    )
    from patches.can_telemetry.can_telemetry_locks import (
        render as render_locks,
    )
    from patches.can_telemetry.can_telemetry_profile import (
        DEFAULT_IDENTITY,
        DEFAULT_SCHEMA,
        DEFAULT_SOURCE,
        DEFAULT_SPECIFICATION,
        DEFAULT_TABLES,
        DEFAULT_WATCH_CATALOG,
        Field,
        FrameSpec,
        Manifest,
        load_manifest,
    )
    from patches.can_telemetry.can_telemetry_stage import PatchResult, patch_image
    from patches.core.publish import PatchError

_DOM = "patches.can_telemetry.can_telemetry"
_ASM = "patches.can_telemetry.can_telemetry_assembly"
_CMP = "patches.can_telemetry.can_telemetry_compose"
_LAY = "patches.can_telemetry.can_telemetry_layout"
_LCK = "patches.can_telemetry.can_telemetry_locks"
_PRF = "patches.can_telemetry.can_telemetry_profile"
_STG = "patches.can_telemetry.can_telemetry_stage"

_EXPORTS: dict[str, tuple[str, str]] = {
    "PatchError": ("patches.core.publish", "PatchError"),
    **{
        name: (_DOM, name)
        for name in (
            "CONFIG_INTEGRITY",
            "CONFIG_MAGIC",
            "CONFIG_SIZE",
            "CONFIG_VERSION",
            "CONTROL_CAN_ID_OFFSET",
            "MAX_BASE_CAN_ID",
            "STOCK_MAILBOX_RECORD",
            "Configuration",
            "default_configuration",
        )
    },
    **{
        name: (_ASM, name)
        for name in (
            "DEFAULT_PAYLOADS",
            "SOURCE_LABELS",
            "load_payloads",
            "render_payloads",
            "validate_assembly_sources",
            "validate_instruction_semantics",
        )
    },
    **{
        name: (_CMP, name)
        for name in (
            "Composition",
            "ExpectedComposition",
            "build_base_composition",
            "build_expected",
            "compose",
            "composition_write_ranges",
            "validate_composed",
            "validated_blobs",
            "validated_configuration",
        )
    },
    **{
        name: (_LAY, name)
        for name in (
            "DEFAULT_MANIFEST",
            "Layout",
            "RamLayout",
            "export_romviz",
            "load_layout",
            "validate_assembled_blob",
            "validate_base_composition",
            "validate_structure",
        )
    },
    "ZERO_SHA256": (_LCK, "ZERO_SHA256"),
    "LockError": (_LCK, "LockError"),
    "Locks": (_LCK, "Locks"),
    "UnitLock": (_LCK, "UnitLock"),
    "apply_locks": (_LCK, "apply"),
    "lock_changes": (_LCK, "changes"),
    "counted_locks": (_LCK, "counted"),
    "derive_locks": (_LCK, "derive"),
    "load_layout_text": (_LCK, "load_text"),
    "locks_of": (_LCK, "locks_of"),
    "render_locks": (_LCK, "render"),
    **{
        name: (_PRF, name)
        for name in (
            "DEFAULT_IDENTITY",
            "DEFAULT_SCHEMA",
            "DEFAULT_SOURCE",
            "DEFAULT_SPECIFICATION",
            "DEFAULT_TABLES",
            "DEFAULT_WATCH_CATALOG",
            "Field",
            "FrameSpec",
            "Manifest",
            "load_manifest",
        )
    },
    "PatchResult": (_STG, "PatchResult"),
    "patch_image": (_STG, "patch_image"),
}

__all__ = [
    "CONFIG_INTEGRITY",
    "CONFIG_MAGIC",
    "CONFIG_SIZE",
    "CONFIG_VERSION",
    "CONTROL_CAN_ID_OFFSET",
    "DEFAULT_IDENTITY",
    "DEFAULT_MANIFEST",
    "DEFAULT_PAYLOADS",
    "DEFAULT_SCHEMA",
    "DEFAULT_SOURCE",
    "DEFAULT_SPECIFICATION",
    "DEFAULT_TABLES",
    "DEFAULT_WATCH_CATALOG",
    "MAX_BASE_CAN_ID",
    "SOURCE_LABELS",
    "STOCK_MAILBOX_RECORD",
    "ZERO_SHA256",
    "Composition",
    "Configuration",
    "ExpectedComposition",
    "Field",
    "FrameSpec",
    "Layout",
    "LockError",
    "Locks",
    "Manifest",
    "PatchError",
    "PatchResult",
    "RamLayout",
    "UnitLock",
    "apply_locks",
    "build_base_composition",
    "build_expected",
    "compose",
    "composition_write_ranges",
    "counted_locks",
    "default_configuration",
    "derive_locks",
    "export_romviz",
    "load_layout",
    "load_layout_text",
    "load_manifest",
    "load_payloads",
    "lock_changes",
    "locks_of",
    "patch_image",
    "render_locks",
    "render_payloads",
    "validate_assembled_blob",
    "validate_assembly_sources",
    "validate_base_composition",
    "validate_composed",
    "validate_instruction_semantics",
    "validate_structure",
    "validated_blobs",
    "validated_configuration",
]


def __getattr__(name: str) -> object:
    return resolve_facade(__name__, name, _EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
