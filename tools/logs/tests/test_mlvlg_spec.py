"""Conformance of the MLVLG encoder to the version 2 format specification.

Every expectation here restates "Binary MLG Logging (MLVLG) file format
specification" Rev. 0.94 by Philip Tobin: byte offsets, field widths, the
10 us block timestamp, and the record checksum.
"""

import io
import struct
import tempfile
import unittest
from pathlib import Path

from tools.logs import mlvlg

HEADER_FIELDS = (
    mlvlg.FieldSpec("Date", "s", "Time", mlvlg.MLG_U32, mlvlg.MLG_DATE, 1.0, 0.0, 0),
    mlvlg.FieldSpec("Engine speed", "RPM", "Engine", mlvlg.MLG_U16, digits=0),
    mlvlg.FieldSpec(
        "Coolant",
        "degC",
        "Engine",
        mlvlg.MLG_U08,
        mlvlg.MLG_FLOAT,
        1.0,
        -50.0,
        1,
    ),
)


class RetainedPrefixTest(unittest.TestCase):
    def recording(self):
        stream = io.BytesIO()
        writer = mlvlg.StreamWriter(
            stream, (mlvlg.FieldSpec("Probe", field_type=mlvlg.MLG_U16),), 123
        )
        for index in range(3):
            writer.write((index + 100,), index / 100)
        return stream.getvalue()

    def test_valid_file_has_no_damaged_tail(self):
        data = self.recording()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "retained.tmp"
            source.write_bytes(data)
            prefix = mlvlg.scan_mlg_prefix(source)
            self.assertEqual(prefix.validation, mlvlg.validate_mlg(source))
            self.assertEqual(prefix.valid_bytes, len(data))
            self.assertIsNone(prefix.tail_error)
            self.assertEqual(source.read_bytes(), data)

    def test_damaged_last_block_stops_at_the_previous_valid_record(self):
        data = self.recording()
        last = mlvlg.MLG_HEADER_SIZE + mlvlg.MLG_FIELD_SIZE + 2 * 7
        corrupted = bytearray(data)
        corrupted[-1] ^= 1
        counter = bytearray(data)
        counter[last + 1] = 99
        block_type = bytearray(data)
        block_type[last] = 7
        for raw in (
            data[:-1],
            bytes(corrupted),
            bytes(counter),
            bytes(block_type),
            data[: last + 2],
        ):
            with self.subTest(tail=raw[last:]), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "retained.tmp"
                source.write_bytes(raw)
                with self.assertRaises(mlvlg.MlvlgError):
                    mlvlg.validate_mlg(source)
                prefix = mlvlg.scan_mlg_prefix(source)
                self.assertEqual(prefix.valid_bytes, last)
                self.assertEqual(prefix.validation.data_records, 2)
                self.assertTrue(prefix.tail_error)
                self.assertEqual(source.read_bytes(), raw)

    def test_partial_marker_does_not_extend_the_valid_prefix(self):
        data = self.recording()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "marker.tmp"
            source.write_bytes(data + b"\x01\x03\x00\x00partial")
            prefix = mlvlg.scan_mlg_prefix(source)
            self.assertEqual(prefix.valid_bytes, len(data))
            self.assertEqual(prefix.validation.data_records, 3)
            self.assertEqual(prefix.validation.marker_records, 0)
            assert prefix.tail_error is not None
            self.assertIn("marker", prefix.tail_error)

    def test_recovery_does_not_skip_damage_to_accept_later_records(self):
        raw = bytearray(self.recording())
        first = mlvlg.MLG_HEADER_SIZE + mlvlg.MLG_FIELD_SIZE + 7
        raw[first + 6] ^= 1
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "damaged-middle.tmp"
            source.write_bytes(raw)
            prefix = mlvlg.scan_mlg_prefix(source)
            self.assertEqual(prefix.valid_bytes, first)
            self.assertEqual(prefix.validation.data_records, 1)
            assert prefix.tail_error is not None
            self.assertIn("CRC", prefix.tail_error)

    def test_invalid_header_and_empty_prefix_are_not_recoverable(self):
        data = self.recording()
        for raw in (
            b"invalid",
            b"X" + data[1:],
            data[: mlvlg.MLG_HEADER_SIZE + mlvlg.MLG_FIELD_SIZE],
        ):
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "invalid.tmp"
                source.write_bytes(raw)
                with self.assertRaises(mlvlg.MlvlgError):
                    mlvlg.scan_mlg_prefix(source)


