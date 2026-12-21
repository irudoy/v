"""Legacy Map Switching, Rotational Idle, and Live Tuning endpoint fingerprint constants."""

from __future__ import annotations

from patches import runtime_targets

HISTORICAL_FEEDBACK_FRAME_COUNTS = ((10, 10), (15, 15))
# Exact JK08A engine fingerprints that emit ASCD state 6 during the ON phase:
# the partial 0x9F mask and the full 0x8F mask, each with 10/10, 15/15, and
# 30/30 phase counts.
HISTORICAL_FEEDBACK_ENGINE_SHA256 = frozenset(
    {
        "925a7ebc321e965bfed0fdfdc7e06287b6b794b0525226c4bd9a11187bc1f66f",
        "22c9c42f228cd827610a7e5ef848942e219e0461cbd2c9ba362ca8817130435f",
        "22c69075abb5f0c48207eb3c14a8c538f0fc17cf14f79951d55799186fc1a448",
        "0e0501f3d91e18a17c6a9bf7c4ebd187809c094fbf701f9d2864fd4792f9b32e",
        "017a1c01d0f2fba835a93714d1ce9e20a07e5ff709fc41ed997bf92e7124a13a",
        "d64600dd5be497cf49df077956e2ac86159b0366ecc485b33c5633e146b4e66a",
    }
)
# Exact JK08A pre-cruise-free Map Switching unit fingerprints: images built
# before the cruise-free extension keep 0xD6800..0xD6D80 erased and leave the
# three cruise-free hook words at their stock values.
LEGACY_JK08A_MAP_UNITS_SHA256 = {
    "selector_host": frozenset(
        {
            "ebc0fb3e4ccd177e47c4420b90fb49a360e00f3bedceca11b3cdf2a4590e6e4c",
        }
    ),
    "startup_wrapper": frozenset(
        {
            "352db08c013f1f3b91551afea5a12db60cb160698d7239e1e8ac7271054ac4a3",
        }
    ),
    "cruise_feedback_engine": HISTORICAL_FEEDBACK_ENGINE_SHA256
    | frozenset(
        {
            "b09a19482834455913747b2e1c48b8ff92a58e38e7a982e3ef8cb768ab124da2",
            "84dd96b34f3f67e88a396905540410d0031c517289a65be470d8cc7edf8effb9",
            "ba22128505c18a4f6c635f35e20bcdb65b6fae9c6f98f538fda674bcc0ae215a",
        }
    ),
}
CRUISE_FREE_UNIT_KEYS = frozenset(
    {
        "cruise_free_selector",
        "cruise_free_feedback",
        "cruise_free_menu",
    }
)
CRUISE_FREE_HOOK_KEYS = frozenset(
    {
        "stationary_rx_dispatch",
        "tach_180_serializer",
        "tach_1f9_serializer",
    }
)
# Exact JK08A cruise-free-only Map Switching startup wrapper (before EEPROM
# persistence): images built on that generation keep 0xD7200..0xD79A0 erased
# and leave eeprom_periodic_task at its stock vector.
LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256 = (
    "778b3f7442788bd55072e4a2714ebc8adedfe5d50da14e2366f8bbad60e020e3"
)
# Exact pre-hardening cruise-free unit pairs (before shared MSCF+7 validator
# and live tach recheck), keyed per ROM. Both units must match together.
HISTORICAL_JK08A_CRUISE_FREE_PAIRS = frozenset(
    {
        (
            "1db97450d7da261a989717986de00d7b5ecf5ee251050c44d9762a033a6d0bf9",
            "6b0dd72ee0ea3eb3829e43a425b04efe484a0ec32b927be52ef9c43299270753",
        ),
    }
)
HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM = {
    **{rom: HISTORICAL_JK08A_CRUISE_FREE_PAIRS for rom in runtime_targets.EXACT_ROMS},
    "JK00C": frozenset(
        {
            (
                "e92eb5a8ff323401e12021003fcc75d4179ecb7bda54e74ad65e920259f315b9",
                "e278f8e5965045c6a35db09a1d86f7f0a2d7426c64e80682afa614cbf65e141d",
            ),
        }
    ),
    "JK00D": frozenset(
        {
            (
                "24fb2c8fbcbc8a8d72b347b00403c550fa4f89d3500e8f25eb059f18ed717e90",
                "7647d816e3845bb2b0dca4f79f4505761cbac1dfef048cd11be4d0581cc4445b",
            ),
        }
    ),
    "1ND0A": frozenset(
        {
            (
                "2bd9dc61e0767a97d2a5dee21141c521d8aa767f47d244cbc092b0afeda6b91c",
                "6f1279949c94dd93ab48da03d53fe80f03699da2325c691abfcfdf13ea51c22d",
            ),
        }
    ),
    "1ND3B": frozenset(
        {
            (
                "2bd9dc61e0767a97d2a5dee21141c521d8aa767f47d244cbc092b0afeda6b91c",
                "6f1279949c94dd93ab48da03d53fe80f03699da2325c691abfcfdf13ea51c22d",
            ),
        }
    ),
    "JU66B": frozenset(
        {
            (
                "2bd9dc61e0767a97d2a5dee21141c521d8aa767f47d244cbc092b0afeda6b91c",
                "6f1279949c94dd93ab48da03d53fe80f03699da2325c691abfcfdf13ea51c22d",
            ),
        }
    ),
    "1ME3B": frozenset(
        {
            (
                "a2e2edc14b48184522e49709e0065d601b1124d7ac4ce2d1acde31337482ff74",
                "0b300af7d2accbb9918b4f82edb683fb0b8631e0feb03802a3a83832273df155",
            ),
        }
    ),
    "1EK7A": frozenset(
        {
            (
                "bf8798f85666fb57398dcc4d528358d98522fb841cf9ee5af748a7079fcbd78a",
                "ea7b1852a23d59a1136f7ede99b344d2cb7f34872768c79567a9fe5dd7ab9fbd",
            ),
        }
    ),
    "JK78C": frozenset(
        {
            (
                "d64bf6a9ada86eb36a755dccc65b73d0539b3b239a50c9786c4a5f0a180e1db8",
                "2977ce1454e83c5be5b273abd1479249702a2fe47f17976a31bd5b0c63759e2c",
            ),
        }
    ),
}
EEPROM_UNIT_KEYS = frozenset(
    {
        "eeprom_persistence",
    }
)
EEPROM_HOOK_KEYS = frozenset(
    {
        "eeprom_periodic_task",
    }
)

