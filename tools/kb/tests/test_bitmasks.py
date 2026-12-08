import unittest

import pytest

from kb import bitmasks, l0graph, reader


def _blob(words: list[int], base: int = 0x1000) -> tuple[bytes, list[int]]:
    buf = bytearray(base + len(words) * 2 + 16)
    addrs = []
    for idx, word in enumerate(words):
        pc = base + idx * 2
        buf[pc] = (word >> 8) & 0xFF
        buf[pc + 1] = word & 0xFF
        addrs.append(pc)
    return bytes(buf), addrs


class BitmaskDecodeTest(unittest.TestCase):
    def test_atomic_gbr_bit_operations(self):
        # tst.b #0x04,@(r0,gbr); and.b #0xf7,@(r0,gbr); or.b #0x10,@(r0,gbr); xor.b #0x02,@(r0,gbr)
        data, addrs = _blob([0xCC04, 0xCDf7, 0xCF10, 0xCE02])
        masks = bitmasks.analyze_function_ram_masks(
            addrs,
            data,
            {
                0xFFFF2401: [(addrs[0], "read")],
                0xFFFF2402: [(addrs[1], "update")],
                0xFFFF2403: [(addrs[2], "update")],
                0xFFFF2404: [(addrs[3], "update")],
            },
        )
        self.assertEqual(masks[0xFFFF2401], (0x04, 0x00))
        self.assertEqual(masks[0xFFFF2402], (0x00, 0x08))
        self.assertEqual(masks[0xFFFF2403], (0x00, 0x10))
        self.assertEqual(masks[0xFFFF2404], (0x02, 0x02))

    def test_load_and_tst_immediate_reads_exact_mask(self):
        # mov.b @(0x4, gbr), r0; tst #0x80, r0; bf +0
        data, addrs = _blob([0xC404, 0xC880, 0x8B00])
        masks = bitmasks.analyze_function_ram_masks(
            addrs, data, {0xFFFF4250: [(addrs[0], "read")]},
        )
        self.assertEqual(masks[0xFFFF4250], (0x80, 0x00))

    def test_inline_rmw_clear_and_set(self):
        # mov.b @(0xc, r6), r0; and #0xbf, r0; mov.b r0, @(0xc, r6)
        data, addrs = _blob([0x846C, 0xC9BF, 0x806C])
        masks = bitmasks.analyze_function_ram_masks(
            addrs,
            data,
            {0xFFFF247C: [(addrs[0], "read"), (addrs[2], "write")]},
        )
        self.assertEqual(masks[0xFFFF247C], (0x00, 0x40))

    def test_split_branch_rmw_with_delay_slot_store(self):
        # mov.b @(4, gbr), r0; mov r0, r6; bf else(pc+4+3*2=+10);
        # mov r6, r0; or #0x08, r0; bra done; mov.b r0, @(4, gbr) [delay slot];
        # else: mov r6, r0; and #0xf7, r0; mov.b r0, @(4, gbr); rts; nop
        words = [
            0xC404,  # 0: mov.b @(4, gbr), r0
            0x6603,  # 1: mov r0, r6
            0x8B03,  # 2: bf -> idx 7
            0x6063,  # 3: mov r6, r0
            0xCB08,  # 4: or #0x08, r0
            0xA002,  # 5: bra -> idx 10
            0xC004,  # 6: mov.b r0, @(4, gbr)  [delay slot]
            0x6063,  # 7: mov r6, r0           [else target]
            0xC9F7,  # 8: and #0xf7, r0
            0xC004,  # 9: mov.b r0, @(4, gbr)
            0x000B,  # 10: rts
            0x0009,  # 11: nop
        ]
        data, addrs = _blob(words)
        masks = bitmasks.analyze_function_ram_masks(
            addrs,
            data,
            {0xFFFF4250: [(addrs[0], "read"), (addrs[6], "write"), (addrs[9], "write")]},
        )
        self.assertEqual(masks[0xFFFF4250], (0x00, 0x08))

    def test_full_byte_clear_and_register_escape_stay_conservative(self):
        # mov #0, r0; mov.b r0, @r6  -> write_mask must be 0xFF
        # mov.b @r7, r4; jsr @r8; nop -> read_mask must be 0xFF
        words = [0xE000, 0x2600, 0x6470, 0x480B, 0x0009]
        data, addrs = _blob(words)
        masks = bitmasks.analyze_function_ram_masks(
            addrs,
            data,
            {
                0xFFFF247C: [(addrs[1], "write")],
                0xFFFF2482: [(addrs[2], "read")],
            },
        )
        self.assertEqual(masks[0xFFFF247C], (0x00, 0xFF))
        self.assertEqual(masks[0xFFFF2482], (0xFF, 0x00))


