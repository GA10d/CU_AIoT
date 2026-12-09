# 接口说明（给树莓派端）

两种分工都支持：

- **云端提取（默认，`../Raspberry Pi/pi_uploader.py` 就是这样做的）**：树莓派只把摄像头画面压成小 JPEG 发上来（`POST /stream_frames`，见第 5 节），服务器跑 MediaPipe Holistic 再识别。树莓派 4 跑 Holistic 只有 3–4 fps，太慢，所以推荐这种方式。
- **本地提取**：树莓派自己跑 MediaPipe Holistic，每帧得到 543 个关键点，只上传关键点（第 1–4 节）。适合性能够的设备（PC、树莓派 5）。

## 1. 关键点格式

每帧是一个 `(543, 3)` 的 float 数组，一段就是 `(T, 543, 3)`：

| 下标 | 部位 | 点数 |
|---|---|---|
| 0–467 | 脸（face mesh） | 468 |
| 468–488 | 左手（打手语者自己的左手，按 MediaPipe 的标注） | 21 |
| 489–521 | 身体（pose） | 33 |
| 522–542 | 右手 | 21 |

- 每个点是 `(x, y, z)`，直接用 MediaPipe 给的值：x、y 是相对于图像宽、高归一化的 0–1 坐标，z 不用做处理。
- **某个部位这一帧没检测到，就把那一整段填成 NaN**（JSON 里用 `null`）。不要填 0。
- **人脸只取前 468 个点**。新版 MediaPipe Tasks 的人脸会带 10 个虹膜点，一共 478 个，多出来的丢掉。
- **用摄像头的原始画面做提取，不要镜像**。预览时想镜像，只翻转显示用的那一份。
- 帧率尽量接近 **30 fps**，因为模型是用 30 fps 的手机视频训练的。服务器会把更高的帧率降到 30 fps，但低于 20 fps 时它会在返回里给出 `warning`，快的手势会认得比较差。
- 尽量每帧都带上**时间戳**（秒，比如 `time.time()`，或者摄像头的时间戳）。服务器用时间戳重采样、切分手势。不带时间戳时，服务器就按 `fps` 参数（默认 30）推算时间。

### 从 MediaPipe 结果组装一帧

```python
import numpy as np

def to_frame(result) -> np.ndarray:
    """MediaPipe Holistic 结果 -> (543, 3)，没检测到的部位是 NaN。"""
    frame = np.full((543, 3), np.nan, dtype=np.float32)
    parts = (
        (result.face_landmarks, 0, 468),
        (result.left_hand_landmarks, 468, 21),
        (result.pose_landmarks, 489, 33),
        (result.right_hand_landmarks, 522, 21),
    )
    for lms, start, n in parts:
        if lms:
            lms = getattr(lms, "landmark", lms)  # 旧版 mp.solutions.holistic 多包了一层 .landmark
            frame[start:start + n] = [[p.x, p.y, p.z] for p in list(lms)[:n]]
    return frame
```

新版 Tasks API（`HolisticLandmarker`）和旧版 `mp.solutions.holistic` 都能用这个函数。我们在 Mac 上测试用的是 Tasks API 的 VIDEO 模式。

## 2. 三种发送方式

最省事的是直接 `from client_example import predict, StreamClient`。这个文件只依赖 numpy。

| 方式 | 适合 | 谁来切分手势 |
|---|---|---|
| `POST /stream` | **实时**：边拍边发，每 5 帧左右发一次 | 服务器（手放下就算一个手势结束） |
| `POST /predict` | 树莓派自己判断出一个手势的起止，然后整段发上来 | 树莓派 |
| `POST /segment` | 录好一整段（多个手势）一次性上传 | 服务器 |

### 实时（推荐）

```python
from client_example import StreamClient

sc = StreamClient("http://<VM IP>:5000", device="pi1", chunk=5)
while True:
    frame = to_frame(result)          # (543, 3)
    for r in sc.add(frame, time.time()):
        print(r["label"], r["prob"])  # 手势结束、手放下约 0.25 秒后返回
sc.close()                            # 结束时调用，把正在比的那个手势也识别掉
```

- 两个手势之间**要把手放下**（大约到腰部）。服务器靠手腕相对肩膀、臀部的高度判断手势的开始和结束，所以画面里最好能拍到上半身到腰。
- 每次上传的返回里还有：
  - `partial`：正在比的手势的临时猜测；
  - `active`：当前是否正在比划。
