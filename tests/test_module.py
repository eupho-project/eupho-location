"""入口的合成任务测试：接手、读原件、逐条提交和各种收尾。端点交付留给真实宿主。"""

import asyncio
import hashlib
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from tenon_sdk import Pipe, RpcError, ServiceError, Session

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "points_main", ROOT / "modules/points/main.py"
)
impl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impl)
ACK = {"received": True}
AUTH = {"handle": "attempt-1"}
POINTS = [
    {"timestampMs": 1798000001000, "latitude": -33.5, "longitude": 151},
    {
        "timestampMs": 1798000000000,
        "latitude": 39.9042,
        "longitude": 116.4074,
        "accuracyM": 12.5,
    },
]
FILE = json.dumps(POINTS).encode()


def source(size, **changes):
    return {
        "file_size_bytes": size,
        "started_at": "2026-12-23T04:26:00.000000Z",
        "ended_at": "2026-12-23T04:31:00.000000Z",
        "type": "location",
        "format": "earrecorder.location.v1",
        "media_type": "application/json",
        "timezone": None,
    } | changes


def start(size, **changes):
    return {
        "service": "eupho.processor",
        "version": "2.0",
        "method": "start",
        "arguments": AUTH | {"input": source(size, **changes)},
        "caller": {"module": "eupho.core.main", "instance": "core-1"},
        "timeout_ms": 7000,
    }


class ModuleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.peer = Mock(spec=Session)
        self.peer.select.return_value = "b1"
        self.peer.changed = asyncio.Event()
        self.module = impl.Module(self.peer)
        self.addAsyncCleanup(self.module.close)

    async def run_task(self, size, **changes):
        self.assertEqual(
            await self.module.invoke(2, start(size, **changes)), {"accepted": True}
        )
        await asyncio.wait_for(self.module.job, 2)

    def calls(self):
        return [(c.args[1], c.args[2]) for c in self.peer.call.await_args_list]

    def endpoint(self, *blocks):
        pipe = Mock(spec=Pipe, pipe_id="pipe-1")
        pipe.close.return_value = None
        pipe.__enter__ = Mock(return_value=pipe)
        pipe.__exit__ = Mock(side_effect=lambda *_: pipe.close())
        pipe.read.side_effect = blocks
        self.peer.create_pipe.return_value = pipe
        return pipe

    def test_identity_comes_from_the_manifest(self):
        self.assertEqual(impl.ID, "eupho.location.points")
        self.assertEqual(impl.MODULE["provides"], {"eupho.processor": ["2.0"]})
        self.assertTrue(impl.MODULE["pipe"])

    async def test_no_config_means_no_place_lookup_and_bad_config_refuses_to_start(self):
        await self.module.initialize({})
        self.assertIsNone(self.module.places)
        for bad in ({"amap": {}}, {"amap": {"key": ""}}, {"amap": {"key": "short"}}, {"other": 1},
                    {"amap": {"key": "k" * 32, "extra": 1}}, {"amap": {"key": 5}}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as error:
                    await self.module.initialize(bad)
                self.assertNotIn("k" * 32, str(error.exception))
        self.peer.select.return_value = None
        with self.assertRaises(ValueError):
            await self.module.initialize({})

    async def test_configured_lookup_names_points_and_a_fresh_one_is_made_per_file(self):
        made = []

        class Places:
            def __init__(self):
                made.append(self)

            def lookup(self, lat, lon, accuracy_m):
                return {"place_name": "合成大楼", "place_level": "area", "place_source": "amap"}

        self.module.places = Places
        for _ in range(2):
            self.peer.reset_mock()
            self.endpoint(FILE, b"")
            self.peer.call.side_effect = [{"size": len(FILE)}, ACK, ACK, ACK]
            await self.run_task(len(FILE))
            records = [args["record"]["data"] for method, args in self.calls() if method == "emit"]
            self.assertEqual([r["label"] for r in records], ["合成大楼", "合成大楼"])
            self.assertEqual(self.calls()[-1][0], "complete")
        self.assertEqual(len(made), 2)

    async def test_describe_returns_the_declared_description(self):
        request = start(0) | {"method": "describe", "arguments": {}}
        self.assertEqual(await self.module.invoke(1, request), impl.DESCRIPTION)

    async def test_points_are_emitted_in_time_order_then_completed(self):
        pipe = self.endpoint(FILE[:20], FILE[20:], b"")
        self.peer.call.side_effect = [{"size": len(FILE)}, ACK, ACK, ACK]
        await self.run_task(len(FILE))
        self.peer.create_pipe.assert_awaited_once_with("b1", "receive")
        self.peer.cancel_pipe.assert_not_awaited()
        pipe.close.assert_called_once()
        point = {"type": "location", "evidence": "observed", "ended_at": None}
        point |= {"format": "eupho_location.point.v2"}
        self.assertEqual(
            self.calls(),
            [
                ("open", AUTH | {"pipe_id": "pipe-1"}),
                (
                    "emit",
                    AUTH
                    | {
                        "record": point
                        | {
                            "started_at": "2026-12-23T04:26:40.000000Z",
                            "data": {
                                "latitude": 39.9042,
                                "longitude": 116.4074,
                                "datum": "WGS84",
                                "accuracy_m": 12.5,
                                "label": "39.9042, 116.4074",
                            },
                        }
                    },
                ),
                (
                    "emit",
                    AUTH
                    | {
                        "record": point
                        | {
                            "started_at": "2026-12-23T04:26:41.000000Z",
                            "data": {
                                "latitude": -33.5,
                                "longitude": 151,
                                "datum": "WGS84",
                                "label": "-33.5, 151",
                            },
                        }
                    },
                ),
                (
                    "complete",
                    AUTH
                    | {"size": len(FILE), "sha256": hashlib.sha256(FILE).hexdigest()},
                ),
            ],
        )

    async def test_empty_list_completes_with_no_records(self):
        self.endpoint(b"[]", b"")
        self.peer.call.side_effect = [{"size": 2}, ACK]
        await self.run_task(2)
        self.assertEqual(
            self.calls()[1:],
            [("complete", AUTH | {"size": 2, "sha256": hashlib.sha256(b"[]").hexdigest()})],
        )

    async def test_wrong_kind_or_oversized_input_rejects_before_opening(self):
        for changes, reason in (
            ({"type": "audio"}, "invalid-input"),
            ({"format": None}, "invalid-input"),
            ({"file_size_bytes": 2 * 1024 * 1024 + 1}, "input-too-large"),
        ):
            with self.subTest(changes=changes):
                self.peer.reset_mock()
                self.peer.call.side_effect = [ACK]
                await self.run_task(10, **changes)
                self.peer.create_pipe.assert_not_awaited()
                ((method, args),) = self.calls()
                self.assertEqual((method, args["reason"]), ("reject", reason))

    async def test_malformed_file_rejects_with_no_records_and_no_content(self):
        secret = b'[{"timestampMs":1,"latitude":123.456,"longitude":0}]'
        self.endpoint(secret, b"")
        self.peer.call.side_effect = [{"size": len(secret)}, ACK]
        await self.run_task(len(secret))
        (_, (method, args)) = self.calls()
        self.assertEqual(method, "reject")
        self.assertEqual(args["reason"], "invalid-input")
        self.assertNotIn("123.456", json.dumps(args, ensure_ascii=False))

    async def test_truncated_or_overlong_stream_never_publishes(self):
        for blocks in ((b"",), (FILE, b"x"), (FILE + b"x",), (OSError(),)):
            with self.subTest(blocks=blocks):
                self.peer.reset_mock()
                pipe = self.endpoint(*blocks)
                self.peer.call.side_effect = [{"size": len(FILE)}, {}]
                await self.run_task(len(FILE))
                pipe.close.assert_called_once()
                self.assertEqual([m for m, _ in self.calls()], ["open", "fail"])

    async def test_bad_open_receipt_fails_and_withdraws_the_pipe(self):
        for bad in ({}, {"size": len(FILE) + 1}, RpcError(-32004), TimeoutError()):
            with self.subTest(bad=bad):
                self.peer.reset_mock()
                pipe = self.endpoint(FILE, b"")
                self.peer.call.side_effect = [bad, {}]
                await self.run_task(len(FILE))
                pipe.read.assert_not_awaited()
                self.peer.cancel_pipe.assert_awaited_once_with("pipe-1")
                self.assertEqual(
                    self.calls()[1], ("fail", AUTH | {"reason": "interrupted"})
                )

    async def test_unknown_emit_receipt_stops_without_a_terminal_state(self):
        self.endpoint(FILE, b"")
        self.peer.call.side_effect = [{"size": len(FILE)}, ACK, {"received": False}]
        await self.run_task(len(FILE))
        self.assertEqual([m for m, _ in self.calls()], ["open", "emit", "emit"])

    async def test_second_task_is_refused_while_one_is_running(self):
        opened = asyncio.Event()

        async def stall(*args, **kwargs):
            opened.set()
            await asyncio.Event().wait()

        self.endpoint()
        self.peer.call.side_effect = stall
        await self.module.invoke(2, start(len(FILE)))
        await asyncio.wait_for(opened.wait(), 1)
        with self.assertRaises(ServiceError) as error:
            await self.module.invoke(3, start(len(FILE)))
        self.assertEqual(error.exception.kind, "busy")

    async def test_requests_not_from_core_or_with_extra_fields_are_refused(self):
        for request in (
            start(1) | {"caller": {"module": "other.module.x", "instance": "i"}},
            start(1) | {"version": "1.0"},
            start(1) | {"arguments": AUTH | {"input": source(1) | {"path": "/x"}}},
            start(1) | {"arguments": AUTH | {"input": source(1), "extra": "s"}},
        ):
            with self.subTest(request=request):
                with self.assertRaises(ServiceError) as error:
                    await self.module.invoke(2, request)
                self.assertEqual(error.exception.kind, "invalid-request")
        self.peer.call.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
