# 树莓派端：摄像头 → 上传到云

```
默认（--extract cloud）：
摄像头 → 640 px JPEG，15 fps → 后台线程每 0.2 秒 POST /stream_frames → GCP：MediaPipe 提取关键点 → 切分 → 识别
                                                                                                    │
                                              每个手势结束（手放下）后返回一个词 ◀───────────────────┘
可选（--extract local）：
摄像头 → MediaPipe Holistic（本机）→ 543 个关键点 → POST /stream → GCP：切分 → 识别
```

**为什么默认把关键点提取放到云上**：
- 树莓派 4 跑 MediaPipe Holistic 只有 3–4 fps（[Nocera et al., Sensors 2024](https://pmc.ncbi.nlm.nih.gov/articles/PMC11244600)）。
- 我们在 60 段 WLASL 视频上测过：帧率降到约 6 fps，准确率基本不变（首选 83%）；降到 3.6 fps，首选只剩 65%。
- 换成单独的手部、脸部模型也省不了算力，而且脸不能去掉：没有脸部的点，首选会从 83% 掉到 47%。

所以树莓派只负责拍照、压缩、上传，几乎没有负担。代价是要把画面传到服务器（服务器只在内存里处理，不保存），并且需要大约 2 Mbps 的上行带宽。

同一套代码在 **Windows**（现在暂时用来代替树莓派）、**树莓派 OS 64 位**和 macOS 上都能运行。

## 安装

默认的云端模式只需要 OpenCV 和 numpy，**不需要装 MediaPipe**。

### Windows

```bat
py -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python pi_uploader.py
```

### 树莓派

```bash
python3 -m venv --system-site-packages venv    # 带上系统包，这样 Pi 摄像头模块要用的 picamera2 也能用
source venv/bin/activate
pip install -r requirements.txt
python pi_uploader.py --no-preview             # 没接显示器时用这个，结果打印在终端
```

- USB 摄像头直接用。
- Pi 摄像头模块（排线接口）加 `--picamera`。如果缺 picamera2，先装：`sudo apt install python3-picamera2`。

想在本机提取关键点（`--extract local`）的话，要再装 MediaPipe：`pip install mediapipe`，而且系统必须是 64 位。第一次运行会下载模型到 `models/`，约 14 MB。

### 用 USB 音箱读出句子（`--speak`，可选）

服务器会把认出的手语词变成一句英文，和 ESP32 的 OLED 上显示的是同一句：匹配上模板就用模板，否则由规则语法翻译，例如 YESTERDAY PIZZA → "Yesterday I ate pizza."。加上 `--speak`，每完成一句话，树莓派就用音箱把这句英文读出来。

用 [Piper](https://github.com/OHF-Voice/piper1-gpl) 离线合成语音，不需要联网（只有第一次要下载语音模型）。

```bash
sudo apt install alsa-utils            # 树莓派：提供 aplay
pip install "piper-tts>=1.3"
aplay -L | grep -i "^plughw"            # 找 USB 音箱，例如 plughw:CARD=Device,DEV=0
speaker-test -D plughw:CARD=Device -c 2 -t wav    # 能听到 "Front Left / Front Right" 就对了
python pi_uploader.py --no-preview --speak --audio-device plughw:CARD=Device
```

- 第一次运行会把语音 `en_US-lessac-medium` 下载到 `models/`，约 60 MB。树莓派 4 上合成一个词大约要零点几秒；嫌慢可以换小一点的 `--voice en_US-lessac-low`。
- 一句话在手放下停 2.5 秒后结束（灯的句子比完马上结束），服务器的下一次回复里就带着这句话，于是树莓派把它读出来，同时在终端打印 `[sentence] Yesterday I ate pizza.   <- YESTERDAY PIZZA`。预览窗口里也会显示。
- 退出时，正在比的那句话也会结束并读出来。
- 加 `--speak-words`：每认出一个词（低置信度的不读）也马上读一遍。
- 读的速度跟不上时，只保留最新的 3 句，旧的丢掉，免得声音越拖越晚。
- 如果 USB 音箱已经是系统默认输出，可以不加 `--audio-device`。`--audio-device` 只在 Linux 上有效；Mac 和 Windows 用系统默认输出。

### 舵机云台跟着人转（`--follow-pan`，可选）

摄像头装在一个水平转动的舵机上。加 `--follow-pan`，树莓派会在本机找画面里的人脸，让人一直待在画面中间，比手语的人走动一点也不会出画。

- **接线**：舵机信号线接 **BCM18**（物理引脚 12），舵机电源和地另外接，和树莓派共地。
- **人脸检测**：OpenCV 的 YuNet，每 0.2 秒在缩小到 320×240 的画面上检测一次，树莓派 3B 也跑得动。
- **怎么转**：
  - 人脸中心偏到画面左右 35% 以外，并且连着两次都偏向同一边，才转 `--pan-step` 度，默认 2°；
  - 回到中间就停；
  - 转动范围限制在 65°–115°。
- **不转的情况**：画面里没有脸；或者有两张差不多大的脸，分不清谁是前面的人。
- 装反了（人往左走，镜头往右转），加 `--reverse-pan`。
- 终端每秒打印一次角度和状态，例如 `pan 94 deg | faces=1 x=0.72 moving`。

```bash
sudo apt install pigpio python3-pigpio     # pigpio 用 DMA 定时产生舵机脉冲，比软件 PWM 稳，舵机不抖
sudo systemctl enable --now pigpiod        # pan_tracker.py 连接 [::1]:8888 上的 pigpiod
mkdir -p models && wget -P models https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
python pi_uploader.py --no-preview --speak --follow-pan
```

YuNet 模型约 230 KB，放在 `models/` 里，不会提交到 git。`cv2.FaceDetectorYN` 需要 OpenCV 4.5.4 以上。

## 使用

```bash
python pi_uploader.py                                  # 默认摄像头 0，默认服务器，云端提取
python pi_uploader.py --server http://<VM IP>:5000     # 指定服务器
python pi_uploader.py --video clip.mp4                 # 用视频文件代替摄像头（按原速播放）
python pi_uploader.py --extract local                  # 在本机跑 MediaPipe，只上传关键点
```

**服务器地址**默认是 `http://34.74.231.112:5000`，也就是现在 `lab6-server` 的地址。虚拟机重启后 IP 可能会变，到时候用 `--server` 指定新地址，或者设环境变量 `ASL_SERVER`。

预览窗口里：
- 左上角是实际上传的帧率、每帧大小、服务器往返延迟，以及服务器每帧提取用了多少毫秒；
- 下面一行显示服务器有没有检测到手；
- 绿色虚线是**开始线**，手腕高过它就算开始比划；橙色虚线是**放下线**，手腕低于它就算手放下；
- 第三行是服务器现在的判断：`HANDS DOWN`（手已放下）、`SIGNING`（比划中）、`HANDS LOWERED - confirming`（手刚放下，约 0.25 秒后结束这个手势）；
- 下面短暂出现的提示：`hands down -> recognising`、`new stream ...`（服务器从头开始切分）、`ignored: too short` 等；
- 左下角大字：正在比划时显示灰色的临时猜测，手放下后显示最终结果；
- 按 `q` 或 `Esc` 退出，按 `m` 切换镜像。

两条线和状态都来自服务器，云端模式下大约落后 0.1–0.2 秒。

退出时会打印识别出的整句。云端模式下预览窗口不画骨骼，因为关键点在服务器上；想看骨骼就打开 Mac 监视界面（`../mac gui`）。

**比划要求**（服务器靠这些切分手势）：
- **两个手势之间把手放下**，并**停一下**（不到 1 秒）。
  - 站着：手垂在身体两侧。
  - 坐着：手放在腿上，或者放在桌面上都可以。
  - 服务器会记住手静止时所在的高度，把切分线放在它上面。所以手放在桌面上时，两条线会自动调高，预览里会提示 `lines raised`。
- 画面里要能看到肩膀；看不到腰也没关系，服务器会推算。手放到画面外（比如笔记本摄像头拍不到桌面）也算放下。
- 只有一个人，光线充足。
- 手放在桌面上时，手势要比桌面明显高一些（大约到胸口）。特别低的手势（只比桌面高一点）可能切不出来。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--server` | `$ASL_SERVER` 或上面的地址 | 服务器 |
| `--device` | 本机主机名 | 设备名，Mac 监视器里会显示 |
| `--extract` | `cloud` | `cloud`：上传 JPEG，服务器提取关键点；`local`：本机跑 MediaPipe，只上传关键点 |
| `--camera N` / `--picamera` / `--video 文件` | 摄像头 0 | 输入来源（三选一） |
| `--width --height --fps` | 640 480 30 | 向摄像头请求的分辨率和帧率 |
| `--send-fps` | 15 | 云端模式：每秒上传几帧。15 和 30 准确率一样；服务器每帧约 55 ms，所以别超过 15 |
| `--jpeg-width` | 640 | 云端模式：上传宽度。人在画面里小的时候，320 会明显掉准确率；人占满画面时 320–480 也够 |
| `--jpeg-quality` | 70 | 云端模式：JPEG 质量 |
| `--chunk` | 5 | 每次上传几帧（另外最多攒 0.2 秒就发） |
| `--no-preview` | 关 | 不开窗口，适合没有显示器的树莓派 |
| `--save x.npz` | — | 仅本地模式：同时保存关键点和时间戳 |
| `--speak` | 关 | 每完成一句话，把服务器生成的英文句子读出来（需要 `piper-tts`） |
| `--speak-words` | 关 | 和 `--speak` 一起用：每个认出的词也读出来 |
| `--voice` | `en_US-lessac-medium` | Piper 语音名（自动下载到 `models/`）或 `.onnx` 文件路径 |
| `--audio-device` | 系统默认 | Linux：ALSA 输出设备，例如 `plughw:CARD=Device` |
| `--speak-rate` | 1.0 | 语速，1.2 = 快 20% |
| `--follow-pan` | 关 | 用 BCM18 上的舵机水平跟踪人脸（需要 `pigpiod` 和 YuNet 模型，不能和 `--video` 一起用） |
| `--reverse-pan` | 关 | 和 `--follow-pan` 一起用：反转转动方向 |
| `--pan-step` | 2 | 每次调整转几度（1–6） |

## 文件

| 文件 | 作用 |
|---|---|
| `pi_uploader.py` | 主程序：读取摄像头或视频、压缩上传（或本机提取关键点）、显示预览、打印结果 |
| `uploader.py` | 后台上传线程，能发 JPEG 或关键点。网络慢不会卡住摄像头；服务器断开时只保留最近 3 秒，恢复后从新的一段开始 |
| `holistic.py` | 仅本地模式：MediaPipe Holistic → `(543, 3)`，和 Mac demo 的提取方式完全相同 |
| `speaker.py` | `--speak` 用：后台朗读线程，Piper 合成语音后用 `aplay`（Linux）播放，不会卡住上传 |
| `pan_tracker.py` | `--follow-pan` 用：YuNet 找人脸，通过 pigpio 控制 BCM18 上的舵机，让人保持在画面中间 |

`uploader.py` 从服务器每次回复的 `sentence` 字段里取出新完成的句子（见 `../gcp assets/API.md` 第 6 节），交给 `pi_uploader.py` 去读。

## 已经测过 / 还没测过

- **测过**：
  - 云端模式，从 Mac 经公网连 `lab6-server`：用 `--video` 实时播放 `demo.MOV`（47 秒），客户端不装 MediaPipe。实际上传 15.0 fps，每帧约 17 KB，往返 100–185 ms，服务器每帧提取约 55 ms，没有积压。
    - 服务器切出 16 个手势，词表内 9 个认对 7 个（thank you、yes、no、we/us、who、where、why）。
    - 本地模式同一段视频认对 8 个。单次运行、每个词只有一个样本，差一个词在正常波动范围内。
  - 本地模式：同一段视频全部上传成功，结果和 Mac demo 一致。
  - 服务器断开时，摄像头循环不会被卡住；服务器恢复后能自动接上。
- **还没测过**：真正的 Windows 电脑、树莓派、Pi 摄像头模块（`--picamera`）、实时摄像头输入。摄像头和视频文件走的是同一套处理流程，只是读帧的方式不同。
