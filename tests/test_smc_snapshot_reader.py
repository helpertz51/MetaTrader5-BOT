import json
import tempfile
import unittest
from pathlib import Path

from mt5bot.smc.snapshot import SnapshotError, load_snapshot, validate_snapshot


def sample(status="READY"):
    return {
        "schema_version": "1.0",
        "library_version": "test",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "time_basis": "broker",
        "as_of": "2026-01-01T10:00:00",
        "status": status,
        "config": {},
        "modules": [
            {
                "concept": "ORDER_BLOCK",
                "status": "READY",
                "as_of": "2026-01-01T10:00:00",
                "truncated": False,
                "message": "",
            }
        ],
        "records": [
            {
                "id": "ob-1",
                "concept": "ORDER_BLOCK",
                "source_time": "2026-01-01T09:00:00",
                "confirmed_at": "2026-01-01T09:15:00",
                "updated_at": "2026-01-01T09:15:00",
                "direction": "bullish",
                "lower": 1.1,
                "upper": 1.101,
                "state": "ACTIVE",
                "active": True,
                "related_ids": [],
                "period_start": None,
                "period_end": None,
                "reference_price": 1.1,
                "comparison_price": 1.101,
                "strength": 1.0,
                "reason": "test record",
            }
        ],
    }


class SnapshotReaderTests(unittest.TestCase):
    def test_accepts_complete_ready_snapshot(self):
        result = validate_snapshot(sample())
        self.assertEqual(result.symbol, "EURUSD")
        self.assertTrue(result.is_tradeable)
        self.assertEqual(len(result.records), 1)

    def test_non_ready_snapshot_is_valid_but_not_tradeable(self):
        result = validate_snapshot(sample(status="PARTIAL"))
        self.assertEqual(result.status, "PARTIAL")
        self.assertFalse(result.is_tradeable)

    def test_rejects_duplicate_ids(self):
        data = sample()
        data["records"].append(dict(data["records"][0]))
        with self.assertRaises(SnapshotError):
            validate_snapshot(data)

    def test_rejects_inverted_zone(self):
        data = sample()
        data["records"][0]["lower"] = 2
        data["records"][0]["upper"] = 1
        with self.assertRaises(SnapshotError):
            validate_snapshot(data)

    def test_rejects_bad_timestamp_format(self):
        data = sample()
        data["as_of"] = "2026-01-01 10:00:00"
        with self.assertRaises(SnapshotError):
            validate_snapshot(data)

    def test_rejects_unsupported_direction(self):
        data = sample()
        data["records"][0]["direction"] = "BULLISH"
        with self.assertRaises(SnapshotError):
            validate_snapshot(data)

    def test_load_snapshot_reads_json_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(sample()), encoding="utf-8")
            result = load_snapshot(path)
        self.assertTrue(result.is_tradeable)
        self.assertEqual(result.records[0].concept, "ORDER_BLOCK")


if __name__ == "__main__":
    unittest.main()