- 每次上传的返回里还有 `clip`（这段流在监视接口里的编号）、`seg`（服务器切分手势的状态，见下面）和 `new_stream`（这次上传是否开始了新的一段流，以及原因：`reset` / `idle` / `clock` / `first`，否则为 null）。
- `StreamClient` 的上传在调用者的线程里进行。如果网络慢、拖慢了摄像头循环，就把 `add()` 放到单独的线程里。
- 一个 `device` 超过 5 秒没有发数据，下次上传就会当成新的一段流。

### 一次一个手势

```python
from client_example import predict
r = predict(landmarks, timestamps=ts, server="http://<VM IP>:5000", device="pi1")
# r["word"], r["label"], r["prob"], r["top"], r["low_confidence"]
```

## 3. HTTP 细节（不用 client_example.py 时参考）

请求体可以是下面三种之一：
- `Content-Type: application/octet-stream`：
  - `.npy`，形状 `(T, 543, 3)`，float32 或 float16 都可以，float16 能省一半流量；
  - 或者 `.npz`，包含 `landmarks`，可选 `timestamps`（秒，形状 `(T,)`）。
- `multipart/form-data`：文件字段名是 `file`，内容同上。
- JSON：`{"landmarks": [[[x, y, z], ...543 个], ...], "timestamps": [...], "fps": 30}`，缺失的点写 `null`。JSON 比二进制大很多倍。

参数可以放在 query string、表单或 JSON 里：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `fps` | 30 | 没有时间戳时，用它推算时间 |
| `k` | 5 | 返回前几个候选，上限 20 |
| `device` | 客户端 IP | 设备名。在 `/stream` 里区分不同的流，监视器里也会显示 |
| `reset` | 0 | 仅 `/stream`：设为 1 表示开始一段新的流 |
| `monitor` | 1 | 仅 `/predict`：设为 0 时不进监视接口（Mac GUI 的测试模式用它做"整段识别"对照） |

### 返回

`/predict` 返回 200（检测不到手时返回 422）：

```json
{
  "word": "thankyou", "label": "thank you", "prob": 0.86, "low_confidence": false,
  "top": [{"word": "thankyou", "label": "thank you", "prob": 0.86}, "..."],
  "frames_used": 44, "infer_ms": 9.4, "frames_in": 75, "input_fps": 30.0, "total_ms": 12.3
}
```

- `word` 是词表里的原始写法（`thankyou`），`label` 是给人看的写法（`thank you`）。
- `low_confidence` 在 `prob < 0.5` 时为 true，这时多半是词表外的手势。模型只认识 250 个词，词表外的手势也会被硬猜成其中一个，可以用 `GET /vocab` 查看词表。

`/segment` 返回每个手势一项，外加由高置信度词拼成的 `text`：

```json
{"text": "thank you yes no",
 "segments": [{"start_s": 1.13, "end_s": 2.42, "word": "thankyou", "prob": 0.93, "...": "..."}],
 "frames_in": 417, "input_fps": 30.0, "total_ms": 52.5}
```

`/stream` 返回：

```json
{"results": [{"start_s": 6.38, "end_s": 8.32, "word": "yes", "prob": 0.73, "...": "..."}],
 "active": false, "partial": null, "frames_in": 5, "stream_time": 8.6}
```

`results` 在大多数请求里是空的，只有某个手势刚结束时才有内容。

`/stream` 和 `/stream_frames` 的返回里都有 `seg`，可以拿来在设备上显示服务器怎么切分：

```json
"seg": {"state": "signing", "height": 0.82, "enter": 0.35, "exit": 0.25, "rest": 0.02,
        "rest_learned": true, "still": false, "out_of_frame": false,
        "enter_y": 0.71, "exit_y": 0.77, "ends": 3,
        "last_end": {"t": 8.42, "kept": true, "why": "sign"}}
```

| 字段 | 含义 |
|---|---|
| `state` | `rest`（手放下了）、`signing`（正在比划）、`ending`（手刚放下，约 0.25 秒内没再抬起就结束这个手势） |
| `height` | 较高那只手腕的高度：臀部是 0，肩膀是 1 |
| `enter` / `exit` | 开始线和放下线的高度。默认是 0.35 / 0.25；服务器发现手放得比较高（比如放在桌面上）时，会自动调高 |
| `rest`、`rest_learned` | 服务器学到的"手放下"的高度。手在 0.45 以下静止约 0.8 秒时更新 |
| `enter_y` / `exit_y` | 两条线在最后一帧画面里的 y 坐标（0–1，没有镜像）。可以直接画横线 |
| `ends`、`last_end` | 到目前为止结束过几次，以及最近一次结束的时间（秒，从流开始算）和结果：`sign` 送去识别了；`too_short` 太短，忽略；`moved_to_rest` 只是把手挪到休息位置，忽略 |

