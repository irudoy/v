// Shared SH-2E CAN 0x551 feedback wrapper template (canonical 7MFK/JK08A
// coordinates; target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// Runs the stock serializer first, then calls the separate fail-closed pulse
// engine. Preserves the dispatcher's PR and stack layout.

.org MS_FEEDBACK_WRAPPER_ORG
cruise_feedback_wrapper:
sts.l pr,@-r15
mov.l @(feedback_stock_serializer,pc),r0
jsr @r0
nop
mov.l @(feedback_engine_entry,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.org MS_FEEDBACK_WRAPPER_POOL_ORG
feedback_stock_serializer:
.long MS_FEEDBACK_STOCK_SERIALIZER
feedback_engine_entry:
.long MS_FEEDBACK_ENGINE_ORG
