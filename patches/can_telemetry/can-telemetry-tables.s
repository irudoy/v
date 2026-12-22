// Generated from can-telemetry-profile.toml. Do not edit.
// 9 core Multi-ID frames x 8 byte-source pointers = 72 pointers (288 bytes).
// Frame f starts at telemetry_frame_source_table + (f << 5).

.org 0x000D4C00
telemetry_frame_source_table:
// Frame 0 (base+0x0, fast_engine_timing, div=1, phase=0)
.long 0xFFFF5E09, 0xFFFF1026, 0xFFFF1027, 0xFFFF102C, 0xFFFF2022, 0xFFFF11D4, 0xFFFF121A, 0xFFFF121B
// Frame 1 (base+0x1, fast_air_throttle_knock, div=1, phase=0)
.long 0xFFFF3852, 0xFFFF3853, 0xFFFF28BC, 0xFFFF28BD, 0xFFFF1075, 0xFFFF22E0, 0xFFFF5E0C, 0xFFFF5E0D
// Frame 2 (base+0x2, fast_injection_flow_launch, div=1, phase=0)
.long 0xFFFF23C8, 0xFFFF23C9, 0xFFFF23CA, 0xFFFF23CB, 0xFFFF1980, 0xFFFF1981, 0xFFFF2466, 0xFFFF5D40
// Frame 3 (base+0x3, medium_afr_map, div=2, phase=0)
.long 0xFFFF29E2, 0xFFFF29E3, 0xFFFF29E4, 0xFFFF29E5, 0xFFFF22E8, 0xFFFF22E9, 0xFFFF1170, 0xFFFF5D00
// Frame 4 (base+0x4, medium_knock_margins, div=2, phase=1)
.long 0xFFFF5E10, 0xFFFF5E11, 0xFFFF5E12, 0xFFFF5E13, 0xFFFF5E16, 0xFFFF5E17, 0xFFFF5E1A, 0xFFFF5E1B
// Frame 5 (base+0x5, medium_cvtc, div=2, phase=0)
.long 0xFFFF2326, 0xFFFF2442, 0xFFFF2443, 0xFFFF2440, 0xFFFF2441, 0xFFFF2327, 0xFFFF2324, 0xFFFF2325
// Frame 6 (base+0x6, medium_maf_stft, div=2, phase=1)
.long 0xFFFF101C, 0xFFFF101D, 0xFFFF101E, 0xFFFF101F, 0xFFFF22DC, 0xFFFF22DD, 0xFFFF22DE, 0xFFFF22DF
// Frame 7 (base+0x7, slow_temp_ltft_launch, div=8, phase=3)
.long 0xFFFF2837, 0xFFFF2876, 0xFFFF1188, 0xFFFF5D41, 0xFFFF2302, 0xFFFF2303, 0xFFFF2304, 0xFFFF2305
// Frame 8 (base+0x8, health, div=8, phase=7)
.long 0x000D4E02, 0x000D4E0A, 0x000D4E0B, 0xFFFF5E07, 0xFFFF5E0E, 0xFFFF5E0F, 0xFFFF5EB0, 0xFFFF5EB1