class HeaderLayoutTest(unittest.TestCase):
    def test_header_holds_the_specified_offsets(self):
        header = mlvlg.encode_header(HEADER_FIELDS, 1787740137)

        self.assertEqual(len(header), 24)
        self.assertEqual(header[0:6], b"MLVLG\x00")
        self.assertEqual(struct.unpack(">H", header[6:8])[0], 2)
        self.assertEqual(struct.unpack(">I", header[8:12])[0], 1787740137)
        self.assertEqual(struct.unpack(">I", header[12:16])[0], 0)
        self.assertEqual(
            struct.unpack(">I", header[16:20])[0],
            24 + 89 * len(HEADER_FIELDS),
        )
        self.assertEqual(struct.unpack(">H", header[20:22])[0], 4 + 2 + 1)
        self.assertEqual(struct.unpack(">H", header[22:24])[0], len(HEADER_FIELDS))

    def test_absent_start_time_is_stored_as_zero(self):
        header = mlvlg.encode_header(HEADER_FIELDS, 0)

        self.assertEqual(header[8:12], bytes(4))

    def test_field_data_sizes_follow_the_type_table(self):
        expected = {
            mlvlg.MLG_U08: 1,
            mlvlg.MLG_S08: 1,
            mlvlg.MLG_U16: 2,
            mlvlg.MLG_S16: 2,
            mlvlg.MLG_U32: 4,
            mlvlg.MLG_S32: 4,
            mlvlg.MLG_S64: 8,
            mlvlg.MLG_F32: 4,
        }
        for field_type, size in expected.items():
            with self.subTest(field_type=field_type):
                field = mlvlg.FieldSpec("Probe", field_type=field_type)
                self.assertEqual(field.data_size, size)


class LoggerFieldLayoutTest(unittest.TestCase):
    def test_scalar_descriptor_holds_the_specified_offsets(self):
        field = mlvlg.FieldSpec(
            "Intake CVTC actual B1",
            "degCA*",
            "CVTC",
            mlvlg.MLG_U08,
            mlvlg.MLG_FLOAT,
            0.5,
            -128.0,
            1,
        )

        encoded = mlvlg.encode_field(field)

        self.assertEqual(len(encoded), 89)
        self.assertEqual(encoded[0], mlvlg.MLG_U08)
        self.assertEqual(encoded[1:35].rstrip(b"\x00"), b"Intake CVTC actual B1")
        self.assertEqual(encoded[34], 0)
        self.assertEqual(encoded[35:45].rstrip(b"\x00"), b"degCA*")
        self.assertEqual(encoded[44], 0)
        self.assertEqual(encoded[45], mlvlg.MLG_FLOAT)
        self.assertEqual(struct.unpack(">f", encoded[46:50])[0], 0.5)
        self.assertEqual(struct.unpack(">f", encoded[50:54])[0], -128.0)
        self.assertEqual(struct.unpack(">b", encoded[54:55])[0], 1)
        self.assertEqual(encoded[55:89].rstrip(b"\x00"), b"CVTC")
        self.assertEqual(encoded[88], 0)

    def test_text_stays_ascii_and_null_terminated(self):
        field = mlvlg.FieldSpec("Timing 30°", "℃", "Engine")

        encoded = mlvlg.encode_field(field)

        self.assertEqual(encoded[1:35].rstrip(b"\x00"), b"Timing 30deg")
        self.assertEqual(encoded[35:45].rstrip(b"\x00"), b"degC")
        for start, end in ((1, 35), (35, 45), (55, 89)):
            encoded[start:end].decode("ascii")

    def test_text_that_leaves_no_terminator_is_rejected(self):
        with self.assertRaises(mlvlg.MlvlgError):
            mlvlg.encode_field(mlvlg.FieldSpec("N" * 34))
        with self.assertRaises(mlvlg.MlvlgError):
            mlvlg.encode_field(mlvlg.FieldSpec("Probe", "u" * 10))
        with self.assertRaises(mlvlg.MlvlgError):
            mlvlg.encode_field(mlvlg.FieldSpec("Probe", "u", "c" * 34))

    def test_digits_are_a_signed_byte(self):
        encoded = mlvlg.encode_field(mlvlg.FieldSpec("Probe", digits=-2))

        self.assertEqual(struct.unpack(">b", encoded[54:55])[0], -2)
        with self.assertRaises(mlvlg.MlvlgError):
            mlvlg.encode_field(mlvlg.FieldSpec("Probe", digits=128))