出错时返回 400，内容是 `{"error": "..."}`。常见原因：形状不对、文件无法解析、时间戳数量和帧数不一致。

## 4. 其他接口

| 接口 | 作用 |
|---|---|
| `GET /health` | 服务器是否正常 |
| `GET /vocab` | 250 个词 |
| `GET /monitor/frames?after=N` | 序号 N 之后收到的所有帧（`.npz`），给 Mac 监视器 GUI 用。实时流的帧还带切分状态：`seg_state`（-1 不是实时流，0 手放下，1 比划中，2 手刚放下）、`seg_height`、`seg_enter`、`seg_exit` |
| `GET /monitor/results?after=N` | 序号 N 之后的所有识别结果，以及正在进行的临时猜测。还有 `kind: "event"` 的事件：`stream_start`（新的一段流，带 `reason`）和 `sign_dropped`（手放下了但不算手势，带 `why`） |

## 5. 上传摄像头画面（云端提取）：`POST /stream_frames`

`../Raspberry Pi/uploader.py` 里的 `StreamUploader(kind="jpeg")` 已经实现了这个接口，可以直接用。

请求体是一个 `.npz`（`Content-Type: application/octet-stream`），包含：

| 字段 | 形状 | 说明 |
|---|---|---|
| `jpeg` | `(N,)` uint8 | N 张 JPEG 首尾拼接在一起 |
| `sizes` | `(N,)` int64 | 每张 JPEG 的字节数 |
| `timestamps` | `(N,)` float64 | 每帧的拍摄时间（秒，只要递增就行，比如 `time.monotonic()`） |

参数和 `/stream` 一样，放在 query string 里：`device`、`reset`、`k`。

- **画面不要镜像**。
- 宽度用 **640 px** 左右。打手语的人在画面里比较小时，320 px 会明显降低准确率（实测平均置信度 72%，640 px 是 83%）；如果人占满画面，320–480 px 也够用。
- 帧率 **15 fps** 就够了。实测 15 fps 和 30 fps 准确率一样，降到 6 fps 也基本不掉；但服务器每帧要算约 55 ms，30 fps 会超过它一个流的处理能力。
- 每次上传几帧即可（客户端默认攒 0.2 秒发一次）；一次最多 120 帧。

服务器收到后**立即返回**：帧先放进这个设备的队列，由后台线程逐帧提取关键点，再交给和 `/stream` 相同的切分和识别流程。所以：
- 返回里的 `results` 是**从上次上传到现在**完成的手势；最后一个手势在 `POST /stream/end` 的返回里。
- 其他返回字段：`partial`、`active`（同 `/stream`），`queued`（还在排队的帧数，持续变大说明服务器跟不上，应该降低帧率），`dropped`（排队超过 60 帧时丢掉的最老帧数），`extract_ms`（服务器每帧提取耗时），`hands`（最近一帧是否检测到左手、右手），`face`。
- JPEG 头不对返回 400；服务器没装 mediapipe 时返回 503（`GET /health` 里 `frame_upload` 为 false）。
- 提取出的关键点同样会进监视接口，Mac 监视界面照常显示骨骼。

## 6. 智能家居：句子、灯和 OLED（`/home/*`）

服务器把每个设备连续认出的单词匹配成句子（见 README），结果变成发给 ESP32 的命令。ESP32 的代码在 `../esp 32/`。

### 树莓派能拿到什么

`/stream`、`/stream_frames`、`/stream/end` 的返回里多了一个 `sentence` 字段：

```json
"sentence": {"pending": ["room", "black"],
             "last": {"matched": true, "source": "template", "text": "It's dark, please turn on the light.",
                      "intent": "lamp:on", "gloss": ["room", "black", "lamp", "please"],
                      "words": ["room", "black", "lamp", "please"], "reason": "complete"}}
```

- `pending`：这句话目前已经认出的词。
- `last`：这个设备最近完成的一句话。
  - `source`：`template` 表示匹配上了模板；`grammar` 表示没有模板，由语法规则翻译（例如 YESTERDAY PIZZA → `Yesterday I ate pizza.`）；`null` 表示没看懂，这时 `matched` 是 false、`text` 是 null。
  - `gloss`：句子实际用的词。语法翻译时，可能是某个手势的第 2、3 候选。
  - `words`：每个手势的首选词。
