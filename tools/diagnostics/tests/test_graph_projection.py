from __future__ import annotations

import unittest
from unittest.mock import patch

from kb import diagnostics_graph
from tools.memgraph import ingest_diagnostics


class DiagnosticProjectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ingest_diagnostics.load_catalog()
        cls.projection = ingest_diagnostics.collect_projection(cls.catalog)

    def test_dataset_and_projection_counts(self) -> None:
        self.assertEqual(7, len(self.catalog.datasets))
        expected = {
            "SourcePack": 7,
            "SourceDocument": 108,
            "SourceFragment": 16745,
            "DtcDefinition": 2477,
            "RomDtcDescriptor": 11348,
            "DiagnosticParameter": 2560,
            "ParameterDefinition": 4938,
            "DiagnosticRequest": 872,
            "DiagnosticOperation": 680,
            "CanSignalDefinition": 339,
            "CanFrameDefinition": 46,
            "CanSignalBinding": 10,
        }
        counts = ingest_diagnostics.projection_counts(self.projection)
        for label, count in expected.items():
            self.assertEqual(count, counts[label], label)

    def test_every_claim_rests_on_a_source_fragment(self) -> None:
        source_edges = self.projection["claim_source"]
        by_label = {}
        for edge in source_edges:
            by_label.setdefault(edge["label"], set()).add(edge["from"])
        for label in (
            "DtcDefinition",
            "DiagnosticSection",
            "RomDtcDescriptor",
            "ParameterDefinition",
            "DiagnosticRequest",
            "DiagnosticOperation",
            "CanSignalDefinition",
            "CanFrameDefinition",
            "CanSignalBinding",
        ):
            claims = {row["id"] for row in self.projection[label]}
            self.assertEqual(claims, by_label.get(label, set()), label)

    def test_active_operations_are_not_executable(self) -> None:
        operations = self.projection["DiagnosticOperation"]
        self.assertTrue(operations)
        self.assertTrue(all(row["executable"] is False for row in operations))

    def test_request_inputs_are_not_return_values(self) -> None:
        inputs = self.projection["request_input_parameter"]
        outputs = self.projection["request_output_parameter"]
        self.assertEqual(105, len(inputs))
        self.assertEqual(1344, len(outputs))
        self.assertEqual({"send"}, {row["direction"] for row in inputs})
        self.assertNotIn("send", {row.get("direction") for row in outputs})
        self.assertTrue(
            {row["id"] for row in inputs}.isdisjoint(
                {row.get("id") for row in outputs if row.get("id")}
            )
        )

    def test_binding_only_can_signals_exist_in_projection(self) -> None:
        defined = {edge["to"] for edge in self.projection["signal_definition"]}
        bound = {edge["to"] for edge in self.projection["binding_signal"]}
        self.assertTrue(bound - defined)

    def test_replacement_audits_inside_the_transaction(self) -> None:
        calls = []

        class DummyTx:
            @staticmethod
            def run(_query, **_parameters):
                raise AssertionError("unexpected query")

        with (
            patch.object(
                diagnostics_graph,
                "delete_graph_scope_claims",
                side_effect=lambda _tx: calls.append("delete"),
            ),
            patch.object(
                diagnostics_graph,
                "write_projection",
                side_effect=lambda _tx, _projection: calls.append("write"),
            ),
            patch.object(
                diagnostics_graph,
                "cleanup_orphans",
                side_effect=lambda _tx: calls.append("cleanup"),
            ),
            patch.object(
                diagnostics_graph,
                "audit",
                side_effect=lambda _tx, _counts: calls.append("audit"),
            ),
        ):
            ingest_diagnostics.replace_projection(DummyTx(), {}, {})
        self.assertEqual(["delete", "write", "cleanup", "audit"], calls)

    def test_corpus_replacement_invalidates_static_bindings(self) -> None:
        queries = []

        class Result:
            @staticmethod
            def consume():
                return None

        class Transaction:
            @staticmethod
            def run(query, **_parameters):
                queries.append(query)
                return Result()

        ingest_diagnostics.delete_graph_scope_claims(Transaction())
        self.assertIn(
            "MATCH (b:DiagnosticBinding) DETACH DELETE b",
            queries,
        )


if __name__ == "__main__":
    unittest.main()