class DataBlockLayoutTest(unittest.TestCase):
    def test_data_block_holds_the_specified_offsets(self):
        payload = bytes((0x12, 0x34, 0xFE))

        block = mlvlg.encode_payload_block(payload, 7, 0.01)

        self.assertEqual(len(block), 4 + len(payload) + 1)
        self.assertEqual(block[0], 0x00)
        self.assertEqual(block[1], 7)
        self.assertEqual(struct.unpack(">H", block[2:4])[0], 1000)
        self.assertEqual(block[4 : 4 + len(payload)], payload)
        self.assertEqual(block[-1], (0x12 + 0x34 + 0xFE) & 0xFF)

    def test_checksum_covers_the_record_only(self):
        payload = bytes((0xFF, 0x02))

        block = mlvlg.encode_payload_block(payload, 200, 0.5)

        self.assertEqual(block[-1], 0x01)

    def test_timestamp_resolves_ten_microseconds(self):
        cases = {
            0.0: 0,
            0.00001: 1,
            0.000216: 22,
            0.015: 1500,
            0.65535: 65535,
            0.65536: 0,
            1.0: 34464,
        }
        for elapsed, ticks in cases.items():
            with self.subTest(elapsed=elapsed):
                block = mlvlg.encode_payload_block(b"\x00", 0, elapsed)
                self.assertEqual(struct.unpack(">H", block[2:4])[0], ticks)

    def test_counter_rolls_over_one_byte(self):
        """The type-0 table writes ``Counter % 255``.

        A rolling one-byte counter carries the record number modulo 256, which
        is what the rusEFI reference writer stores and MegaLogViewer reads.
        """

        for counter, stored in ((0, 0), (255, 255), (256, 0), (257, 1)):
            with self.subTest(counter=counter):
                block = mlvlg.encode_payload_block(b"\x00", counter, 0.0)
                self.assertEqual(block[1], stored)

    def test_record_values_are_big_endian(self):
        fields = (
            mlvlg.FieldSpec("Speed", field_type=mlvlg.MLG_U16),
            mlvlg.FieldSpec("Value", field_type=mlvlg.MLG_F32),
        )

        data = mlvlg.encode_record_data(fields, (0x1234, 1.0))

        self.assertEqual(data, b"\x12\x34" + struct.pack(">f", 1.0))


class MarkerBlockLayoutTest(unittest.TestCase):
    def test_marker_block_encodes_and_decodes_cleanly(self):
        block = mlvlg.encode_marker_block("WOT pull 30° -> redline\n", 17, 0.25)
        self.assertEqual(len(block), 54)
        self.assertEqual(block[0], 0x01)
        self.assertEqual(block[1], 17)
        self.assertEqual(struct.unpack(">H", block[2:4])[0], 25_000)
        self.assertEqual(block[-1], 0)
        counter, ticks, message = mlvlg.decode_marker_block(block)
        self.assertEqual(counter, 17)
        self.assertEqual(ticks, 25_000)
        self.assertEqual(message, "WOT pull 30deg -> redline ")

    def test_long_marker_message_truncates_with_nul_terminator(self):
        block = mlvlg.encode_marker_block("X" * 80, 0, 0.0)
        self.assertEqual(len(block), 54)
        self.assertEqual(block[-1], 0)
        _, _, message = mlvlg.decode_marker_block(block)
        self.assertEqual(len(message), 49)

    def test_stream_writer_interleaves_markers_and_preserves_counter(self):
        stream = io.BytesIO()
        writer = mlvlg.StreamWriter(
            stream,
            (mlvlg.FieldSpec("Probe", field_type=mlvlg.MLG_U16),),
            123,
        )
        writer.write((10,), 0.0)
        writer.write_marker("Marker 1", 0.05)
        writer.write((20,), 0.10)
        writer.write_marker("Marker 2", 0.15)
        self.assertEqual(writer.data_records, 2)
        self.assertEqual(writer.marker_records, 2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "markers.mlg"
            path.write_bytes(stream.getvalue())
            summary = mlvlg.validate_mlg(path)
            self.assertEqual(summary.data_records, 2)
            self.assertEqual(summary.marker_records, 2)
            prefix = mlvlg.scan_mlg_prefix(path)
            self.assertIsNone(prefix.tail_error)
            self.assertEqual(prefix.validation, summary)


if __name__ == "__main__":
    unittest.main()
