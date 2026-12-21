"""Explicit vulture whitelist for dynamic plugin, CLI, and pytest hook symbols."""

# Re-exported nulz_gsusb constants in tools/hitachi_flasher/candlelight_isotp.py
CAN_EFF_FLAG
CAN_EFF_MASK
CAN_ERR_FLAG
CAN_RTR_FLAG
CAN_SFF_MASK
GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE
GS_CAN_MODE_NORMAL
GS_ISOTP_CFG_EXTENDED_ID
GS_ISOTP_CMD_RECV_ONLY
GS_ISOTP_CMD_SEND_ONLY
GS_ISOTP_ERR_BAD_ARG
GS_ISOTP_ERR_BAD_FRAME
GS_ISOTP_ERR_CAN_TX
GS_ISOTP_ERR_CANCELLED
GS_ISOTP_ERR_N_CR_TIMEOUT
GS_ISOTP_ERR_OVERFLOW
GS_ISOTP_ERR_PENDING_MAX
GS_ISOTP_ERR_WFT
GS_USB_VID_PIDS
USB_REQ_VENDOR_IFACE_IN
USB_REQ_VENDOR_IFACE_OUT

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
reuse_kb_source_parses
source_order
