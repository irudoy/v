"""Public facade for the Map Switching (`MSCF` v2) firmware feature."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches.core.facade import resolve_facade

if TYPE_CHECKING:
    from patches.core.assembly import (
        SH7058S_SH2E_MNEMONICS,
        InstructionAudit,
        ParsedSource,
        SourceStatement,
        expand_c_includes,
        expand_includes,
        header_symbols,
        long_literals,
        parse_source,
        parse_source_text,
        strip_comment,
        validate_delay_slots,
        validate_instruction_semantics,
        validate_source_blob,
        word_literals,
    )
    from patches.core.layout import AddressRange, Anchor, AssemblyUnit, CodeRegion, Hook
    from patches.core.publish import PatchError
    from patches.map_switching.map_switching_assembly import (
        DEFAULT_PAYLOADS,
        load_blob_overrides,
        load_payloads,
        validate_assembly_sources,
    )
    from patches.map_switching.map_switching_compose import (
        Composition,
        compose,
        composition_write_ranges,
        endpoint_unit_bytes,
    )
    from patches.map_switching.map_switching_cruise_free import CruiseFreeConfig
    from patches.map_switching.map_switching_eeprom import EepromPersistenceConfig
    from patches.map_switching.map_switching_layout import (
        COMPATIBLE_CALIBRATION_END,
        COMPATIBLE_CALIBRATION_START,
        COMPATIBLE_IDENTITY_END,
        COMPATIBLE_IDENTITY_START,
        COMPATIBLE_PROTECTED_RANGES,
        DEFAULT_MANIFEST,
        FUSED_IGNITION_VARIANTS,
        IGNITION_STATE_FAMILY_KEYS,
        IGNITION_STATE_VARIANTS,
        STORAGE_BYTES,
        VQ37_VARIANTS,
        CruiseFreeLayout,
        EepromPersistenceLayout,
        Family,
        FeedbackLayout,
        Layout,
        RamLayout,
        compatible_protected_ranges,
        erased_rom,
        export_romviz,
        load_layout,
        materialize_calibration_copies,
        validate_assembled_blob,
        validate_compatible_image,
        validate_image,
        validate_structure,
    )
    from patches.map_switching.map_switching_stage import PatchResult, patch_image

_CORE_ASM = "patches.core.assembly"
_CORE_LAY = "patches.core.layout"
_CORE_PUB = "patches.core.publish"
_ASM = "patches.map_switching.map_switching_assembly"
_CMP = "patches.map_switching.map_switching_compose"
_CF = "patches.map_switching.map_switching_cruise_free"
_EE = "patches.map_switching.map_switching_eeprom"
_LAY = "patches.map_switching.map_switching_layout"
_STG = "patches.map_switching.map_switching_stage"

_EXPORTS: dict[str, tuple[str, str]] = {
    **{
        name: (_CORE_ASM, name)
        for name in (
            "SH7058S_SH2E_MNEMONICS",
            "InstructionAudit",
            "ParsedSource",
            "SourceStatement",
            "expand_c_includes",
            "expand_includes",
            "header_symbols",
            "long_literals",
            "parse_source",
            "parse_source_text",
            "strip_comment",
            "validate_delay_slots",
            "validate_instruction_semantics",
            "validate_source_blob",
            "word_literals",
        )
    },
    **{
        name: (_CORE_LAY, name)
        for name in ("AddressRange", "Anchor", "AssemblyUnit", "CodeRegion", "Hook")
    },
    "PatchError": (_CORE_PUB, "PatchError"),
    **{
        name: (_ASM, name)
        for name in (
            "DEFAULT_PAYLOADS",
            "load_blob_overrides",
            "load_payloads",
            "validate_assembly_sources",
        )
    },
    **{
        name: (_CMP, name)
        for name in ("Composition", "compose", "composition_write_ranges", "endpoint_unit_bytes")
    },
    "CruiseFreeConfig": (_CF, "CruiseFreeConfig"),
    "EepromPersistenceConfig": (_EE, "EepromPersistenceConfig"),
    **{
        name: (_LAY, name)
        for name in (
            "COMPATIBLE_CALIBRATION_END",
            "COMPATIBLE_CALIBRATION_START",
            "COMPATIBLE_IDENTITY_END",
            "COMPATIBLE_IDENTITY_START",
            "COMPATIBLE_PROTECTED_RANGES",
            "DEFAULT_MANIFEST",
            "FUSED_IGNITION_VARIANTS",
            "IGNITION_STATE_FAMILY_KEYS",
            "IGNITION_STATE_VARIANTS",
            "STORAGE_BYTES",
            "VQ37_VARIANTS",
            "CruiseFreeLayout",
            "EepromPersistenceLayout",
            "Family",
            "FeedbackLayout",
            "Layout",
            "RamLayout",
            "compatible_protected_ranges",
            "erased_rom",
            "export_romviz",
            "load_layout",
            "materialize_calibration_copies",
            "validate_assembled_blob",
            "validate_compatible_image",
            "validate_image",
            "validate_structure",
        )
    },
    "PatchResult": (_STG, "PatchResult"),
    "patch_image": (_STG, "patch_image"),
}

__all__ = [
    "COMPATIBLE_CALIBRATION_END",
    "COMPATIBLE_CALIBRATION_START",
    "COMPATIBLE_IDENTITY_END",
    "COMPATIBLE_IDENTITY_START",
    "COMPATIBLE_PROTECTED_RANGES",
    "DEFAULT_MANIFEST",
    "DEFAULT_PAYLOADS",
    "FUSED_IGNITION_VARIANTS",
    "IGNITION_STATE_FAMILY_KEYS",
    "IGNITION_STATE_VARIANTS",
    "SH7058S_SH2E_MNEMONICS",
    "STORAGE_BYTES",
    "VQ37_VARIANTS",
    "AddressRange",
    "Anchor",
    "AssemblyUnit",
    "CodeRegion",
    "Composition",
    "CruiseFreeConfig",
    "CruiseFreeLayout",
    "EepromPersistenceConfig",
    "EepromPersistenceLayout",
    "Family",
    "FeedbackLayout",
    "Hook",
    "InstructionAudit",
    "Layout",
    "ParsedSource",
    "PatchError",
    "PatchResult",
    "RamLayout",
    "SourceStatement",
    "compatible_protected_ranges",
    "compose",
    "composition_write_ranges",
    "endpoint_unit_bytes",
    "erased_rom",
    "expand_c_includes",
    "expand_includes",
    "export_romviz",
    "header_symbols",
    "load_blob_overrides",
    "load_layout",
    "load_payloads",
    "long_literals",
    "materialize_calibration_copies",
    "parse_source",
    "parse_source_text",
    "patch_image",
    "strip_comment",
    "validate_assembled_blob",
    "validate_assembly_sources",
    "validate_compatible_image",
    "validate_delay_slots",
    "validate_image",
    "validate_instruction_semantics",
    "validate_source_blob",
    "validate_structure",
    "word_literals",
]


def __getattr__(name: str) -> object:
    return resolve_facade(__name__, name, _EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
