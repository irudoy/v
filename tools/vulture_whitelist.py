"""Explicit vulture whitelist for dynamic plugin, CLI, and pytest hook symbols."""

# Re-exported live_tuning constants in tools/nulz_vq_plugin/live_tuning.py
_DEFAULT_MAX_SLOT_LENGTH
_DEFAULT_MAX_SLOTS
_DEFAULT_STAGING_SIZE

# typing.LiteralString imported under TYPE_CHECKING in tools/kb/src/kb/graph.py & _graph_cypher.py
LiteralString

# Pytest fixture parameters referenced by name in tools/kb/tests/
isolated_compiler_cache
isolated_feature_model
isolated_literal_pair_cache
isolated_match_cache
isolated_plan_model
reuse_kb_source_parses
source_order
