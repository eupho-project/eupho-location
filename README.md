# Eupho Location · 位置处理器

把手机上传的一份定位文件拆成一条条**位置记录**，供获准读取记录的应用使用。它是一个独立的 Tenon 处理器包，不依赖 Core 的私有接口。背景见 [eupho-server#165](https://github.com/eupho-project/eupho-server/issues/165)。

**当前状态（2026-12-29）：** 离线测试通过。已用 Core 的检查工具在真实的 Tenon 和 Core（eupho-server `4ed92fb`，Tenon `9637091`）上跑过三份合成样本：3 个定位点产出 3 条记录，空数组成功零条，纬度越界的文件被打回。**还没有部署到任何实例**，也没有用手机真实上传的定位文件验证过。

## 做什么，不做什么

- **做：** 一份定位文件里的每个定位点产生一条记录，含定位时间、经纬度、误差半径和坐标系。
- **不做：** 不查地名（方案见 #165，待定），不联网，不判断停留、到达、轨迹或常去地点。这些要看多份文件，按[单一来源原则](https://github.com/eupho-project/eupho-server/blob/dev/docs/design/processors.md)属于上层应用。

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

每个定位点一条记录：`type=location`，`evidence=observed`，`started_at` 是**定位点自己的时间**，`ended_at` 为空。结构化格式 `eupho_location.point.v1`：

| 字段 | 说明 |
| --- | --- |
| `latitude`、`longitude` | 度，必填 |
| `datum` | 固定为 `WGS84`，必填 |
| `accuracy_m` | 水平误差半径（米），设备没给时省略 |

文本渲染为 `39.9042, 116.4074`。以后加地名时使用新的格式名，不改这一个。

## 处理规则

| 情况 | 结果 |
| --- | --- |
| 空数组 | 成功，零条记录 |
| 完全相同的重复行 | 合并为一条 |
| 同一时刻两个不同坐标、缺字段、多余字段、坐标越界、非法 JSON | 整份打回 `invalid-input`，不发布部分结果 |
| 超过 2 MiB | 读取前打回 `input-too-large` |
| 超过 4096 个点 | 打回 `too-many-points`，不截断 |

**已知限制：** 手机不动时，同一个旧定位点会出现在连续多份文件里。处理器一次只看一份文件，不能跨文件去重，由应用按记录时间和坐标合并。

## 开发

业务逻辑在 [modules/points/processor.py](modules/points/processor.py)，协议入口 [modules/points/main.py](modules/points/main.py) 沿用 [eupho-package-template](https://github.com/eupho-project/eupho-package-template/tree/db409b1af1ca0f43c61317741db582f3a5c0a7dc) 的文本处理器入口。`launch`、`vendor/` 和锁文件也来自该模板。

离线测试只用合成坐标，不需要 Tenon：

```bash
uv sync --locked --group processor --no-install-project
```

```bash
.venv/bin/python -IB -W error -m unittest discover -s tests -v
```

真实联调按 [用 Core 检查源码包](https://github.com/eupho-project/eupho-server/blob/dev/docs/developer/testing.md#检查处理器)进行，需要 Linux、Tenon 和配套的 Core：

```bash
check processor eupho.location.points --input "$SAMPLE" --type location --format earrecorder.location.v1 --media-type application/json
```

不要用真实的定位文件测试。
