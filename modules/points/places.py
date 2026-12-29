"""给定位点查地名。目前只接高德逆地理编码，固定直连，不读代理设置。

查询会把坐标发给高德。没有配置密钥时不创建查询器，处理器照常输出坐标。
任何失败都只表示「这个点没有地名」，不影响记录本身。
"""

import json
import math
import time
import urllib.parse
import urllib.request

SOURCE = "amap"
ENDPOINT = "https://restapi.amap.com/v3/geocode/regeo"
PRECISE_M = 30  # 实测误差 20 米内最内层名称稳定，50 米时常变成隔壁楼。
COARSE_M = 200  # 再大就只写街道。
MAX_LOOKUPS = 48  # 每份文件最多查这么多次，其余的点复用附近的结果或不写地名。
BUDGET_S = 60  # 每份文件查地名的总时间上限。
TIMEOUT_S = 5
NAME_LIMIT = 120
_A, _EE = 6378245.0, 0.00669342162296594323


def _dlat(x: float, y: float) -> float:
    r = -100 + 2 * x + 3 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    r += (20 * math.sin(6 * x * math.pi) + 20 * math.sin(2 * x * math.pi)) * 2 / 3
    r += (20 * math.sin(y * math.pi) + 40 * math.sin(y / 3 * math.pi)) * 2 / 3
    return r + (160 * math.sin(y / 12 * math.pi) + 320 * math.sin(y * math.pi / 30)) * 2 / 3


def _dlon(x: float, y: float) -> float:
    r = 300 + x + 2 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    r += (20 * math.sin(6 * x * math.pi) + 20 * math.sin(2 * x * math.pi)) * 2 / 3
    r += (20 * math.sin(x * math.pi) + 40 * math.sin(x / 3 * math.pi)) * 2 / 3
    return r + (150 * math.sin(x / 12 * math.pi) + 300 * math.sin(x / 30 * math.pi)) * 2 / 3


def in_china(lat: float, lon: float) -> bool:
    """高德只覆盖中国；范围外不查，也不做坐标偏移。粗略矩形，足够用来省掉无效请求。"""
    return 0.8293 <= lat <= 55.8271 and 72.004 <= lon <= 137.8347


def gcj02(lat: float, lon: float) -> tuple[float, float]:
    """WGS 84 → GCJ-02（高德使用的坐标系）。"""
    dlat, dlon = _dlat(lon - 105, lat - 35), _dlon(lon - 105, lat - 35)
    rad = math.radians(lat)
    magic = 1 - _EE * math.sin(rad) ** 2
    root = math.sqrt(magic)
    dlat = dlat * 180 / (_A * (1 - _EE) / (magic * root) * math.pi)
    dlon = dlon * 180 / (_A / root * math.cos(rad) * math.pi)
    return lat + dlat, lon + dlon


def _text(value: object) -> str | None:
    # 高德用空数组表示「没有」。
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:NAME_LIMIT] or None


# 高德 AOI 的类型码前缀。只把「楼和成片的地方」当作所在地：
# 12 商务住宅（写字楼、小区）、14 科教文化（学校、教学楼）、19 地名地址（楼宇）。
# 酒店、商场、餐饮常是楼里的一部分，轮廓和整栋楼差不多，优先让位给包含它的楼。
PLACE_TYPES = ("12", "14", "19")
RESIDENTIAL = "1203"  # 住宅区：再小也是一片，不算到楼。
BUILDING_M2 = 60000  # 实测单栋楼含裙房在 2 千到 5 万平方米，园区和校区在 8 万以上。


def _areas(regeocode: dict) -> list[dict]:
    """包含该点的区域，由小到大。"""
    found = []
    for aoi in regeocode.get("aois") or []:
        if not isinstance(aoi, dict):
            continue
        try:
            contains = float(aoi.get("distance")) == 0
        except (TypeError, ValueError):
            contains = False
        name = _text(aoi.get("name"))
        if not contains or not name or any(a["name"] == name for a in found):
            continue
        try:
            size = float(aoi.get("area"))
            size = size if math.isfinite(size) and size > 0 else math.inf
        except (TypeError, ValueError):
            size = math.inf
        kinds = aoi.get("type").split("|") if isinstance(aoi.get("type"), str) else []
        found.append({"name": name, "size": size, "kinds": kinds})
    # 排序是稳定的：面积未知的保持高德给的顺序，排在已知面积之后。
    return sorted(found, key=lambda a: a["size"])


