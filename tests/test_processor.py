"""定位文件到位置记录的纯逻辑测试。全部是合成坐标。"""

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "points_processor", ROOT / "modules/points/processor.py"
)
impl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impl)


def source(size=0, **changes):
    return {
        "type": "location",
        "format": "earrecorder.location.v1",
        "media_type": "application/json",
        "started_at": "2026-12-20T12:00:00.000000Z",
        "ended_at": "2026-12-20T12:05:00.000000Z",
        "timezone": None,
        "file_size_bytes": size,
    } | changes


def run(rows):
    data = rows if isinstance(rows, bytes) else json.dumps(rows).encode()
    return impl.process(data, source(len(data)))


class ProcessTest(unittest.TestCase):
    def test_each_point_becomes_one_record_sorted_by_fix_time(self):
        records = run(
            [
                {"timestampMs": 1798000002500, "latitude": -33.5, "longitude": 151},
                {
                    "timestampMs": 1798000000000,
                    "latitude": 39.9042,
                    "longitude": 116.4074,
                    "accuracyM": 12.5,
                },
            ]
        )
        self.assertEqual(
            records,
            [
                {
                    "type": "location",
                    "evidence": "observed",
                    "started_at": "2026-12-23T04:26:40.000000Z",
                    "ended_at": None,
                    "format": "eupho_location.point.v1",
                    "data": {
                        "latitude": 39.9042,
                        "longitude": 116.4074,
                        "datum": "WGS84",
                        "accuracy_m": 12.5,
                    },
                },
                {
                    "type": "location",
                    "evidence": "observed",
                    "started_at": "2026-12-23T04:26:42.500000Z",
                    "ended_at": None,
                    "format": "eupho_location.point.v1",
                    "data": {"latitude": -33.5, "longitude": 151, "datum": "WGS84"},
                },
            ],
        )

    def test_fix_keeps_its_own_time_even_outside_the_file_range(self):
        # 手机不动时，文件里的点可能早于这一段录音的开始时间。
        (record,) = run([{"timestampMs": 1000, "latitude": 0, "longitude": 0}])
        self.assertEqual(record["started_at"], "1970-01-01T00:00:01.000000Z")

    def test_empty_list_succeeds_with_no_records(self):
        self.assertEqual(run([]), [])

    def test_identical_duplicates_collapse_and_conflicts_reject(self):
        point = {"timestampMs": 5000, "latitude": 1.5, "longitude": 2.5}
        self.assertEqual(len(run([point, dict(point)])), 1)
        with self.assertRaises(impl.Rejected):
            run([point, point | {"latitude": 1.6}])

    def test_boundaries_are_accepted(self):
        records = run(
            [
                {"timestampMs": 1, "latitude": 90, "longitude": -180, "accuracyM": 0},
                {"timestampMs": 2, "latitude": -90.0, "longitude": 180.0},
            ]
        )
        self.assertEqual(len(records), 2)

    def test_malformed_files_reject_without_echoing_content(self):
        ok = {"timestampMs": 5000, "latitude": 1.5, "longitude": 2.5}
        cases = [
            b"",
            b"\xff",
            b"{",
            b"null",
            b"{}",
            b"[1]",
            b'[{"timestampMs":5000,"latitude":NaN,"longitude":0}]',
            b'[{"timestampMs":5000,"latitude":1e999,"longitude":0}]',
            [ok | {"timestampMs": 0}],
            [ok | {"timestampMs": -5}],
            [ok | {"timestampMs": 5000.0}],
            [ok | {"timestampMs": True}],
            [ok | {"timestampMs": "5000"}],
            [ok | {"timestampMs": 253402300800000}],
            [ok | {"latitude": 90.0001}],
            [ok | {"longitude": -180.5}],
            [ok | {"latitude": "1.5"}],
            [ok | {"latitude": True}],
            [ok | {"latitude": None}],
            [ok | {"accuracyM": -1}],
            [ok | {"accuracyM": None}],
            [ok | {"accuracyM": "3"}],
            [ok | {"altitude": 30}],
            [{"timestampMs": 5000, "latitude": 1.5}],
            b"[" * 100000,
        ]
        for case in cases:
            with self.subTest(case=case if isinstance(case, list) else case[:40]):
                with self.assertRaises(impl.Rejected) as error:
                    run(case)
                reason, message = error.exception.args
                self.assertEqual(reason, "invalid-input")
                self.assertEqual(message, "定位文件内容不符合约定的格式。")

    def test_too_many_points_reject_instead_of_truncating(self):
        rows = [
            {"timestampMs": 1000 + i, "latitude": 0, "longitude": 0}
            for i in range(impl.MAX_POINTS + 1)
        ]
        self.assertEqual(len(run(rows[:-1])), impl.MAX_POINTS)
        with self.assertRaises(impl.Rejected) as error:
            run(rows)
        self.assertEqual(error.exception.args[0], "too-many-points")


class CheckInputTest(unittest.TestCase):
    def test_only_the_phone_location_format_is_accepted(self):
        impl.check_input(source(impl.MAX_INPUT))
        for changes in (
            {"type": "audio"},
            {"format": None},
            {"format": "earrecorder.device_state.v1"},
            {"media_type": "application/x-ndjson"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(impl.Rejected) as error:
                    impl.check_input(source(**changes))
                self.assertEqual(error.exception.args[0], "invalid-input")

    def test_oversized_file_rejects_before_reading(self):
        with self.assertRaises(impl.Rejected) as error:
            impl.check_input(source(impl.MAX_INPUT + 1))
        self.assertEqual(error.exception.args[0], "input-too-large")


class DescriptionTest(unittest.TestCase):
    def test_description_is_json_and_declares_one_output_with_its_format(self):
        description = json.loads(json.dumps(impl.DESCRIPTION))
        self.assertEqual(set(description), {"inputs", "outputs", "formats"})
        (output,) = description["outputs"]
        (fmt,) = description["formats"]
        self.assertEqual(output["format"], fmt["name"])
        self.assertNotIn(output["evidence"], ("base", "user_stated"))

    def test_every_emitted_record_matches_the_declared_format(self):
        (fmt,) = impl.DESCRIPTION["formats"]
        schema = fmt["definition"]
        for record in run(
            [
                {"timestampMs": 1, "latitude": 1, "longitude": 2, "accuracyM": 3},
                {"timestampMs": 2, "latitude": 1.5, "longitude": 2.5},
            ]
        ):
            data = record["data"]
            self.assertLessEqual(set(schema["required"]), set(data))
            self.assertLessEqual(set(data), set(schema["properties"]))
            self.assertIn(data["datum"], schema["properties"]["datum"]["enum"])


if __name__ == "__main__":
    unittest.main()