- `intent` 的取值：`lamp:on`、`lamp:off`、`lamp:up`、`lamp:down`、`time`、`place`、`weather:rain_now`、`weather:rain_tomorrow`、`weather:snow_tomorrow`、`weather:hot`、`weather:sun`、`weather:cloud`、`weather:wet`；只显示句子的为 `null`。
- `reason` 表示这句话为什么结束：
  - `complete`：已经是完整的一句话；
  - `gap`：手放下停了 2.5 秒（已比的词只是动作句开头时是 6 秒）；
  - `next`：下一个手势接不上这句话；
  - `max`：已经比了 8 个手势；
  - `flush`：流结束了。

### 接口

| 接口 | 作用 |
|---|---|
| `GET /home/poll?esp=esp32&after=N&lamp=L` | ESP32 每 0.5 秒调用一次，返回序号 N 之后的命令：`{"seq", "commands": [...]}`。`after=-1` 表示刚启动，只返回当前序号。`lamp` 是 ESP32 当前的亮度档位（0–4），会显示在 `/home/state` 里 |
| `POST /home/words` | 不比手语，直接输入一句话的单词：`{"text": "lamp please"}` 或 `{"words": [...]}`，流程和比手语完全一样 |
| `POST /home/command` | 直接发命令：`{"lamp": "on\|off\|up\|down"}`、`{"text": "Hello", "title": "MESSAGE"}`、`{"intent": "time"}` |
| `POST /home/reset` | 比错了，重新开始：丢掉正在比的这句话已经认出的词（`{"device": "pi1"}` 只清这台设备，`{}` 清全部），OLED 显示 `RESET`。返回 `{"dropped": {"pi1": ["dog", "hungry"]}}`。Mac GUI 的「重置句子」按钮用的就是它 |
| `GET /home/state` | ESP32 是否在线、最近一次轮询、各设备正在比的句子（`pending`：已认出的词；`preview`：目前翻译出的英文）、最近 20 句话 |

命令有两种：

```json
{"id": 7, "type": "lamp", "action": "on"}
{"id": 8, "type": "screen", "pages": [
    {"title": "OUTSIDE RAIN", "text": "Is it raining outside?", "hold": 3},
    {"title": "LOOKING UP...", "lines": ["Is it raining", "outside?"], "hold": 10, "placeholder": true}]}
```

- 每一页显示 `hold` 秒，然后翻到下一页；最后一页显示完，回到空闲画面。
- 页面里的字段：
  - `title`：顶上反色的标题栏，最多 16 个字符；
  - `text`：一句话。ESP32 自动换行，并选能放下的最大字号：
    - 3 倍：每行 5 个字符，2 行；
    - 2 倍：每行 8 个字符，3 行；
    - 2 倍高、1 倍宽：每行 16 个字符，3 行；
    - 1 倍：每行 16 个字符，6 行；
    - 还放不下，就去掉标题栏（7 行）；再放不下就每 1.5 秒往上滚一行。
    - 单词不会被拆开，放不下一个单词的字号直接跳过；
  - `big`：一行 2 倍大字，最多 8 个字符；
  - `clock`：`{"h", "m", "s"}`，显示一个会走的时钟；
  - `lines`：普通文字，每行 16 个字符；`"scale": 2` 时每行 8 个字符。
- 只能用 ASCII 字符，因为 OLED 的字库里只有这些。
- 带 `"then": true` 的屏幕命令，会排在当前这一页后面显示，而不是立刻替换它。查询结果用的就是这种：句子先显示满 3 秒，再显示答案；遇到标了 `placeholder` 的「LOOKING UP...」页则直接替换。

### 其他设置（环境变量）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SENTENCE_GAP` | 2.5 | 手放下停多少秒算一句话结束 |
| `SENTENCE_PREFIX_GAP` | 6 | 已经比的词只是动作句的开头（比如只比了 LAMP）时，要停多少秒才结束 |
| `HOME_IGNORE_DEVICES` | `mac-test,mac-teach` | 这些设备的手势不参与句子匹配（Mac 的测试模式和教学模式） |
| `HOME_TOKEN` | 空 | 设置后，`/home/poll`、`/home/words`、`/home/command` 都要带上 `?token=...`；ESP32 的 `config.py` 里也要填同一个值 |
| `HOME_LAT`、`HOME_LON`、`HOME_CITY`、`HOME_TZ` | 空 | 固定家的位置，不按 IP 查 |
