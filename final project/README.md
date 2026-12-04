# ASL Smart Home · ASL 手语智能家居

**[English](#english) · [中文](#中文)**

Sign a sentence in American Sign Language to a Raspberry Pi camera. A cloud server recognises each sign, turns the signs into a natural English sentence, and acts on it:
- an ESP32 switches a lamp and shows the sentence on an OLED;
- the Pi reads the sentence aloud;
- a Mac app shows everything live.

对着树莓派的摄像头比一句美国手语。云端服务器认出每个手势，把它们连成一句通顺的英文，然后执行：
- ESP32 控制台灯，并在 OLED 上显示这句话；
- 树莓派把这句话读出来；
- Mac 上的监视器实时显示整个过程。

![Mac monitor, English UI: signing THANK-YOU BATH YES, the server's sentence so far is "Thank you! I want to take a bath."](docs/gui_live_en.png)

---

## English

### How it works

![Architecture: camera → Raspberry Pi → HTTP POST JPEG frames → GCP server (MediaPipe → segmentation → ML word model → rule-based LM) → HTTP polling commands → ESP32 → LED (PWM) and OLED (I²C); the sentence returns in the HTTP response to the Pi, which speaks it through a USB speaker; the Pi turns a pan servo (PWM, GPIO18) to keep the signer's face centred](docs/architecture.png)

1. **Pi**: takes pictures and uploads them; nothing heavy runs on it. A Pi 4 runs MediaPipe Holistic at only 3–4 fps, and accuracy drops sharply below about 6 fps, so keypoint extraction runs in the cloud. With `--follow-pan` it also finds the signer's face (OpenCV YuNet) and turns the camera on a pan servo to keep them in the middle of the frame.
2. **Server**:
   - extracts keypoints;
   - cuts the stream into signs when the hands go down (it learns where "down" is: standing, sitting, hands on a desk);
   - classifies each sign with the Kaggle ISLR 1st-place model (250 words, about 10 ms).
3. **Sentence decoder**: turns the signs into one English sentence (next section).
4. **Outputs**:
   - **ESP32** polls the server, because it sits behind a home router: lamp on/off/brighter/dimmer, and OLED pages whose font size fits the sentence. Questions about time, place and weather are answered on the OLED (ip-api.com, Open-Meteo).
   - **Pi speaker** reads each finished sentence aloud (`--speak`).
   - **Mac GUI** shows the skeleton, top-5 candidates, the sentence being built, and a **Reset sentence** button for when a sign went wrong.

### From signs to English (no LLM)

Each sign arrives with its top-5 candidates and probabilities.

1. **Sentence templates** (61, in `sentences.py`), including every sentence that controls the lamp or asks something. The candidates are aligned to each template by weighted edit distance, so a word that is only the 2nd candidate, an extra unsure sign, or one missing word still finds the right template.
   - In simulation with 20 % of signs misrecognised, 96 % of template sentences come out right and 0.2 % trigger a wrong action.
2. **Rule-based grammar** for everything else:
   - `lexicon.py` gives all 250 words a category and English forms.
   - Viterbi picks the most plausible word sequence among the candidates.
   - `translate.py` applies ASL → English rules: tense from time words, an implied "I", implied verbs (food → eat, drinks → drink, TV → watch …), questions, negation, modals, and if / because / so.

| Signs (ASL order) | English |
|---|---|
| LAMP ON | Turn on the light. *(lamp turns on)* |
| ROOM BLACK | The room is dark. *(lamp turns on)* |
| OUTSIDE RAIN | Is it raining outside? *(OLED shows the weather)* |
| YESTERDAY PIZZA | Yesterday I ate pizza. |
| TOMORROW PIZZA | Tomorrow I want to eat pizza. |
| MY/I HUNGRY PIZZA | I am hungry, I want to eat pizza. |
| WHERE MOM | Where is Mom? |
| LIKE ICE-CREAM HATE CARROT | I like ice cream, but I hate carrots. |
| IF RAIN WE STAY HOME | If it rains, we will stay home. |

The full list of patterns (93 tested examples) is in [gcp assets/README.md](gcp%20assets/README.md).

A sentence ends when:
- an action template is complete (LAMP ON switches the lamp at once);
- the hands stay down for 2.5 s;
- or it reaches 8 signs.

### Screenshots

**Live view.** When a sentence is finished, the bar under the subtitles shows it next to the signs it came from. The dot shows whether the ESP32 is online.

![Live view after a sentence: "Thank you! I don't want to take a bath. Thank you!"](docs/gui_sentence_en.png)

**Teaching mode.** The 61 example sentences, each word demonstrated by a PopSign clip with the server's skeleton. Your own signing from the Pi is checked against the current word.

![Teaching mode, English UI: LAMP PLEASE → "Light, please." 💡 Light on](docs/gui_teach_en.png)

**ESP32 OLED (128×64).** The font is chosen to fit the sentence without splitting words: 2× for short sentences, tall 1×2, then 1×. Longer ones drop the title and scroll. Rendered with the real `screen.py` layout code.

![OLED pages: "Where is Mom?", "Turn on the light.", "Yesterday I ate pizza.", ...](docs/oled_pages.png)

The monitor also has a Chinese UI (switch at the top right). These screenshots are from the Chinese UI:

| Segmentation lines (hands on a desk) | PopSign test mode |
|---|---|
| ![Segmentation](mac%20gui/segmenter.png) | ![PopSign test](mac%20gui/test_mode.png) |

### Components

| Folder | Runs on | What it does |
|---|---|---|
| [`gcp assets/`](gcp%20assets/README.md) | GCP VM (Ubuntu, no GPU) | Flask server: keypoints, segmentation, word model, sentence decoder, ESP32 command queue. API in [API.md](gcp%20assets/API.md) |
| [`Raspberry Pi/`](Raspberry%20Pi/README.md) | Raspberry Pi (also Windows, macOS) | Camera uploader; `--speak` reads sentences through a USB speaker with Piper TTS; `--follow-pan` keeps the signer centred with a pan servo on GPIO18 |
| [`esp 32/`](esp%2032/README.md) | Adafruit ESP32 Feather V2, MicroPython | Lamp on GPIO25 (PWM, 4 levels), 128×64 OLED over STEMMA QT |
| [`mac gui/`](mac%20gui/README.md) | macOS (PySide6) | Monitor: live view, sentence bar and reset, PopSign test mode, teaching mode, Chinese / English |
| [`mac demo/`](mac%20demo/README.md) | macOS | Earlier stand-alone demo: Mac camera, fingerspelling and word recognition |

### Quick start

The server is deployed at `http://34.74.231.112:5000` (systemd service `asl-word`). The VM's external IP changes when it restarts, so update it in the commands below and in `esp 32/config.py`.

**Server** (new VM; see [gcp assets/README.md](gcp%20assets/README.md)):

```bash
cd ~/asl-server && bash setup_vm.sh --service
```

**Raspberry Pi** (camera, speaker and pan servo; the servo needs `pigpiod` and the YuNet model, see [Raspberry Pi/README.md](Raspberry%20Pi/README.md)):

```bash
python pi_uploader.py --no-preview --speak --audio-device plughw:CARD=Device --follow-pan
```

**ESP32**: put Wi-Fi in `config.py`. It must be a 2.4 GHz WPA2 network; eduroam does not work. Then:

```bash
./flash.sh --monitor
```

**Mac**: double-click **`mac gui/ASL 监视器.app`**, or:

```bash
python monitor_gui.py http://34.74.231.112:5000
```

**No camera?** Replay a recorded sentence (from `gcp assets/`), or send words directly:

```bash
python simulate_pi.py --server http://34.74.231.112:5000 samples/demo_sentence.npz
```

```bash
curl -X POST http://34.74.231.112:5000/home/words -H 'Content-Type: application/json' -d '{"text": "yesterday pizza"}'
```

**Tests** (offline, from `gcp assets/`):

```bash
python test_server.py && python test_home.py && python test_translate.py
```

### Credits

- Word model: [Kaggle ISLR 1st place](https://huggingface.co/sign/kaggle-asl-signs-1st-place) (MIT).
- Vocabulary and demonstration videos: [PopSign ASL v1.0](https://signdata.cc.gatech.edu/view/datasets/popsign_v1_0/), Georgia Tech (CC BY 4.0).
- Keypoints: [MediaPipe Holistic](https://github.com/google-ai-edge/mediapipe).
- Speech: [Piper](https://github.com/OHF-Voice/piper1-gpl), voice `en_US-lessac-medium`.
- Weather and location: [Open-Meteo](https://open-meteo.com), [ip-api.com](https://ip-api.com).

---

## 中文

### 工作原理

![架构：摄像头 → 树莓派 → HTTP POST 上传 JPEG 画面 → GCP 服务器（MediaPipe → 切分 → 机器学习单词模型 → 规则语言模型）→ ESP32 通过 HTTP 轮询取命令 → LED（PWM）和 OLED（I²C）；句子随 HTTP 回复返回树莓派，由 USB 音箱读出；树莓派用舵机（PWM，GPIO18）转动摄像头，让人脸保持在画面中间](docs/architecture.png)

1. **树莓派**只负责拍照、上传。树莓派 4 跑 MediaPipe Holistic 只有 3–4 fps，而低于约 6 fps 准确率会明显下降，所以关键点提取放在云上。加 `--follow-pan` 时，树莓派还会找人脸（OpenCV YuNet），用舵机转动摄像头，让比手语的人保持在画面中间。
2. **服务器**：
   - 提取关键点；
   - 手放下就切出一个手势，它会自己学习"手放下"的位置：站着、坐着、手放在桌上都能切；
   - 用 Kaggle ISLR 第一名的模型识别，250 个词，每次约 10 ms。
3. **句子解码**：把一串手势变成一句英文，见下一节。
4. **输出**：
   - **ESP32** 在家里的路由器后面，所以由它主动轮询服务器。它负责开灯、关灯、调亮、调暗，OLED 字号按句子长短自动选择。问时间、地点、天气时，答案显示在 OLED 上（ip-api.com、Open-Meteo）。
   - **树莓派音箱**每完成一句就读出来（`--speak`）。
   - **Mac 监视器**显示骨骼、前 5 候选和正在拼的句子；比错了可以点 **重置句子**。

### 从手语到英文（不用大模型）

每个手势都带着前 5 个候选词和概率。

1. **句子模板**（`sentences.py`，61 句），包括所有控灯和询问的句子。用加权编辑距离把候选词对齐到每个模板上，所以正确的词只排第二、中间多了一个没把握的手势、或者漏了一个词，都还能匹配到正确的模板。
   - 模拟测试：20% 的手势认错时，96% 的模板句子仍然正确，只有 0.2% 触发了错误的动作。
2. **规则语法**处理其他所有句子：
   - `lexicon.py` 给 250 个词都标了词类和英文词形；
   - 用 Viterbi 从候选词里选出最合理的词序列；
   - `translate.py` 按 ASL → 英文的规则翻译：时间词决定时态，主语省略时默认是"我"，由名词推出动词（食物 → eat，饮料 → drink，TV → watch……），还处理问句、否定、情态词和 if / because / so。

| 手语（ASL 语序） | 英文 |
|---|---|
| LAMP ON | Turn on the light.（开灯） |
| ROOM BLACK | The room is dark.（开灯） |
| OUTSIDE RAIN | Is it raining outside?（OLED 显示天气） |
| YESTERDAY PIZZA | Yesterday I ate pizza. |
| TOMORROW PIZZA | Tomorrow I want to eat pizza. |
| MY/I HUNGRY PIZZA | I am hungry, I want to eat pizza. |
| WHERE MOM | Where is Mom? |
| LIKE ICE-CREAM HATE CARROT | I like ice cream, but I hate carrots. |
| IF RAIN WE STAY HOME | If it rains, we will stay home. |

全部句式（93 个测试例句）见 [gcp assets/README.md](gcp%20assets/README.md)。

一句话在以下情况结束：
- 动作模板已经完整（比完 LAMP ON 立刻开灯）；
- 手放下超过 2.5 秒；
- 已经比了 8 个手势。

### 截图

实时监视，中文界面：

![实时监视（中文界面）](mac%20gui/screenshot.png)

教学模式，中文界面。英文界面的截图见上面的 English 部分：

![教学模式（中文界面）](mac%20gui/teach_mode.png)

切分线和 PopSign 测试模式见上面的表格。OLED 的画面见 [docs/oled_pages.png](docs/oled_pages.png)，这张图是用真实的 `screen.py` 排版代码画出来的。

演示时，在监视器右上角选 **English**，整个界面就切换成英文，下次打开会记住这个选择。

### 各部分

| 文件夹 | 运行在 | 作用 |
|---|---|---|
| [`gcp assets/`](gcp%20assets/README.md) | GCP 虚拟机（Ubuntu，不需要 GPU） | Flask 服务器：关键点、切分、单词模型、句子解码、ESP32 命令队列。接口见 [API.md](gcp%20assets/API.md) |
| [`Raspberry Pi/`](Raspberry%20Pi/README.md) | 树莓派（Windows、macOS 也能跑） | 摄像头上传；加 `--speak` 用 USB 音箱读出句子（Piper TTS）；加 `--follow-pan` 用 GPIO18 上的舵机让人保持在画面中间 |
| [`esp 32/`](esp%2032/README.md) | Adafruit ESP32 Feather V2，MicroPython | GPIO25 上的灯（PWM，4 档），STEMMA QT 接口的 128×64 OLED |
| [`mac gui/`](mac%20gui/README.md) | macOS（PySide6） | 监视器：实时画面、句子条和重置、PopSign 测试、教学模式、中英文切换 |
| [`mac demo/`](mac%20demo/README.md) | macOS | 早期的单机演示：用 Mac 摄像头做字母拼写和单词识别 |

### 快速开始

服务器部署在 `http://34.74.231.112:5000`，systemd 服务名是 `asl-word`。虚拟机重启后外部 IP 会变，到时候要改下面的命令和 `esp 32/config.py`。命令和上面 English 部分的一样：

- **服务器**（新虚拟机）：`cd ~/asl-server && bash setup_vm.sh --service`，详见 [gcp assets/README.md](gcp%20assets/README.md)。
- **树莓派**：`python pi_uploader.py --no-preview --speak --audio-device plughw:CARD=Device --follow-pan`。舵机需要 `pigpiod` 和 YuNet 模型，见 [Raspberry Pi/README.md](Raspberry%20Pi/README.md)。
- **ESP32**：在 `config.py` 里填 Wi-Fi，然后运行 `./flash.sh --monitor`。必须是 2.4 GHz 的 WPA2 网络，eduroam 连不上。
- **Mac**：双击 **`mac gui/ASL 监视器.app`**。
- **没有摄像头时**：在 `gcp assets/` 里运行 `simulate_pi.py` 回放录好的一句话，或者用 `curl` 往 `/home/words` 发单词。
- **测试**（不需要联网，在 `gcp assets/` 里）：`python test_server.py && python test_home.py && python test_translate.py`。

### 致谢

- 单词模型：[Kaggle ISLR 第一名](https://huggingface.co/sign/kaggle-asl-signs-1st-place)（MIT）。
- 词表和示范视频：[PopSign ASL v1.0](https://signdata.cc.gatech.edu/view/datasets/popsign_v1_0/)，Georgia Tech（CC BY 4.0）。
- 关键点：[MediaPipe Holistic](https://github.com/google-ai-edge/mediapipe)。
- 语音：[Piper](https://github.com/OHF-Voice/piper1-gpl)，声音 `en_US-lessac-medium`。
- 天气和位置：[Open-Meteo](https://open-meteo.com)、[ip-api.com](https://ip-api.com)。