class SharedRamBitmaskTest(unittest.TestCase):
    def test_disjoint_bitmasks_do_not_form_shared_ram_edge(self):
        fns = [{"key": "7mfk:00010000"}, {"key": "7mfk:00010020"}, {"key": "7mfk:00010040"}]
        locs = [{"key": "7mfk:ffff4250", "space": "ram"}]
        accesses = [
            {"from": "7mfk:00010000", "to": "7mfk:ffff4250",
             "props": {"modes": ["write"], "read_mask": 0x00, "write_mask": 0x01}},
            {"from": "7mfk:00010020", "to": "7mfk:ffff4250",
             "props": {"modes": ["read"], "read_mask": 0x80, "write_mask": 0x00}},
            {"from": "7mfk:00010040", "to": "7mfk:ffff4250",
             "props": {"modes": ["read"], "read_mask": 0x01, "write_mask": 0x00}},
        ]
        rows = l0graph.shared_ram(fns, locs, accesses)
        pairs = {(row["from"], row["to"]) for row in rows}
        self.assertEqual(pairs, {("7mfk:00010000", "7mfk:00010040")})

    def test_full_byte_or_missing_mask_preserves_edges(self):
        fns = [{"key": "7mfk:00010000"}, {"key": "7mfk:00010020"}]
        locs = [{"key": "7mfk:ffff4250", "space": "ram"}]
        accesses = [
            {"from": "7mfk:00010000", "to": "7mfk:ffff4250",
             "props": {"modes": ["write"]}},  # no mask -> 0xFF
            {"from": "7mfk:00010020", "to": "7mfk:ffff4250",
             "props": {"modes": ["read"], "read_mask": 0x04, "write_mask": 0x00}},
        ]
        rows = l0graph.shared_ram(fns, locs, accesses)
        self.assertEqual(len(rows), 1)


@pytest.mark.graph
class LiveBitmaskGraphTest(unittest.TestCase):
    def test_known_7mfk_flag_bytes_carry_exact_bitmasks_and_cut_false_edges(self):
        with reader.graph_session() as g:
            rows = g.run("""
                MATCH (f:Kb:Function {layout: '7mfk'})-[a:ACCESS]->(loc:Kb:Location {layout: '7mfk', space: 'ram'})
                WHERE loc.address IN [0xffff4250, 0xffff247c, 0xffff2482, 0xffff2466]
                  AND a.read_mask IS NOT NULL AND a.write_mask IS NOT NULL
                RETURN loc.address AS ram, f.address AS fn,
                       reduce(rm = 0, x IN collect(a.read_mask) | rm + x) AS sum_r,
                       collect(a.read_mask) AS rms, collect(a.write_mask) AS wms
            """)
        by_ram = {}
        for row in rows:
            rm = 0
            for v in row["rms"]:
                rm |= v
            wm = 0
            for v in row["wms"]:
                wm |= v
            by_ram.setdefault(row["ram"], []).append((row["fn"], rm, wm))
        for addr in (0xFFFF4250, 0xFFFF247C, 0xFFFF2482, 0xFFFF2466):
            self.assertIn(addr, by_ram)
            entries = by_ram[addr]
            writers = [(fn, wm) for fn, _, wm in entries if wm]
            readers = [(fn, rm) for fn, rm, _ in entries if rm]
            byte_edges = sum(1 for w, _ in writers for r, _ in readers if w != r)
            bit_edges = sum(1 for w, wm in writers for r, rm in readers if w != r and (wm & rm))
            self.assertLess(bit_edges, byte_edges, f"{addr:08x} should drop disjoint-bit false edges")
