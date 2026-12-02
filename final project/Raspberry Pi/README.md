# 树莓派端：摄像头 → 关键点 → 上传到云

```
摄像头 → MediaPipe Holistic（本机）→ 每帧 543 个关键点 → 后台线程每 5 帧 POST /stream → GCP 服务器
                                                                                         │
                                       每个手势结束（手放下）后返回一个词 ◀───────────────┘
```

- 只上传关键点（float16，约 3 KB/帧），不上传画面。
- 手势切分和识别都在服务器上做（`../gcp assets`），本机只负责提取关键点。
- 同一套代码能在 **Windows**（现在暂时用来代替树莓派）、**树莓派 OS 64 位**和 macOS 上运行。

## 安装

### Windows

需要 64 位的 Python 3.10–3.12。

```bat
py -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python pi_uploader.py
```

### 树莓派

必须是 **64 位**的 Raspberry Pi OS（Bookworm），因为 MediaPipe 只有 aarch64 的安装包。

```bash
python3 -m venv --system-site-packages venv    # 带上系统包，这样 Pi 摄像头模块要用的 picamera2 也能用
source venv/bin/activate
pip install -r requirements.txt
python pi_uploader.py --no-preview             # 没接显示器时用这个，结果打印在终端
```

- USB 摄像头直接用。
- Pi 摄像头模块（排线接口）加 `--picamera`。如果缺 picamera2，先装：`sudo apt install python3-picamera2`。

第一次运行时会自动下载 MediaPipe 模型到 `models/`，约 14 MB。

## 使用

```bash
python pi_uploader.py                                  # 默认摄像头 0，默认服务器
python pi_uploader.py --server http://<VM IP>:5000     # 指定服务器
python pi_uploader.py --video clip.mp4                 # 用视频文件代替摄像头（按原速播放）
python pi_uploader.py --save run.npz                   # 同时把关键点存到本地
```

**服务器地址**默认是 `http://104.196.110.57:5000`，也就是现在 `lab6-server` 的地址。虚拟机重启后 IP 可能会变，到时候用 `--server` 指定新地址，或者设环境变量 `ASL_SERVER`。

预览窗口里：
- 左上角是帧率和服务器状态（绿色表示连上了，后面是往返延迟）；
- 下面一行显示有没有检测到手；
- 左下角大字：正在比划时显示灰色的临时猜测，手放下后显示最终结果；
- 按 `q` 或 `Esc` 退出，按 `m` 切换镜像。

退出时会把识别出的整句打印出来。

**比划要求**（服务器靠这些切分手势）：
- **两个手势之间把手放下**，放到腰部左右。
- 画面里最好能看到上半身到腰。
- 只有一个人，光线充足。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--server` | `$ASL_SERVER` 或上面的地址 | 服务器 |
| `--device` | 本机主机名 | 设备名，Mac 监视器里会显示 |
| `--camera N` / `--picamera` / `--video 文件` | 摄像头 0 | 输入来源（三选一） |
| `--width --height --fps` | 640 480 30 | 向摄像头请求的分辨率和帧率 |
| `--chunk` | 5 | 每次上传几帧 |
| `--no-preview` | 关 | 不开窗口，适合没有显示器的树莓派 |
| `--save x.npz` | — | 同时保存关键点和时间戳，可以用 `../gcp assets/client_example.py` 重发 |

## 文件

| 文件 | 作用 |
|---|---|
| `pi_uploader.py` | 主程序：读取摄像头或视频、提取关键点、显示预览、打印结果 |
| `holistic.py` | MediaPipe Holistic（Tasks API）→ `(543, 3)`，和 Mac demo 的提取方式完全相同 |
| `uploader.py` | 后台上传线程：攒够几帧就发一次。网络慢不会卡住摄像头；服务器断开时只保留最近 3 秒，恢复后从新的一段开始 |

## 注意

- **帧率**：模型是按 30 fps 训练的，低于 20 fps 时，快的手势会认得差。程序会显示实际帧率；`--no-preview` 模式下每 5 秒打印一次，低于 15 fps 时会给出警告。树莓派 4 只有 CPU，跑 Holistic 能到多少帧还没测过。
- **不要自己镜像画面**：程序把原始画面送进 MediaPipe，只有预览窗口是镜像的。
- 同一时间只有一台设备用同一个 `--device` 名字。默认用主机名，所以一般不会冲突。

## 已经测过 / 还没测过

- **测过**（在 Mac 上，用本地服务器）：
  - 用 `--video` 实时播放 `demo.MOV`（47 秒，2019 帧），全部上传成功，往返 3–28 ms。
  - 服务器切出 16 个手势。词表内、且置信度高的 8 个（thank you、yes、no、he/she/it、we/us、who、where、why）全部认对，和 Mac demo 的结果一致。
  - 服务器断开时，摄像头循环不会被卡住（每帧入队 < 0.2 ms）；服务器恢复后能自动接上。
  - 预览画面能正常绘制。
- **还没测过**：真正的 Windows 电脑、树莓派、Pi 摄像头模块（`--picamera`）、实时摄像头输入。摄像头和视频文件走的是同一套处理流程，只是读帧的方式不同。
