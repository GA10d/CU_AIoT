# ASL 单词识别服务器（部署到 GCP）

整体分工：

```
树莓派：摄像头 → 640 px JPEG，15 fps ──HTTP /stream_frames──┐     （默认：云端提取）
   或：摄像头 → MediaPipe Holistic → 关键点 ──HTTP /stream──┤     （本地提取）
                                                           ▼
GCP 虚拟机：[MediaPipe Holistic] → 切分手势 → 单词模型（TFLite，250 词）→ 结果
                                                           │
Mac：../mac gui/monitor_gui.py ◀── 监视接口：实时显示骨骼和识别结果
                                                           │
                             单词 → 句子匹配（sentence_decoder.py）→ 命令队列
                                                           │
ESP32：../esp 32 ◀── 每 0.5 秒轮询 /home/poll：控灯（GPIO25）、OLED 显示句子和时间/地点/天气
```

### 从单词到句子（智能家居）

服务器把每个设备连续认出的单词变成一句英文，不用大模型，分两层：

1. **句子模板**（`sentences.py`，61 句，和 Mac 教学模式一致，测试会检查两边相同）：会触发动作的句子（开 / 关 / 调亮 / 调暗灯，问时间、地点、天气），加上一些常用语。
   - 每个手势都带着前 5 个候选和概率，服务器用加权编辑距离把它们对齐到每个模板上：
     - 候选里有这个词：代价 −ln P；
     - 多出来一个手势：代价 1 + 4·P(首选)。没把握的手势跳过很便宜，认得很清楚的手势就当作是故意比的；
     - 漏掉一个词：代价固定。
   - 所以一个词只排在第二候选、中间多了一个没把握的手势、长句子漏了一个词，都还能找到正确的模板。
   - 模拟测试：20% 的词被认错、正确答案排在第 2、3 候选时，96% 的模板句子仍然正确，0.2% 触发了错的动作。

2. **语法翻译**（`lexicon.py` + `translate.py`）：不在模板里的句子。
   - `lexicon.py` 给 250 个词全部标了词类：人、动物、食物、饮料、玩具、书 / 电视、交通工具、衣服、身体、地点、时间词、动词、形容词、疑问词、否定词、情态词等，还写了英文的复数、过去式、-ing 形式。
   - 先在每个手势的前 5 个候选里，用 Viterbi 选出最可能的词序列：候选概率，加上词序合不合理（例如 DRINK 后面接饮料、HEAD 后面接 OWIE 更合理）。
   - 再按 ASL 的语法规则翻成英文：
     - 时间词定时态；
     - 主语省略时默认是"我"；
     - 没有动词时由名词推出动词（词表里没有 EAT：食物就是"吃"，饮料是"喝"，衣服是"穿"，玩具是"玩"）；
     - 疑问词、否定、情态词、if / because 从句都有规则。
   - 例子：
     - YESTERDAY PIZZA → Yesterday I ate pizza.
     - TOMORROW PIZZA → Tomorrow I want to eat pizza.
     - DOG HUNGRY → The dog is hungry.
     - WHERE MOM → Where is Mom?
   - 能翻译的句式见下面一节。

- **一句话什么时候结束**：
  - 多个词的动作模板一旦完整、并且不可能再接成更长的模板，立即结束。例如 LAMP ON 马上开灯；MORNING 要等，因为后面可能接 SUN。
  - 手放下停 2.5 秒，结束这句话（`SENTENCE_GAP` 环境变量可以改）。普通句子都靠这个结束，所以能一直比下去：MY/I HUNGRY PIZZA → I am hungry, I want to eat pizza.
  - 例外：如果已经比的词只是某个动作句的开头，自己又凑不成一句话（比如只比了 LAMP，后面应该接 PLEASE 或 ON），就等 6 秒（`SENTENCE_PREFIX_GAP`）。这样两个词之间放下手歇一下，也不会被拆成两句。
  - 长得几乎一样的手势会合并概率：SLEEP / SLEEPY / NAP（模型常把一个 SLEEP 拆成 37% / 29% / 18%），合起来够 50% 就当作 SLEEP（`sentence_decoder.py` 的 `POOLS`）。
  - 最高概率不到 5% 的手势当作噪声（两个手势之间手划过画面），匹配时几乎免费跳过；整句都是噪声就直接丢掉，OLED 不再显示 Not understood。
  - 动作模板完成后又比了接不上的手势：前一句先结束，例如 NOW TIME | LAMP CLOSE。
  - 普通句子后面紧接着一个动作模板，两句分开处理，例如 DOG HUNGRY | LAMP ON。
  - 最多 8 个手势一句。
