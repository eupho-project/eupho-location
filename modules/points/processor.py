"""把一份手机定位文件拆成位置记录：每个定位点一条，含时间、坐标、误差半径，配置了地图服务时带地名。"""

import json
import math
from datetime import UTC, datetime, timedelta

INPUT_TYPE = "location"
INPUT_FORMAT = "earrecorder.location.v1"
INPUT_MEDIA = "application/json"
OUTPUT_FORMAT = "eupho_location.point.v2"  # v1 没有 label 和地名字段，已登记的定义不改。
MAX_INPUT = 2 * 1024 * 1024  # 业务限额，非传输层分块大小。
MAX_POINTS = 4096  # Core 每次尝试最多收 4096 条候选；超出时打回，不截断。
FIELDS = {"timestampMs", "latitude", "longitude", "accuracyM"}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_TIMESTAMP_MS = 253402300799999  # 9999-12-31T23:59:59.999Z

DESCRIPTION = {
    "inputs": [
        {
            "type": INPUT_TYPE,
            "formats": [INPUT_FORMAT],
            "media_types": [INPUT_MEDIA],
        }
    ],
    "outputs": [{"type": "location", "format": OUTPUT_FORMAT, "evidence": "observed"}],
    "formats": [
        {
            "name": OUTPUT_FORMAT,
            "template": "{label}",
            "definition": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "latitude", "longitude", "datum"],
                "properties": {
                    "label": {
                        "type": "string",
                        "title": "显示用的一句话",
                        "description": "有地名时是地名，否则是「纬度, 经度」。",
                        "minLength": 1,
                        "maxLength": 160,
                    },
                    "latitude": {
                        "type": "number",
                        "title": "纬度（度，北纬为正）",
                        "minimum": -90,
                        "maximum": 90,
                    },
                    "longitude": {
                        "type": "number",
                        "title": "经度（度，东经为正）",
                        "minimum": -180,
                        "maximum": 180,
                    },
                    "accuracy_m": {
                        "type": "number",
                        "title": "水平误差半径（米）",
                        "description": "设备没有给出误差时省略。",
                        "minimum": 0,
                    },
                    "datum": {
                        "type": "string",
                        "title": "坐标系",
                        "enum": ["WGS84"],
                    },
                    "place_name": {
                        "type": "string",
                        "title": "地名",
                        "description": "查不到或没有配置地图服务时省略。",
                        "minLength": 1,
                        "maxLength": 120,
                    },
                    "place_level": {
                        "type": "string",
                        "title": "地名精确到哪一级",
                        "description": "precise：一栋楼或一个楼群；area：小区、校区或园区；street：街道或区县。",
                        "enum": ["precise", "area", "street"],
                    },
                    "place_area": {
                        "type": "string",
                        "title": "所在的小区、校区或园区",
                        "description": "地名之外还有更大一层名称时出现。",
                        "minLength": 1,
                        "maxLength": 120,
                    },
                    "place_source": {
                        "type": "string",
                        "title": "地名来源",
                        "enum": ["amap"],
                    },
                },
            },
        }
    ],
}


class Rejected(Exception):
    """不适用的输入。只附带可以公开的原因和说明。"""


def check_input(source: dict) -> None:
    if (
        source["type"] != INPUT_TYPE
        or source["format"] != INPUT_FORMAT
        or source["media_type"] != INPUT_MEDIA
    ):
        raise Rejected("invalid-input", "仅支持手机上传的定位文件。")
    if source["file_size_bytes"] > MAX_INPUT:
        raise Rejected("input-too-large", "定位文件超过 2 MiB 上限。")


def _invalid() -> Rejected:
    return Rejected("invalid-input", "定位文件内容不符合约定的格式。")


def _number(value: object, limit: float) -> bool:
    return (
        type(value) in (int, float) and math.isfinite(value) and abs(value) <= limit
    )


def _reject_constant(_: str) -> None:
    raise ValueError  # NaN 和 Infinity 不是合法 JSON。


def process(data: bytes, source: dict, places=None) -> list[dict]:
    """返回按定位时间排序的候选记录。整份文件有一处不合法就整份打回。

    `places` 是可选的地名查询器（见 places.py），查不到只是不写地名。它会联网，
    所以整份文件校验通过之后才开始查。
    """
    try:
        rows = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid() from None
    if type(rows) is not list:
        raise _invalid()
    points: dict[int, dict] = {}
    for row in rows:
        if type(row) is not dict or not {"timestampMs", "latitude", "longitude"} <= set(
            row
        ) or not set(row) <= FIELDS:
            raise _invalid()
        stamp, accuracy = row["timestampMs"], row.get("accuracyM")
        if (
            type(stamp) is not int
            or not 0 < stamp <= MAX_TIMESTAMP_MS
            or not _number(row["latitude"], 90)
            or not _number(row["longitude"], 180)
            or ("accuracyM" in row and (not _number(accuracy, math.inf) or accuracy < 0))
        ):
            raise _invalid()
        point = {
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "datum": "WGS84",
        }
        if "accuracyM" in row:
            point["accuracy_m"] = accuracy
        # 同一时刻只保留一个点；完全相同的重复行是无害的，互相矛盾的不猜。
        if points.setdefault(stamp, point) != point:
            raise _invalid()
    if len(points) > MAX_POINTS:
        raise Rejected("too-many-points", "一份定位文件最多包含 4096 个定位点。")
    for point in points.values():
        place = places.lookup(point["latitude"], point["longitude"], point.get("accuracy_m")) if places else None
        point["label"] = place["place_name"] if place else f'{point["latitude"]}, {point["longitude"]}'
        if place:
            point.update(place)
    return [
        {
            "type": "location",
            "evidence": "observed",
            "started_at": (EPOCH + timedelta(milliseconds=stamp))
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z"),
            "ended_at": None,
            "format": OUTPUT_FORMAT,
            "data": points[stamp],
        }
        for stamp in sorted(points)
    ]
