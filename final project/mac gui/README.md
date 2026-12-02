# ASL 服务器监视器（Mac GUI）

实时显示 GCP 服务器**收到的关键点**和**识别结果**：
- 全身骨骼，包括身体、脸部轮廓和两只手；
- 左右手各一个可以旋转的 3D 视图；
- 当前识别结果、前 5 候选、字幕条和历史记录。

服务器收到谁发来的数据都会显示，树莓派和 `simulate_pi.py` 都可以。

![截图：simulate_pi.py 实时发送 demo_sentence.npz，正在比 NO](screenshot.png)

```bash
pip install -r requirements.txt      # 或者直接用 mac demo 的 asl-demo 环境，已经装好了
python monitor_gui.py http://<VM IP>:8000
```

服务器地址会被记住，下次直接 `python monitor_gui.py` 就行。也可以在窗口顶部修改地址，然后点「连接」。

## 界面

| 区域 | 内容 |
|---|---|
| 左侧大图 | 服务器收到的每一帧，按原始时间戳的节奏回放。白色是身体，灰色是脸部轮廓，橙色是左手，蓝色是右手（都是打手语者自己的左右）。底部的大字是当前结果；正在比划时显示灰色斜体的临时猜测，比如 `no?` |
| 右上两个小图 | 左右手的 3D 骨骼（用 MediaPipe 的 z 值）。**拖动可以旋转，双击复位**。离镜头越近，颜色越亮、线越粗；白点是指尖 |
| 右侧 | 识别结果、置信度、来源设备、方式（stream / predict / segment）、时间段、前 5 候选 |
| 字幕条和历史 | 依次识别出的词。灰色带 `?` 的是低置信度结果（< 50%），多半是词表外的手势 |
| 顶部选项 | 画面比例（要和树莓派摄像头一致，比如 640×480 选 4:3）、镜像显示（默认打开，像照镜子）、显示脸部 |

- 实时流（`/stream`）：骨骼会跟着树莓派的画面动，延迟大约是上传间隔加上网络往返时间。每个手势在手放下后约 0.25 秒出结果。
- 单次上传（`/predict`、`/segment`）：一个手势的帧是一次性到达的，GUI 会按原速回放一遍，回放到这个手势结束时才显示结果，所以骨骼和结果是对得上的。
- 刚连接时，会把服务器上最近 20 条结果放进历史列表，但不会放进字幕条。

## 工作方式

GUI 每 0.1 秒轮询一次服务器：
- `GET /monitor/frames?after=<序号>`：新到的帧，`.npz` 格式，float16；
- `GET /monitor/results?after=<序号>`：新的结果，以及正在比划的手势的临时猜测。

帧率是 30 fps 时，数据量大约每秒 100 KB。接口格式见 `../gcp assets/API.md`。

| 文件 | 作用 |
|---|---|
| `monitor_gui.py` | GUI（PySide6）：网络轮询线程、按时间戳回放、绘图 |
| `skeleton.py` | 543 个关键点的布局和骨骼连线，从 MediaPipe 复制而来，所以不需要安装 mediapipe |

## 本地试用（不需要 GCP）

```bash
cd "../gcp assets" && python app.py                 # 终端 1：本地服务器
```

```bash
python monitor_gui.py http://localhost:8000         # 终端 2：GUI
```

```bash
cd "../gcp assets" && python simulate_pi.py --loop  # 终端 3：假的树莓派，循环发送样例
```