- **结果送到哪里**：
  - 控灯的句子：命令发给 ESP32 控灯；
  - 时间 / 地点 / 天气：服务器根据 ESP32 的公网 IP 查好答案（ip-api.com、Open-Meteo，都不需要 key），再发给 ESP32 显示在 OLED 上；
  - 其他句子：在 OLED 上显示英文句子。字号由 ESP32 根据句子长短自动选择。
  - 比手语的过程中，OLED 上会显示已经认出的词，以及目前翻译出来的句子。
- **哪些设备不参与**：Mac 测试模式和教学模式的示范视频（设备名 `mac-test`、`mac-teach`）不会触发句子匹配。
- 接口说明见 [API.md](API.md) 第 6 节；ESP32 的代码和接线见 `../esp 32/README.md`。

### 能翻译的句式（`test_translate.py` 里有 93 个例子）

| 句式 | 手语（ASL 词序） | 英文 |
|---|---|---|
| 时间 + 东西（隐含动词） | YESTERDAY PIZZA / TOMORROW PIZZA / PIZZA | Yesterday I ate pizza. / Tomorrow I want to eat pizza. / I want to eat pizza. |
| 隐含动词：吃 / 喝 / 玩 / 读 / 看 / 听 / 坐 / 穿 / 去 / 洗 | MILK, BALLOON, BOOK, TV, RADIO, CAR, JACKET, STORE, BATH, POTTY | I want to drink milk. / … play with … / read … / watch TV / listen to the radio / ride in the car / wear my jacket / go to the store / take a bath / go to the bathroom |
| 时间 + 动词 | YESTERDAY GO STORE / TOMORROW WE GO STORE / NOW SLEEP | Yesterday I went to the store. / Tomorrow we want to go to the store. / I am sleeping now. |
| 主语 + 动词 + 宾语 | MOM GIVE ME APPLE / DAD DRINK WATER / HE-SHE LIKE PIZZA | Mom is giving me an apple. / Dad is drinking water. / He/she likes pizza. |
| 情态词 | I CAN JUMP / I NOT CAN JUMP / HAVE-TO CLEAN ROOM / FINISH GO HOME | I can jump. / I can't jump. / I have to clean the room. / I already went home. |
| 否定 | NOT LIKE CARROT / NO NOT LIKE / NOT HUNGRY | I don't like carrots. / No, I don't like it. / I am not hungry. |
| 两个动词 | LIKE ICE-CREAM HATE CARROT / YESTERDAY GO STORE SEE ELEPHANT | I like ice cream, but I hate carrots. / Yesterday I went to the store and I saw an elephant. |
| 形容词（状态、颜色） | MY/I HUNGRY / DOG CUTE / MY DOG SICK / CAT BLACK / TOMORROW I HAPPY | I am hungry. / The dog is cute. / My dog is sick. / The cat is black. / Tomorrow I will be happy. |
| 形容词 + 东西 | MY/I HUNGRY PIZZA / THIRSTY WATER PLEASE | I am hungry, I want to eat pizza. / I am thirsty, I want to drink water, please. |
| 身体疼 | HEAD OWIE / YESTERDAY MY FEET OWIE / SICK HEAD OWIE | My head hurts. / Yesterday my feet hurt. / I am sick, my head hurts. |
| 天气 | YESTERDAY RAIN / TOMORROW SNOW / NOW SUN / CLOUD | Yesterday it rained. / Tomorrow it will snow. / It is sunny now. / It is cloudy. |
| 在哪里 | MOM HOME / BOOK ON TABLE / CAT ON BED | Mom is home. / The book is on the table. / The cat is on the bed. |
| 是非问句（YOU 开头或结尾） | YOU LIKE PIZZA / LIKE PIZZA YOU / YOU GO OUTSIDE / YESTERDAY YOU GO OUTSIDE | Do you like pizza? / Do you like pizza? / Do you want to go outside? / Did you go outside yesterday? |
| 疑问词 | DOG WHERE / WHERE MY SHOE / YESTERDAY WHERE GO / WHO CRY / THAT WHO / WHY YOU SAD | Where is the dog? / Where is my shoe? / Where did you go yesterday? / Who is crying? / Who is that? / Why are you sad? |
| if / because / so | IF RAIN WE STAY HOME / SAD BECAUSE DOG SICK / YESTERDAY RAIN WE STAY HOME | If it rains, we will stay home. / I am sad because the dog is sick. / Yesterday it rained, so we stayed home. |
| 见到人 | TOMORROW GRANDMA / YESTERDAY GRANDPA | Tomorrow I want to see Grandma. / Yesterday I saw Grandpa. |
| 问候、礼貌 | HELLO GRANDMA / FINE THANK-YOU / BYE LATER / YES PLEASE / WAIT PLEASE | Hello, Grandma! / I am fine. Thank you! / Bye, see you later! / Yes, please. / Please wait. |