# Exact erased SHA-256 of the 192-byte isc_freeze span (0x000D8040..0x000D8100),
# which remained 0xFF in every RICF v2 generation before ISC freeze.
ERASED_ISC_FREEZE_SHA256 = "8f62c344eff1568474fb693b8c18526629db443b9653a84264189c97693605de"
# Hook keys that remained at their stock words in historical RICF v2 endpoints
# built before the closed-loop and learned ISC freeze hooks were added.
PRE_ISC_FREEZE_STOCK_HOOKS = frozenset({"isc_learning", "isc_feedback"})

# Exact historical RICF v2 Rotational Idle unit digests:
# - ricf-v2-pre-can-pn: 7mfk images built before 4c5ad76c added the CAN 0x174
#   target/current gear P/N nibble gate (and before ISC freeze).
# - ricf-v2-can-pn: 7mfk images built with the CAN 0x174 P/N gate before ISC
#   freeze added the isc_freeze unit and hooks.
HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS = {
    "ricf-v2-pre-can-pn": {
        "isc_freeze": ERASED_ISC_FREEZE_SHA256,
        "wrappers": "0fcc34bca42ed233e4a5cf495d02c01186c21c1c76dfcc095444da211d1737cc",
        "ignition_feedback": "d7e2551fdf3db08e6ea22307dc6abc4a3bfe989f7de4b67efabdb247020c0095",
        "injector_cut": "9db276a89afd8de79ebe7315b61ab87723b8dacd585512ddce0c88a25c3cd0af",
        "engine": "b457d667ef871134d6c3073649ae9a51728c4a9824714b8435da5166d4315254",
    },
    "ricf-v2-can-pn": {
        "isc_freeze": ERASED_ISC_FREEZE_SHA256,
        "wrappers": "0fcc34bca42ed233e4a5cf495d02c01186c21c1c76dfcc095444da211d1737cc",
        "ignition_feedback": "d7e2551fdf3db08e6ea22307dc6abc4a3bfe989f7de4b67efabdb247020c0095",
        "injector_cut": "9db276a89afd8de79ebe7315b61ab87723b8dacd585512ddce0c88a25c3cd0af",
        "engine": "d8aec541d05e5c74acb4c4ebc7bad86f574bf322b462d2b77152360b4d8fdf55",
    },
    "ricf-v2-isc-freeze": {
        "isc_freeze": "92d88e7396f044c09d935d5aef9a0196dcef7ec98271e501a29fc7ffef1b144b",
        "wrappers": "56ca15de22a15575259e0d66a2deacbf2a854db10f755636acd9503270c71970",
        "ignition_feedback": "d7e2551fdf3db08e6ea22307dc6abc4a3bfe989f7de4b67efabdb247020c0095",
        "injector_cut": "9db276a89afd8de79ebe7315b61ab87723b8dacd585512ddce0c88a25c3cd0af",
        "engine": "d8aec541d05e5c74acb4c4ebc7bad86f574bf322b462d2b77152360b4d8fdf55",
    },
}
HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS = {
    "ricf-v2-pre-can-pn": PRE_ISC_FREEZE_STOCK_HOOKS,
    "ricf-v2-can-pn": PRE_ISC_FREEZE_STOCK_HOOKS,
}

# Live Tuning hooks whose addresses are also owned by lower runtime layers
# (Map Switching, Launch Control, CAN Telemetry, or Rotational Idle). When Live
# Tuning is absent these addresses hold the lower layer's value, which the
# lower layer validates directly. On standalone-CAN targets (2-layer MSCF + LTCF
# without CAN Telemetry / Rotational Idle), only startup_chain and the Map
# Switching adapter literals are owned by the lower layer; main_loop_transport
# and hcan1_sle1_vector must retain their stock values when Live Tuning is
# absent.
LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS = frozenset(
    {
        "startup_chain",
        "ms_ignition_adapter_29ba8",
        "ms_fuel_comp_adapter_298b4",
        "ms_idle_ign_pool2_adapter_2a9f4",
        "ms_full_dfco_adapter_2aa48",
        "ms_idle_ign_adapter_2a9f4",
        "ms_ign_state_adapter_293d8",
    }
)
LIVE_TUNING_LOWER_LAYER_HOOK_KEYS = LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS | frozenset(
    {
        "main_loop_transport",
        "hcan1_sle1_vector",
        "r4_26388_d24c8",
        "r4_26370_d402c",
    }
)
