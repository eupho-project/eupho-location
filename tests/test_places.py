"""地名查询的离线测试。应答都是合成的，不联网。"""

import importlib.util
import json
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("points_places", ROOT / "modules/points/places.py")
impl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impl)
KEY = "k" * 32


def reply(aois=(), hood=None, township="合成街道", district="合成区", status="1"):
    return {
        "status": status,
        "regeocode": {
            "formatted_address": "合成地址",
            "addressComponent": {
                "township": township if township else [],
                "district": district if district else [],
                "neighborhood": {"name": hood if hood else [], "type": []},
                "building": {"name": [], "type": []},
            },
            "aois": [
                {"name": a[0], "distance": a[1], "area": a[2] if len(a) > 2 else [], "type": a[3] if len(a) > 3 else []}
                for a in aois
            ],
            "pois": [{"name": "别的楼号", "distance": "3"}, {"name": "一家店铺", "distance": "5"}],
        },
    }


NESTED = reply(
    aois=[("合成教学楼", "0", "2057.6", "141201"), ("合成学院", "0", "4322.4", "141201"), ("合成大学", "0", "2676326.3", "141201")],
    hood="合成大学",
)


class ChooseTest(unittest.TestCase):
    def pick(self, body, accuracy):
        return impl.choose(body["regeocode"], accuracy)

    def test_small_error_takes_the_innermost_containing_area(self):
        self.assertEqual(
            self.pick(NESTED, 8),
            {"place_name": "合成教学楼", "place_level": "precise", "place_area": "合成大学", "place_source": "amap"},
        )
        self.assertEqual(self.pick(NESTED, impl.PRECISE_M)["place_level"], "precise")

    def test_larger_or_unknown_error_falls_back_to_the_outermost_area(self):
        for accuracy in (impl.PRECISE_M + 0.1, 150, impl.COARSE_M, None):
            with self.subTest(accuracy=accuracy):
                self.assertEqual(
                    self.pick(NESTED, accuracy),
                    {"place_name": "合成大学", "place_level": "area", "place_source": "amap"},
                )

    def test_very_large_error_keeps_only_the_street(self):
        self.assertEqual(
            self.pick(NESTED, impl.COARSE_M + 1),
            {"place_name": "合成街道", "place_level": "street", "place_source": "amap"},
        )

    def test_single_building_has_no_separate_parent(self):
        self.assertEqual(
            self.pick(reply(aois=[("合成大厦", "0", "5956.1", "120201")]), 5),
            {"place_name": "合成大厦", "place_level": "precise", "place_source": "amap"},
        )

    def test_hotel_or_mall_inside_a_tower_gives_way_to_the_tower(self):
        body = reply(aois=[("合成酒店", "0", "20173.8", "100102|050000"), ("合成商场", "0", "42000.2", "060101"),
                           ("合成金融中心", "0", "43510.0", "120201")])
        self.assertEqual(
            self.pick(body, 5), {"place_name": "合成金融中心", "place_level": "precise", "place_source": "amap"}
        )
        only_hotel = reply(aois=[("合成酒店", "0", "20173.8", "100102")])
        self.assertEqual(self.pick(only_hotel, 5)["place_name"], "合成酒店")

    def test_campus_or_housing_estate_alone_is_an_area_even_with_a_small_error(self):
        campus = reply(aois=[("合成大学", "0", "2676326.3", "141201")])
        self.assertEqual(self.pick(campus, 5), {"place_name": "合成大学", "place_level": "area", "place_source": "amap"})
        estate = reply(aois=[("合成苑四区", "0", "30692.6", "120302"), ("合成苑", "0", "139359.1", "120302")])
        self.assertEqual(
            self.pick(estate, 5),
            {"place_name": "合成苑四区", "place_level": "area", "place_area": "合成苑", "place_source": "amap"},
        )

    def test_areas_are_ordered_by_size_whatever_order_the_service_gives(self):
        body = reply(aois=[("合成园区", "0", "81440.4", "120201"), ("合成T3", "0", "4807.3", "120201")])
        self.assertEqual(
            self.pick(body, 5),
            {"place_name": "合成T3", "place_level": "precise", "place_area": "合成园区", "place_source": "amap"},
        )
        self.assertEqual(self.pick(body, 100)["place_name"], "合成园区")

    def test_missing_size_or_type_still_gives_a_name(self):
        self.assertEqual(
            self.pick(reply(aois=[("合成某处", "0")]), 5),
            {"place_name": "合成某处", "place_level": "area", "place_source": "amap"},
        )

    def test_nearby_but_not_containing_areas_and_nearest_pois_are_never_used(self):
        body = reply(aois=[("隔壁小区", "12.5")], hood="合成小区")
        self.assertEqual(self.pick(body, 5), {"place_name": "合成小区", "place_level": "area", "place_source": "amap"})
        self.assertEqual(self.pick(reply(), 5), {"place_name": "合成街道", "place_level": "street", "place_source": "amap"})
        self.assertNotIn("别的楼号", json.dumps(self.pick(reply(), 5), ensure_ascii=False))

    def test_district_is_used_when_there_is_no_township_and_nothing_at_all_gives_none(self):
        self.assertEqual(self.pick(reply(township=None), 500)["place_name"], "合成区")
        self.assertIsNone(self.pick(reply(township=None, district=None), 5))

    def test_malformed_replies_give_none_instead_of_raising(self):
        for body in (None, [], "x", {}, {"aois": "x"}, {"aois": [None, {"name": 5, "distance": "0"}]},
                     {"aois": [{"name": "甲", "distance": "abc"}], "addressComponent": []}):
            with self.subTest(body=body):
                self.assertIsNone(impl.choose(body, 5))

    def test_names_are_trimmed_and_bounded(self):
        long = reply(aois=[("  长" * 200, "0")])
        name = self.pick(long, 5)["place_name"]
        self.assertLessEqual(len(name), impl.NAME_LIMIT)
        self.assertFalse(name.startswith(" "))


