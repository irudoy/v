"""Direct unit tests for schema-derived logparam channel bindings."""

from __future__ import annotations

import re
import unittest

from tools.can_dashboard import model
from tools.logs import can_telemetry
from tools.mapkit import logparams

_LOGGER_ID_RE = re.compile(r"^X_[A-Za-z0-9_]+$")


class LogParamsTest(unittest.TestCase):
    def test_default_channels_keep_stock_prefix_and_profile_order(self) -> None:
        channels = logparams.default_logparam_channels()
        stock_len = len(logparams.STOCK_LOGPARAM_CHANNELS)
        self.assertEqual(channels[:stock_len], logparams.STOCK_LOGPARAM_CHANNELS)

        schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
        expected_fields = [
            field["name"]
            for field in can_telemetry.schema_fields(schema)
            if field.get("dashboard", {}).get("feed") is not None
        ]
        actual_fields = [ch.field for ch in channels[stock_len:]]
        self.assertEqual(actual_fields, expected_fields)

    def test_logger_ids_are_unique_well_formed_and_sources_bind_to_model_and_calibrations(self) -> None:
        channels = logparams.default_logparam_channels()
        ids = [ch.logger_id for ch in channels]
        self.assertEqual(len(ids), len(set(ids)))
        for logger_id in ids:
            self.assertRegex(logger_id, _LOGGER_ID_RE)

        schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
        calibrations = can_telemetry.calibrations(schema)
        dashboard_model = model.DashboardModel()
        for ch in channels:
            with self.subTest(logger_id=ch.logger_id):
                if ch.field is None:
                    self.assertTrue(hasattr(dashboard_model, ch.source))
                else:
                    self.assertIn(ch.field, calibrations)
                    self.assertEqual(ch.source, calibrations[ch.field].target)

    def test_custom_schema_skips_fields_without_feed_and_published_fields_excludes_stock(self) -> None:
        synthetic_schema = {
            "fields": [
                {
                    "name": "custom_metric_raw",
                    "dashboard": {"feed": {"name": "VQ Custom Metric"}},
                },
                {
                    "name": "unmapped_raw",
                    "dashboard": {},
                },
            ]
        }
        channels = logparams.logparam_channels(synthetic_schema)
        self.assertEqual(
            channels[-1],
            logparams.LogParamChannel(
                logger_id="X_VQ_Custom_Metric",
                source="custom_metric",
                field="custom_metric_raw",
            ),
        )
        self.assertEqual(len(channels), len(logparams.STOCK_LOGPARAM_CHANNELS) + 1)

        published = logparams.published_fields(channels)
        self.assertEqual(published, {"X_VQ_Custom_Metric": "custom_metric_raw"})
        for stock in logparams.STOCK_LOGPARAM_CHANNELS:
            self.assertNotIn(stock.logger_id, published)


if __name__ == "__main__":
    unittest.main()