def choose(regeocode: object, accuracy_m: float | None) -> dict | None:
    """从高德的一次应答里选出要写进记录的地名。

    只用「包含该点的区域」（AOI，距离为 0）和行政字段，不用「最近的地点」：
    后者在住宅区常是别的楼号或店铺。误差小写最小的那个楼或小区，误差大或未知退到最外层。
    """
    if not isinstance(regeocode, dict):
        return None
    component = regeocode.get("addressComponent")
    component = component if isinstance(component, dict) else {}
    areas = _areas(regeocode)
    neighborhood = component.get("neighborhood")
    hood = _text(neighborhood.get("name")) if isinstance(neighborhood, dict) else None
    street = _text(component.get("township")) or _text(component.get("district"))
    outer = areas[-1]["name"] if areas else hood
    if accuracy_m is not None and accuracy_m <= PRECISE_M and areas:
        inner = next((a for a in areas if any(k.startswith(PLACE_TYPES) for k in a["kinds"])), areas[0])
        single = inner["size"] <= BUILDING_M2 and not any(k.startswith(RESIDENTIAL) for k in inner["kinds"])
        place = {"place_name": inner["name"], "place_level": "precise" if single else "area"}
        if outer and outer != inner["name"]:
            place["place_area"] = outer
    elif (accuracy_m is None or accuracy_m <= COARSE_M) and outer:
        place = {"place_name": outer, "place_level": "area"}
    elif street:
        place = {"place_name": street, "place_level": "street"}
    else:
        return None
    return place | {"place_source": SOURCE}


def _direct(url: str, timeout: float) -> bytes:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as reply:
        return reply.read(1 << 20)


class Amap:
    """一份文件用一个实例：带网格缓存、次数和时间上限。不抛异常。"""

    def __init__(self, key: str, fetch=_direct, clock=time.monotonic):
        self._key, self._fetch, self._clock = key, fetch, clock
        self._cache: dict[tuple, dict | None] = {}
        self._lookups = 0
        self._deadline: float | None = None
        self.failed = 0

    def lookup(self, lat: float, lon: float, accuracy_m: float | None) -> dict | None:
        if not in_china(lat, lon):
            return None
        # 选名规则只取决于误差落在哪一档；误差未知按中间一档处理。
        tier = 1 if accuracy_m is None else 0 if accuracy_m <= PRECISE_M else 1 if accuracy_m <= COARSE_M else 2
        glat, glon = gcj02(lat, lon)
        # 约 11 米的网格：静止时反复出现的点只查一次。
        cell = (round(glat, 4), round(glon, 4), tier)
        if cell in self._cache:
            return self._cache[cell]
        now = self._clock()
        if self._deadline is None:
            self._deadline = now + BUDGET_S
        if self._lookups >= MAX_LOOKUPS or now >= self._deadline:
            return None
        self._lookups += 1
        query = urllib.parse.urlencode(
            {"key": self._key, "location": f"{glon:.6f},{glat:.6f}", "extensions": "all", "radius": 100}
        )
        try:
            reply = json.loads(self._fetch(f"{ENDPOINT}?{query}", min(TIMEOUT_S, self._deadline - now)))
            ok = isinstance(reply, dict) and reply.get("status") == "1"
            place = choose(reply.get("regeocode"), accuracy_m) if ok else None
        except Exception:  # noqa: BLE001  不带出地址和密钥
            ok, place = False, None
        if not ok:
            self.failed += 1
            return None  # 不缓存失败，同一格下一个点可以再试，仍受次数上限约束。
        self._cache[cell] = place
        return place


def from_config(config: dict):
    """把模块启动配置变成「新建查询器」的函数；没有配置返回 None。格式不对时抛 ValueError。"""
    if not config:
        return None
    if set(config) != {"amap"} or not isinstance(config["amap"], dict) or set(config["amap"]) != {"key"}:
        raise ValueError("unexpected config")
    key = config["amap"]["key"]
    if not isinstance(key, str) or not key.isalnum() or not 16 <= len(key) <= 64:
        raise ValueError("unexpected config")
    return lambda: Amap(key)