class AmapTest(unittest.TestCase):
    def client(self, bodies, clock=None):
        self.urls = []
        bodies = iter(bodies)

        def fetch(url, timeout):
            self.urls.append(url)
            body = next(bodies)
            if isinstance(body, Exception):
                raise body
            return json.dumps(body).encode()

        return impl.Amap(KEY, fetch=fetch, clock=clock or (lambda: 0.0))

    def test_request_uses_gcj02_and_the_key_and_asks_for_areas(self):
        amap = self.client([NESTED])
        self.assertEqual(amap.lookup(39.9042, 116.4074, 8)["place_name"], "合成教学楼")
        (url,) = self.urls
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertTrue(url.startswith("https://restapi.amap.com/v3/geocode/regeo?"))
        self.assertEqual(query["key"], [KEY])
        self.assertEqual(query["extensions"], ["all"])
        lon, lat = map(float, query["location"][0].split(","))
        # 北京的偏移是几百米：不等于原坐标，也不会差太多。
        self.assertNotAlmostEqual(lat, 39.9042, places=4)
        self.assertAlmostEqual(lat, 39.9042, delta=0.01)
        self.assertAlmostEqual(lon, 116.4074, delta=0.01)

    def test_gcj02_matches_a_published_reference_point(self):
        lat, lon = impl.gcj02(39.908722, 116.397499)
        self.assertAlmostEqual(lat, 39.910126, places=4)
        self.assertAlmostEqual(lon, 116.403741, places=4)

    def test_repeated_points_in_the_same_cell_and_error_band_ask_once(self):
        amap = self.client([NESTED, NESTED])
        first = amap.lookup(39.9042, 116.4074, 8)
        self.assertEqual(amap.lookup(39.9042, 116.4074, 12), first)
        self.assertEqual(len(self.urls), 1)
        self.assertEqual(amap.lookup(39.9042, 116.4074, 80)["place_level"], "area")
        self.assertEqual(len(self.urls), 2)

    def test_points_outside_china_are_not_sent(self):
        amap = self.client([])
        self.assertIsNone(amap.lookup(-33.8568, 151.2153, 5))
        self.assertIsNone(amap.lookup(35.71, 139.76, 5))
        self.assertEqual(self.urls, [])

    def test_failures_give_none_are_counted_and_do_not_leak_the_key(self):
        amap = self.client([OSError(f"https://x/?key={KEY}"), reply(status="0"), ValueError(), NESTED])
        for _ in range(3):
            self.assertIsNone(amap.lookup(39.9042, 116.4074, 8))
        self.assertEqual(amap.failed, 3)
        self.assertEqual(amap.lookup(39.9042, 116.4074, 8)["place_name"], "合成教学楼")

    def test_lookups_stop_at_the_per_file_limit(self):
        amap = self.client([NESTED] * (impl.MAX_LOOKUPS + 5))
        results = [amap.lookup(30 + i * 0.01, 110.0, 8) for i in range(impl.MAX_LOOKUPS + 5)]
        self.assertEqual(len(self.urls), impl.MAX_LOOKUPS)
        self.assertEqual(sum(r is not None for r in results), impl.MAX_LOOKUPS)

    def test_lookups_stop_when_the_time_budget_is_spent(self):
        now = [0.0]
        amap = self.client([NESTED, NESTED], clock=lambda: now[0])
        self.assertIsNotNone(amap.lookup(30.0, 110.0, 8))
        now[0] = impl.BUDGET_S + 1
        self.assertIsNone(amap.lookup(31.0, 110.0, 8))
        self.assertEqual(len(self.urls), 1)


class ConfigTest(unittest.TestCase):
    def test_empty_config_disables_lookup_and_a_key_enables_it(self):
        self.assertIsNone(impl.from_config({}))
        make = impl.from_config({"amap": {"key": KEY}})
        self.assertIsInstance(make(), impl.Amap)
        self.assertIsNot(make(), make())

    def test_direct_fetch_ignores_proxy_settings(self):
        import os
        import urllib.request
        from unittest.mock import patch

        seen = []

        class Opener:
            def open(self, url, timeout):
                raise OSError("stop")

        def build(*handlers):
            seen.extend(handlers)
            return Opener()

        with patch.dict(os.environ, {"https_proxy": "http://proxy.invalid:1"}), patch.object(
            urllib.request, "build_opener", build
        ):
            with self.assertRaises(OSError):
                impl._direct("https://restapi.amap.com/x", 1)
        (handler,) = seen
        self.assertIsInstance(handler, urllib.request.ProxyHandler)
        self.assertEqual(handler.proxies, {})


if __name__ == "__main__":
    unittest.main()
