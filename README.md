# Eupho Location · 位置处理器

把手机上传的一份定位文件拆成一条条**位置记录**，供获准读取记录的应用使用。它是一个独立的 Tenon 处理器包，不依赖 Core 的私有接口。背景见 [eupho-server#165](https://github.com/eupho-project/eupho-server/issues/165)。

**当前状态（2026-12-29）：** 0.1.0（只有坐标）已装在 20003 上。地名在分支 `feat/place-names`（0.2.0）：离线测试通过，用真实的高德接口对公开地点跑过，**还没有在真实的 Tenon 和 Core 上联调，也没有部署**。

## 做什么，不做什么

- **做：** 一份定位文件里的每个定位点产生一条记录，含定位时间、经纬度、误差半径和坐标系。管理员配置了地图服务时再加上地名。
- **不做：** 不判断停留、到达、轨迹或常去地点。这些要看多份文件，按单一来源原则属于上层应用（见 [Eupho 文档站](https://eupho-project.github.io/docs/eupho/dev/)的「Eupho Core 开发 → 通用处理器」）。

## 输入

只匹配下面这一种原件，其余在读取前打回：

| 字段 | 值 |
| --- | --- |
| `type` | `location` |
| `format` | `earrecorder.location.v1` |
| `media_type` | `application/json` |

文件内容是一个 JSON 数组，由 [eupho-phone](https://github.com/eupho-project/eupho-phone) 生成：

```json
[{"timestampMs": 1798000000000, "latitude": 39.9042, "longitude": 116.4074, "accuracyM": 12.5}]
```

`accuracyM` 可省略。坐标系是 WGS 84。文件上限 2 MiB、4096 个点。

## 输出

每个定位点一条记录：`type=location`，`evidence=observed`，`started_at` 是**定位点自己的时间**，`ended_at` 为空。结构化格式 `eupho_location.point.v2`：

| 字段 | 说明 |
| --- | --- |
| `label` | 显示用的一句话，必填。有地名时是地名，否则是 `39.9042, 116.4074` |
| `latitude`、`longitude` | 度，必填 |
| `datum` | 固定为 `WGS84`，必填 |
| `accuracy_m` | 水平误差半径（米），设备没给时省略 |
| `place_name` | 地名，查不到或没配置地图服务时省略 |
| `place_level` | `precise`（一栋楼或一个楼群）、`area`（小区、校区或园区）、`street`（街道或区县） |
| `place_area` | 地名之外更大一层的名称，例如楼所在的园区 |
| `place_source` | 地名来源，目前只有 `amap` |

文本渲染就是 `label`。0.1.0 用的是 `eupho_location.point.v1`（没有 `label` 和地名字段），已发布的记录不变。

## 地名

**默认不查地名，也不联网。** 管理员在 Tenon 的模块启动配置里写入高德 Web 服务密钥后才启用：

```toml
# <Tenon 运行根>/config/eupho.location.points.toml，权限 0600
[amap]
key = "……"
```

启用后，**每个要查的定位点的坐标会发给高德**（`restapi.amap.com`，逆地理编码）。请求固定直连，不读代理设置。发出前由 WGS 84 转成高德使用的 GCJ-02；记录里保存的仍是原始的 WGS 84 坐标。中国以外的点不发送。

选名规则来自对公开地点的实测（[eupho-location#2](https://github.com/eupho-project/eupho-location/issues/2)）：

| 定位误差 | 写什么 |
| --- | --- |
| 不超过 30 米 | 包含该点的最小的楼或小区；酒店、商场这类楼内的一部分让位给整栋楼 |
| 30 到 200 米，或设备没给误差 | 包含该点的最外层区域（校区、小区、园区） |
| 超过 200 米 | 街道或区县 |

只使用「包含该点的区域」，不使用「最近的地点」，后者在住宅区常是别的楼号或店铺。**住宅区只能到小区和分区，拿不到楼号。**

每份文件最多查 48 次、总共 60 秒，约 11 米范围内同一误差档的点只查一次。超出上限、查询失败或查不到时，这个点照常产出记录，只是没有地名。

**使用限制：** 高德的公开条款不允许存储服务数据。这一功能目前只用于团队内部测试，对外之前需要换数据来源或取得许可。

## 处理规则

| 情况 | 结果 |
| --- | --- |
| 空数组 | 成功，零条记录 |
| 完全相同的重复行 | 合并为一条 |
| 同一时刻两个不同坐标、缺字段、多余字段、坐标越界、非法 JSON | 整份打回 `invalid-input`，不发布部分结果 |
| 超过 2 MiB | 读取前打回 `input-too-large` |
| 超过 4096 个点 | 打回 `too-many-points`，不截断 |
| 地名查询失败或超出上限 | 记录照常产出，不带地名，任务仍然成功 |

**已知限制：** 手机不动时，同一个旧定位点会出现在连续多份文件里。处理器一次只看一份文件，不能跨文件去重，由应用按记录时间和坐标合并。

## 开发

业务逻辑在 [modules/points/processor.py](modules/points/processor.py)，地名查询在 [modules/points/places.py](modules/points/places.py)，协议入口 [modules/points/main.py](modules/points/main.py) 沿用 [eupho-package-template](https://github.com/eupho-project/eupho-package-template/tree/db409b1af1ca0f43c61317741db582f3a5c0a7dc) 的文本处理器入口。`launch`、`vendor/` 和锁文件也来自该模板。

离线测试只用合成坐标，不需要 Tenon：

```bash
uv sync --locked --group processor --no-install-project
```

```bash
.venv/bin/python -IB -W error -m unittest discover -s tests -v
```

真实联调按 [Eupho 文档站](https://eupho-project.github.io/docs/eupho/dev/)的「模块开发 → 用 Core 检查源码包 → 检查处理器」进行，需要 Linux、Tenon 和配套的 Core：

```bash
check processor eupho.location.points --input "$SAMPLE" --type location --format earrecorder.location.v1 --media-type application/json
```

不要用真实的定位文件测试。
