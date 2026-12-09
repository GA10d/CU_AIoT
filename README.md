# ASL Smart Home · ASL 手语智能家居

**Demo video · 演示视频 (3:20)**: [▶ Watch on YouTube · 在 YouTube 观看](https://youtu.be/lUH5qgwO8WE)

[![Demo video cover: Leo, an illustrated character, signs beside a lit lamp. Title: ASL Smart Home, a home that understands sign language](final%20project/docs/demo_cover.jpg)](https://youtu.be/lUH5qgwO8WE)

**[English](#english) · [中文](#中文)**

Sign a sentence in American Sign Language to a Raspberry Pi camera. A cloud server recognises each sign, turns the signs into a natural English sentence, and acts on it:
- an ESP32 switches a lamp and shows the sentence on an OLED;
- the Pi reads the sentence aloud;
- a Mac app shows everything live.

对着树莓派的摄像头比一句美国手语。云端服务器认出每个手势，把它们连成一句通顺的英文，然后执行：
- ESP32 控制台灯，并在 OLED 上显示这句话；
- 树莓派把这句话读出来；
- Mac 上的监视器实时显示整个过程。

![Mac monitor, English UI: signing THANK-YOU BATH YES, the server's sentence so far is "Thank you! I want to take a bath."](final%20project/docs/gui_live_en.png)

---

## English

### Demo video

[Watch on YouTube](https://youtu.be/lUH5qgwO8WE) (3:20, English narration and subtitles). A copy is in [docs/demo.mp4](final%20project/docs/demo.mp4); the times below link to that point in the YouTube video. It opens and closes with the story of Leo, a fictional character who was born deaf. In the demos, the live view and the Mac monitor are shown side by side.

| Time | Part |
|---|---|
| [0:00](https://youtu.be/lUH5qgwO8WE?t=0) | Leo's story, and how few hearing people use sign language |
| [0:41](https://youtu.be/lUH5qgwO8WE?t=41) | System architecture |
| [1:16](https://youtu.be/lUH5qgwO8WE?t=76) | Camera tracking with the pan servo |
| [1:26](https://youtu.be/lUH5qgwO8WE?t=86) | How to read the monitor |
| [1:38](https://youtu.be/lUH5qgwO8WE?t=98) | Controlling the light: LAMP PLEASE, then SLEEP |
| [1:58](https://youtu.be/lUH5qgwO8WE?t=118) | Asking about the weather, the location ([2:10](https://youtu.be/lUH5qgwO8WE?t=130)) and the time ([2:18](https://youtu.be/lUH5qgwO8WE?t=138)) |
| [2:26](https://youtu.be/lUH5qgwO8WE?t=146) | Signs to natural English: LIKE SNACK → I like snacks. |
| [2:38](https://youtu.be/lUH5qgwO8WE?t=158) | Back to Leo: "You are understood." |

Signing and waiting are sped up, and failed first attempts at the location and time questions are cut. The narration is AI-generated (Kokoro).

Figures in the video: 11 million Americans are deaf or have serious difficulty hearing ([American Community Survey 2021, via the National Deaf Center](https://help.nationaldeafcenter.org/article/51-how-many-deaf-people-live-in-the-united-states)). About 3 in 100 hearing adults use sign language (calculated from [Mitchell & Young, 2023](https://academic.oup.com/jdsde/article/28/1/1/6845420)).

### How it works

![Architecture: camera → Raspberry Pi → HTTP POST JPEG frames → GCP server (MediaPipe → segmentation → ML word model → rule-based LM) → HTTP polling commands → ESP32 → LED (PWM) and OLED (I²C); the sentence returns in the HTTP response to the Pi, which speaks it through a USB speaker; the Pi turns a pan servo (PWM, GPIO18) to keep the signer's face centred](final%20project/docs/architecture.png)

1. **Pi**: takes pictures and uploads them; nothing heavy runs on it. A Pi 4 runs MediaPipe Holistic at only 3–4 fps, and accuracy drops sharply below about 6 fps, so keypoint extraction runs in the cloud. With `--follow-pan` it also finds the signer's face (OpenCV YuNet) and turns the camera on a pan servo to keep them in the middle of the frame.
2. **Server** ([details](#inside-the-cloud-server)):
   - extracts keypoints;
   - cuts the stream into signs when the hands go down (it learns where "down" is: standing, sitting, hands on a desk);
   - classifies each sign with the Kaggle ISLR 1st-place model (250 words, about 10 ms).
3. **Sentence decoder**: turns the signs into one English sentence ([details](#from-signs-to-english-no-llm)).
4. **Outputs**:
   - **ESP32** polls the server, because it sits behind a home router: lamp on/off/brighter/dimmer, and OLED pages whose font size fits the sentence. Questions about time, place and weather are answered on the OLED (ip-api.com, Open-Meteo).
   - **Pi speaker** reads each finished sentence aloud (`--speak`).
   - **Mac GUI** shows the skeleton, top-5 candidates, the sentence being built, and a **Reset sentence** button for when a sign went wrong.

### Inside the cloud server

Each uploaded frame passes through four stages: keypoints → segmentation → word model → sentence decoder.

**1. Keypoints** (MediaPipe Holistic, `extractor.py`)

Every frame becomes 543 points: 468 on the face, 33 on the body and 21 on each hand. Parts that are not visible are left empty. This is exactly the layout of the Kaggle training data, so the points go into the word model unchanged.
- Holistic runs in video mode, tracking from one frame to the next, with one instance per camera. It takes about 55 ms a frame on the VM, so a 15 fps stream uses less than one CPU core.
- Why not on the Pi: the Pi manages only 3–4 fps. On 60 WLASL clips, top-1 accuracy was 83 % at 5.8 fps but 65 % at 3.6 fps.
- Frames are 640 px wide (at 320 px the hands are too small) and must not be mirrored, or the left and right hands swap.

**2. Segmentation** (`segmentation.py`)

The word model recognises one sign at a time, so the continuous stream has to be cut into single signs. Between signs, people lower their hands. The server tracks the height of the higher wrist, where 0 is the hips and 1 is the shoulders.
- A sign starts when the wrist rises above 0.35 and ends when it drops below 0.25. Two thresholds stop jitter from switching it on and off.
- It learns where the hands rest. If both hands stay still and low for 0.8 s, that height becomes the rest level and the thresholds move up with it. So standing, hands in the lap and hands on a desk all work. Wrists out of the frame also count as resting.
- Movements shorter than 0.35 s are ignored, gaps shorter than 0.25 s are merged, and 0.12 s of context is kept on each side.
- Each sign is resampled to 30 fps, the frame rate the model was trained on.
- It decides frame by frame without waiting for later frames, so it works live.

**3. Word model** (`word_model.py`)

We did not train this model. It is the 1st-place model of Google's Kaggle Isolated Sign Language Recognition competition (MIT license) and knows 250 everyday words.
- Input: the raw keypoints of one sign. The preprocessing is built into the model.
- It runs as TensorFlow Lite on the CPU in about 10 ms.
- The server keeps the **top five words with their probabilities**, not just the best one. The sentence decoder needs them.
- Limits: single signs only, 250 words, no fingerspelling, and no grammar from facial expressions. Look-alike signs get confused, e.g. SLEEP / SLEEPY / NAP.

**4. Sentence decoder**: rule-based, no LLM. See the next section.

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

The full list of patterns (93 tested examples) is in [gcp assets/README.md](final%20project/gcp%20assets/README.md).

A sentence ends when:
- an action template is complete (LAMP ON switches the lamp at once);
- the hands stay down for 2.5 s (6 s if the signs so far only start an action sentence, e.g. LAMP waiting for PLEASE);
- or it reaches 8 signs.

#### How the top-5 candidates are scored

A word costs −ln P, where P is its probability among the sign's top five. A word outside the top five counts as P = 0.005. Adding the costs is the same as multiplying the probabilities.

| P of the word | 0.9 | 0.3 | 0.05 | not in top 5 |
|---|---|---|---|---|
| Cost | 0.11 | 1.20 | 3.0 | 5.3 |

So a word ranked 2nd or 3rd is only somewhat more expensive than the 1st, and a word outside the top five is very expensive.
- **An extra sign** costs 1 + 4 × P(its top word) to skip. It is cheap when the model was unsure and expensive when it was sure, because then the sign was meant.
- **A template word that was not signed** costs 3.
- **Accepted** when the mean cost per word is at most 1.4, roughly a mean probability of 0.25. A one-word sentence needs at most 0.7, i.e. P ≥ 0.5.

**The templates work as a prior.** The decoder does not pick the best word for each sign separately; it picks the best sentence from the list. For example (illustrative probabilities), LAMP is recognised at 0.7, and the next sign as THANK-YOU 0.40, PLEASE 0.30:
- LAMP THANK-YOU has the higher word probability (0.7 × 0.40 = 0.28 against 0.21), but it is not a template, so it is never a candidate.
- LAMP PLEASE costs 0.36 + 1.20 = 1.56, a mean of 0.78, so it is accepted and the lamp turns on.

Only when no template is good enough does the grammar layer run. There the prior is softer: word-order rules, e.g. OWIE after a body part, a drink after DRINK.

The top five are also used to:
- pool look-alike signs: SLEEP / SLEEPY / NAP count together (the model often splits one SLEEP into 37 % / 29 % / 18 %);
- drop noise: a sign whose top word is below 5 % is the hands passing through the frame, and is skipped almost for free.

### Screenshots

**Live view.** When a sentence is finished, the bar under the subtitles shows it next to the signs it came from. The dot shows whether the ESP32 is online.

![Live view after a sentence: "Thank you! I don't want to take a bath. Thank you!"](final%20project/docs/gui_sentence_en.png)

**Teaching mode.** The 61 example sentences, each word demonstrated by a PopSign clip with the server's skeleton. Your own signing from the Pi is checked against the current word.

![Teaching mode, English UI: LAMP PLEASE → "Light, please." 💡 Light on](final%20project/docs/gui_teach_en.png)

**ESP32 OLED (128×64).** The font is chosen to fit the sentence without splitting words: 2× for short sentences, tall 1×2, then 1×. Longer ones drop the title and scroll. Rendered with the real `screen.py` layout code.

![OLED pages: "Where is Mom?", "Turn on the light.", "Yesterday I ate pizza.", ...](final%20project/docs/oled_pages.png)

The monitor also has a Chinese UI (switch at the top right). These screenshots are from the Chinese UI:

| Segmentation lines (hands on a desk) | PopSign test mode |
|---|---|
| ![Segmentation](final%20project/mac%20gui/segmenter.png) | ![PopSign test](final%20project/mac%20gui/test_mode.png) |

### Components

| Folder | Runs on | What it does |
|---|---|---|
| [`gcp assets/`](final%20project/gcp%20assets/README.md) | GCP VM (Ubuntu, no GPU) | Flask server: keypoints, segmentation, word model, sentence decoder, ESP32 command queue. API in [API.md](final%20project/gcp%20assets/API.md) |
| [`Raspberry Pi/`](final%20project/Raspberry%20Pi/README.md) | Raspberry Pi (also Windows, macOS) | Camera uploader; `--speak` reads sentences through a USB speaker with Piper TTS; `--follow-pan` keeps the signer centred with a pan servo on GPIO18 |
| [`esp 32/`](final%20project/esp%2032/README.md) | Adafruit ESP32 Feather V2, MicroPython | Lamp on GPIO25 (PWM, 4 levels), 128×64 OLED over STEMMA QT |
| [`mac gui/`](final%20project/mac%20gui/README.md) | macOS (PySide6) | Monitor: live view, sentence bar and reset, PopSign test mode, teaching mode, Chinese / English |
| [`mac demo/`](final%20project/mac%20demo/README.md) | macOS | Earlier stand-alone demo: Mac camera, fingerspelling and word recognition |

### Quick start

The server is deployed at `http://34.74.231.112:5000` (systemd service `asl-word`). The VM's external IP changes when it restarts, so update it in the commands below and in `esp 32/config.py`.

**Server** (new VM; see [gcp assets/README.md](final%20project/gcp%20assets/README.md)):

```bash
cd ~/asl-server && bash setup_vm.sh --service
```

**Raspberry Pi** (camera, speaker and pan servo; the servo needs `pigpiod` and the YuNet model, see [Raspberry Pi/README.md](final%20project/Raspberry%20Pi/README.md)):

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

### 演示视频

[在 YouTube 观看](https://youtu.be/lUH5qgwO8WE)（3 分 20 秒，英文旁白和字幕）。[docs/demo.mp4](final%20project/docs/demo.mp4) 是同一个视频的副本；下面表格里的时间可以点击，直接跳到 YouTube 视频的那个位置。开头和结尾讲 Leo 的故事，他是一个虚构人物，生来失聪。演示部分实拍画面和 Mac 监视器同屏对照。

| 时间 | 内容 |
|---|---|
| [0:00](https://youtu.be/lUH5qgwO8WE?t=0) | Leo 的故事，以及会手语的听人有多少 |
| [0:41](https://youtu.be/lUH5qgwO8WE?t=41) | 系统架构 |
| [1:16](https://youtu.be/lUH5qgwO8WE?t=76) | 舵机云台追踪 |
| [1:26](https://youtu.be/lUH5qgwO8WE?t=86) | 怎么看监视器界面 |
| [1:38](https://youtu.be/lUH5qgwO8WE?t=98) | 控制灯：LAMP PLEASE 开灯，SLEEP 关灯 |
| [1:58](https://youtu.be/lUH5qgwO8WE?t=118) | 问天气、地点（[2:10](https://youtu.be/lUH5qgwO8WE?t=130)）、时间（[2:18](https://youtu.be/lUH5qgwO8WE?t=138)） |
| [2:26](https://youtu.be/lUH5qgwO8WE?t=146) | 手语翻译成自然英文：LIKE SNACK → I like snacks. |
| [2:38](https://youtu.be/lUH5qgwO8WE?t=158) | 回到 Leo："You are understood." |

比手语和等待的部分加了速，问地点和问时间时失败的第一次尝试剪掉了。旁白是 AI 配音（Kokoro）。

视频里的数据：1100 万美国人失聪或有严重听力困难（[美国社区调查 2021，National Deaf Center 引用](https://help.nationaldeafcenter.org/article/51-how-many-deaf-people-live-in-the-united-states)）。每 100 个听力正常的成年人里约有 3 个使用手语（根据 [Mitchell & Young, 2023](https://academic.oup.com/jdsde/article/28/1/1/6845420) 计算）。

### 工作原理

![架构：摄像头 → 树莓派 → HTTP POST 上传 JPEG 画面 → GCP 服务器（MediaPipe → 切分 → 机器学习单词模型 → 规则语言模型）→ ESP32 通过 HTTP 轮询取命令 → LED（PWM）和 OLED（I²C）；句子随 HTTP 回复返回树莓派，由 USB 音箱读出；树莓派用舵机（PWM，GPIO18）转动摄像头，让人脸保持在画面中间](final%20project/docs/architecture.png)

1. **树莓派**只负责拍照、上传。树莓派 4 跑 MediaPipe Holistic 只有 3–4 fps，而低于约 6 fps 准确率会明显下降，所以关键点提取放在云上。加 `--follow-pan` 时，树莓派还会找人脸（OpenCV YuNet），用舵机转动摄像头，让比手语的人保持在画面中间。
2. **服务器**（[详细说明](#云端的四个部分)）：
   - 提取关键点；
   - 手放下就切出一个手势，它会自己学习"手放下"的位置：站着、坐着、手放在桌上都能切；
   - 用 Kaggle ISLR 第一名的模型识别，250 个词，每次约 10 ms。
3. **句子解码**：把一串手势变成一句英文（[详细说明](#从手语到英文不用大模型)）。
4. **输出**：
   - **ESP32** 在家里的路由器后面，所以由它主动轮询服务器。它负责开灯、关灯、调亮、调暗，OLED 字号按句子长短自动选择。问时间、地点、天气时，答案显示在 OLED 上（ip-api.com、Open-Meteo）。
   - **树莓派音箱**每完成一句就读出来（`--speak`）。
   - **Mac 监视器**显示骨骼、前 5 候选和正在拼的句子；比错了可以点 **重置句子**。

### 云端的四个部分

每一帧上传的画面依次经过四步：关键点 → 切分 → 单词模型 → 句子解码。

**1. 关键点**（MediaPipe Holistic，`extractor.py`）

每一帧变成 543 个点：脸上 468 个，身体 33 个，每只手 21 个。看不到的部分留空。这和 Kaggle 训练数据的格式完全一致，所以可以直接输入单词模型，不用转换。
- Holistic 用视频模式运行，在前后帧之间跟踪，每个摄像头一个实例。虚拟机上每帧约 55 ms，15 fps 的一路画面用不满一个 CPU 核。
- 为什么不在树莓派上跑：树莓派只有 3–4 fps。在 60 段 WLASL 视频上，5.8 fps 时首选正确率 83%，3.6 fps 时只有 65%。
- 画面宽 640 px（320 px 时手太小），而且不能镜像，否则左右手会对调。

**2. 切分**（`segmentation.py`）

单词模型一次只认一个手势，所以要把连续的画面切成一个个手势。两个手势之间，人会把手放下。服务器跟踪较高那只手腕的高度：0 是髋部，1 是肩膀。
- 手腕升过 0.35 开始一个手势，降到 0.25 以下结束。用两个阈值，抖动就不会让它反复开关。
- 它会学习手放在哪里：两只手在低处静止 0.8 秒，这个高度就成为休息位置，阈值跟着上移。所以站着、手放腿上、手放桌上都能切。手腕出了画面也算放下。
- 短于 0.35 秒的动作忽略，间隔短于 0.25 秒的两段合并，每段前后各多留 0.12 秒。
- 每个手势重采样到 30 fps，和模型训练时一致。
- 每来一帧就判断一次，不需要等后面的帧，所以能实时运行。

**3. 单词模型**（`word_model.py`）

这个模型不是我们训练的，它是 Google 的 Kaggle 孤立手语识别比赛第一名的模型（MIT 许可），认识 250 个日常词汇。
- 输入：一个手势的原始关键点，预处理已经内置在模型里。
- 用 TensorFlow Lite 在 CPU 上运行，每次约 10 ms。
- 服务器保留**前 5 个候选词和它们的概率**，而不只是第一名，下一步的句子解码要用到。
- 局限：只认单个手势，只有 250 个词，不支持字母拼写，也不看面部表情表达的语法。长得像的手势会混淆，例如 SLEEP / SLEEPY / NAP。

**4. 句子解码**：基于规则，不用大模型，见下一节。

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

全部句式（93 个测试例句）见 [gcp assets/README.md](final%20project/gcp%20assets/README.md)。

一句话在以下情况结束：
- 动作模板已经完整（比完 LAMP ON 立刻开灯）；
- 手放下超过 2.5 秒（如果已经比的词只是动作句的开头，比如 LAMP 后面还要接 PLEASE，就等 6 秒）；
- 已经比了 8 个手势。

#### 前 5 个候选怎么打分

一个词的代价是 −ln P，P 是它在这个手势前 5 个候选里的概率。不在前 5 里的词按 P = 0.005 算。代价相加，就等于概率相乘。

| 这个词的概率 P | 0.9 | 0.3 | 0.05 | 不在前 5 |
|---|---|---|---|---|
| 代价 | 0.11 | 1.20 | 3.0 | 5.3 |

所以排第 2、第 3 的词只比第 1 贵一点，不在前 5 里的词就非常贵。
- **多出来的手势**：跳过它的代价是 1 + 4 × P(它的首选)。模型没把握时跳过很便宜；模型很有把握时跳过很贵，因为那是故意比的。
- **模板里有、但没比的词**：代价 3。
- **接受条件**：平均每个词的代价不超过 1.4，大约相当于平均概率 0.25。只有一个词的句子要求不超过 0.7，也就是 P ≥ 0.5。

**模板就是先验。** 解码器不是给每个手势各选一个最可能的词，而是在模板里选最可能的那一句。例如（概率是举例）：LAMP 的概率是 0.7，下一个手势认成 THANK-YOU 0.40、PLEASE 0.30：
- LAMP THANK-YOU 的单词概率更高（0.7 × 0.40 = 0.28，对比 0.21），但它不是模板，所以根本不是候选。
- LAMP PLEASE 的代价是 0.36 + 1.20 = 1.56，平均 0.78，通过门槛，灯打开。

只有所有模板都不够好时，才交给规则语法。那里的先验比较"软"，是词序规则，例如身体部位后面接 OWIE、DRINK 后面接饮料。

前 5 个候选还用来：
- 合并长得像的手势：SLEEP / SLEEPY / NAP 的概率加在一起算（模型常把一个 SLEEP 拆成 37% / 29% / 18%）；
- 去掉噪声：首选概率低于 5% 的手势，是两个手势之间手划过画面，几乎免费跳过。

### 截图

实时监视，中文界面：

![实时监视（中文界面）](final%20project/mac%20gui/screenshot.png)

教学模式，中文界面。英文界面的截图见上面的 English 部分：

![教学模式（中文界面）](final%20project/mac%20gui/teach_mode.png)

切分线和 PopSign 测试模式见上面的表格。OLED 的画面见 [docs/oled_pages.png](final%20project/docs/oled_pages.png)，这张图是用真实的 `screen.py` 排版代码画出来的。

演示时，在监视器右上角选 **English**，整个界面就切换成英文，下次打开会记住这个选择。

### 各部分

| 文件夹 | 运行在 | 作用 |
|---|---|---|
| [`gcp assets/`](final%20project/gcp%20assets/README.md) | GCP 虚拟机（Ubuntu，不需要 GPU） | Flask 服务器：关键点、切分、单词模型、句子解码、ESP32 命令队列。接口见 [API.md](final%20project/gcp%20assets/API.md) |
| [`Raspberry Pi/`](final%20project/Raspberry%20Pi/README.md) | 树莓派（Windows、macOS 也能跑） | 摄像头上传；加 `--speak` 用 USB 音箱读出句子（Piper TTS）；加 `--follow-pan` 用 GPIO18 上的舵机让人保持在画面中间 |
| [`esp 32/`](final%20project/esp%2032/README.md) | Adafruit ESP32 Feather V2，MicroPython | GPIO25 上的灯（PWM，4 档），STEMMA QT 接口的 128×64 OLED |
| [`mac gui/`](final%20project/mac%20gui/README.md) | macOS（PySide6） | 监视器：实时画面、句子条和重置、PopSign 测试、教学模式、中英文切换 |
| [`mac demo/`](final%20project/mac%20demo/README.md) | macOS | 早期的单机演示：用 Mac 摄像头做字母拼写和单词识别 |

### 快速开始

服务器部署在 `http://34.74.231.112:5000`，systemd 服务名是 `asl-word`。虚拟机重启后外部 IP 会变，到时候要改下面的命令和 `esp 32/config.py`。命令和上面 English 部分的一样：

- **服务器**（新虚拟机）：`cd ~/asl-server && bash setup_vm.sh --service`，详见 [gcp assets/README.md](final%20project/gcp%20assets/README.md)。
- **树莓派**：`python pi_uploader.py --no-preview --speak --audio-device plughw:CARD=Device --follow-pan`。舵机需要 `pigpiod` 和 YuNet 模型，见 [Raspberry Pi/README.md](final%20project/Raspberry%20Pi/README.md)。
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