规则对没见过的组合也会给出一句话，但不一定通顺，例如 COW HATE BOOK WE → The cow hates the book and us.

- **为什么默认在云端提取关键点**：树莓派 4 跑 Holistic 只有 3–4 fps，而实测低于约 6 fps 准确率会明显下降（60 段 WLASL：5.8 fps 时首选 83%，3.6 fps 时 65%）。虚拟机上每帧约 55 ms，15 fps 一个流用不满一个 CPU 核。
- **给树莓派端的接口说明在 [API.md](API.md)**：关键点格式、各种发送方式和示例代码；上传画面的格式在第 5 节。
- 模型是 Kaggle ISLR 比赛第一名的单词模型（[sign/kaggle-asl-signs-1st-place](https://huggingface.co/sign/kaggle-asl-signs-1st-place)，MIT 许可）。
  - 输入就是原始关键点，预处理已经内置在模型里。
  - 只依赖 numpy、ai-edge-litert 和 Flask，**Linux 上可以直接跑**，不需要 GPU。
  - 单次推理约 10 ms。
- 字母拼写模式没有放进来，因为那个模型只有 Core ML 版本，只能在 Mac 上跑。

## 文件

| 文件 | 作用 |
|---|---|
| `app.py` | Flask 服务：`/predict`、`/segment`、`/stream`、`/stream_frames`、`/monitor/*` |
| `extractor.py` | 云端提取：解码上传的 JPEG，用 MediaPipe Holistic 得到关键点（每个设备一个实例） |
| `word_model.py` | 单词模型推理（TFLite） |
| `segmentation.py` | 按"手放下"自动切分手势（会自己学习手放在哪：站着、坐着手放腿上、手放桌面上都能切），并重采样到 30 fps |
| `landmarks.py` | 关键点布局，检查输入格式 |
| `monitor.py` | 在内存里记录收到的帧和结果，给 Mac 监视器读取 |
| `sentences.py` | 61 个句子模板：手语词、英文句子、中文意思、对应的动作（开 / 关灯、时间、地点、天气） |
| `lexicon.py` | 250 个词的英文词典：词类、复数、过去式、-ing、动词后面的介词 |
| `translate.py` | 规则语法：把一串手语词翻成英文句子（时态、隐含动词、问句、否定……） |
| `sentence_decoder.py` | 把连续认出的单词变成句子：先匹配模板，匹配不上就用 Viterbi 选词再交给 `translate.py`（见上面） |
| `home.py` | 句子 → ESP32 的命令队列（控灯、OLED 页面） |
| `home_info.py` | 查时间、地点、天气，排版成 OLED 上 16 列的文字 |
| `test_home.py` | 句子匹配和 `/home/*` 接口的测试，不需要联网 |
| `test_translate.py` | 翻译规则的测试：93 个例句，以及 5000 个随机词序列不出错 |
| `download_model.py` | 下载模型到 `models/`：单词模型约 11 MB，Holistic 约 14 MB |
| `setup_vm.sh` | 在虚拟机上一键安装、自检，可选安装成系统服务 |
| `test_server.py` | 自检，不需要联网 |
| `client_example.py` | 客户端示例，只依赖 numpy。树莓派端可以直接 import |
| `simulate_pi.py` | 假装自己是树莓派，把样例关键点按真实速度发给服务器。树莓派端还没做好时，可以用它测服务器和监视器 |
| `samples/` | 测试用的关键点样例，见下面 |

`samples/`：
- `hello.npy`、`thankyou.npy`、`dog.npy`：各一个手势，从 WLASL 视频提取。
- `demo_sentence.npz`：`demo.MOV` 前 14.5 秒（30 fps，带时间戳），依次是 THANK YOU、SORRY、YES、NO、GOOD。其中 SORRY 和 GOOD 不在词表里，服务器会分别给出 bath（56%）和 thank you（78%）。

## 部署步骤

### 1. 准备虚拟机

**用个人 Gmail 账号下的 GCP 项目**。columbia.edu 组织下的项目禁止虚拟机使用外网 IP，树莓派会连不上。Lab 6 就是在这上面卡住的。

- **当前部署在 Lab 6 的 `lab6-server` 上**，用 5000 端口。这个端口和 Lab 6 的 Flask 是同一个，所以**两个不能同时运行**。要跑 Lab 6 的话，先 `sudo systemctl stop asl-word`。
- **或者新建一台**：e2-small 就够了，系统选 Ubuntu 24.04（Python 3.12）。Ubuntu 22.04 自带 Python 3.10 也能用，但 ai-edge-litert 已经提示下个版本会停止支持 3.10。

### 2. 开放 5000 端口

`lab6-server` 的防火墙在 Lab 6 时已经放行了 5000，这一步可以跳过。新虚拟机才需要在 Mac 或 Cloud Shell 里运行（没装 gcloud 的话，在控制台「VPC 网络 → 防火墙」里建同样的规则）：

```bash
gcloud compute firewall-rules create allow-asl-5000 --allow=tcp:5000 --source-ranges=0.0.0.0/0 --target-tags=asl-server
```

```bash
gcloud compute instances add-tags <VM 名> --tags=asl-server --zone=<区域>
```

### 3. 上传代码并安装

在 Mac 上 `final project` 目录里运行：

```bash
gcloud compute scp --recurse "gcp assets" <VM 名>:~/asl-server --zone=<区域>
```

也可以把仓库 push 之后在虚拟机上 `git clone`。`models/` 不进 git，安装脚本会自己下载。

然后 SSH 到虚拟机：

```bash
cd ~/asl-server && bash setup_vm.sh --service
```

脚本会做这些事：
1. 建立 venv 并安装依赖；
2. 下载模型；
3. 运行 `test_server.py` 自检，全部 PASS 才继续；
4. 用 gunicorn 把服务装成 systemd 服务 `asl-word`，开机自动启动，崩溃后自动重启。

Lab 6 那种重启虚拟机后要手动开 screen 的问题，这里没有。

常用命令：

```bash
sudo systemctl status asl-word
```

```bash
journalctl -u asl-word -f
```

```bash
sudo systemctl restart asl-word
```

不想装成服务的话，跑 `bash setup_vm.sh`（不加 `--service`），之后手动运行 `source venv/bin/activate && python app.py`。

### 4. 在 Mac 上测试

```bash
curl http://<VM IP>:5000/health
```

```bash
python simulate_pi.py --server http://<VM IP>:5000
```

```bash
python simulate_pi.py --server http://<VM IP>:5000 --mode predict
```

同时打开 `../mac gui/monitor_gui.py`，就能看到骨骼和识别结果。

**外网 IP 会变**：虚拟机停机再启动后，临时 IP 会换。可以把它升级成静态 IP：

```bash
gcloud compute addresses create asl-ip --addresses=<当前 IP> --region=<地区>
```

## 本地运行

```bash
pip install -r requirements.txt
```

```bash
python download_model.py && python test_server.py
```

在 Mac 上，5000 端口被系统的「隔空播放接收器」占用了，所以本地要换一个端口：

```bash
PORT=5050 python app.py
```

## 注意

- **gunicorn 只能开 1 个进程**（`-w 1 --threads 8`，`setup_vm.sh` 已经这样配置）。实时流的状态和监视数据都存在进程内存里，多进程会互相看不到。模型推理本身有锁，多线程是安全的。
- 监视接口 `/monitor/*` 没有鉴权，知道 IP 的人都能看到关键点。课程演示没问题；如果要长期开着，建议在防火墙规则的 `--source-ranges` 里只放行自己的 IP。
- 已验证的范围：
  - 自检在干净的 Python 3.10 venv 里全部通过，覆盖 `/predict`、`/segment`、`/stream`、监视接口和错误输入；
  - gunicorn 加 HTTP 客户端在本机跑通；
  - Mac 监视器能实时显示 `simulate_pi.py` 发来的流和单次上传。
  - 已部署在 `lab6-server` 上，自检全部通过。从 Mac 经公网按 15 fps、640 px 上传 `demo.MOV`：每帧约 17 KB，往返 100–185 ms，服务器每帧提取约 55 ms；切出 16 个手势，词表内 9 个认对 7 个。
- 云端提取需要额外的系统库：`libgl1 libglib2.0-0 libegl1 libgles2 libportaudio2`（`setup_vm.sh` 会装）。缺 `libEGL` 时 MediaPipe 加载失败，`/health` 的 `frame_upload` 会是 false。
- 云端提取会把摄像头画面传到服务器（服务器只在内存里处理，不保存）。只想上传坐标的话，在设备上用 `--extract local`。
