# ASL Recognition Mac Demo

用 Mac 摄像头录一段 ASL 手语，经 MediaPipe Holistic 提取关键点，再用开源模型识别成文字，显示在 GUI 上。有两种模式：

| 模式 | 识别什么 | 模型 |
|---|---|---|
| **字母拼写** | 连续拼写的一串字母、数字，比如 `cat`、`1747 nfs 205` | 开源 CTC 模型（Core ML） |
| **单词** | 一次比一个单词，从 250 个常用词里识别，比如 hello、thank you、water | Kaggle ISLR 比赛第一名的模型（TFLite） |

```
Mac 摄像头 ──> MediaPipe Holistic (543 个关键点/帧) ─┬─> CTC 模型 ──> 贪心解码 ──> 字母串
                                                    └─> ISLR 模型 ──> 250 词分类 ──> 单词 + 前 5 候选
```

## 快速开始

```bash
conda create -n asl-demo python=3.12 -y
conda activate asl-demo
pip install -r requirements.txt
python download_models.py      # 下载模型到 models/（约 42 MB）
python app.py                  # 首次启动会编译 Core ML 模型，约 30 秒；之后 <1 秒
```

第一次运行时 macOS 会请求相机权限。权限是给启动程序的终端（Terminal / iTerm / VS Code）的。如果被拒绝，到 **系统设置 → 隐私与安全性 → 相机** 里打开，然后重启终端。

## 使用

1. 在右上角选择模式：「字母拼写」或「单词」。
2. 按 **空格** 或「开始录制」开始，在镜头前比手语；再按一次空格，程序停止录制并识别，结果显示在右侧，同时记入历史。
3. 勾选「录制时实时显示识别结果」时，录制过程中大约每 10 帧刷新一次临时结果。
4. 勾选「保存录像和关键点」后，视频和关键点 `.npy` 会存到 `recordings/`，可以用来积累自己的测试集。

### 识别视频文件

点「打开视频…」选一个视频。程序会先把整段视频的关键点提取一遍，界面显示进度（1 分钟的视频大约要十几秒到半分钟）。完成后，左边变成播放器：

| 操作 | 按键 / 按钮 |
|---|---|
| 播放 / 暂停 | **P** 或「▶ 播放」按钮 |
| 调整进度 | 拖动进度条；**← / →** 后退 / 前进 1 秒；**, / .** 后退 / 前进 1 帧 |
| 识别某一段 | **空格**标记起点，播放或拖到终点后再按**空格**，就识别这一段（按当前模式） |
| 识别整段 | 「识别整段视频」 |
| 回到摄像头 | 「返回摄像头」 |

- 标记片段时可以边播放边标记，也可以暂停后拖动进度条来标记。播放时还会实时显示这一段当前的识别结果。如果标记过程中视频播到结尾，会自动以结尾作为终点。
- 识别用的是载入时缓存好的关键点，和播放速度、是否卡顿都无关。
- 打开视频时程序会释放摄像头，回到摄像头时再重新打开。
- 单词模式下，每段只框一个词。

### 自动切分、导出切片、连续识别

切分依据的是**休息姿势**：比划时手举起来，两个手势之间手放下（大约到腰部）。程序用 pose 关键点计算较高那只手腕的高度（臀部 = 0，肩膀 = 1）：高于 0.35 开始一段，低于 0.25 结束一段；短于 0.35 秒的忽略，间隔小于 0.25 秒的合并，两端各留 0.12 秒余量。具体实现在 `segmentation.py`。

- **自动切分**（播放器下方的按钮）：把整段视频切成一个个手势，逐段识别，结果列在下方，同时汇总显示在右侧。单击列表里的一段就只播放这一段。置信度低于 50% 的段显示为灰色并带 `?`，通常是词表外的手势。
- **导出切片**：把每一段写成单独的 `.mp4`，并生成 `segments.csv`（起止时间、结果、置信度、前 5 候选），保存在 `segments/<视频名>/`。
- **连续识别**（右侧勾选框）：一边播放视频或拍摄，一边自动切分识别；每个词在手放下后约 0.2 秒出现在视频下方的字幕条里。摄像头模式下勾选后就不用再按空格。
- 识别前会把视频统一重采样到 30 fps，和训练数据一致，60 fps 的手机视频也能正常识别。
- iPhone 的 `.MOV` 是可变帧率的。OpenCV 在这类视频里按帧号跳转不准（实测会偏差多达 2 秒），所以播放器跳转后会读回解码帧的时间戳来确定准确位置，导出切片则顺序读一遍视频，保证帧级准确。

**`demo.MOV` 实测**（一个 ASL 教学视频，屏幕上标着 17 个手势：PLEASE、THANK YOU、SORRY、YES、NO、GOOD、BAD、I/ME、YOU、IT/SHE/HIM、WE/US、THEY/THEM、WHO、WHAT、WHERE、WHEN、WHY）：
- 自动切分出 16 段，和 16 个完整手势一一对应；开头只露出 0.3 秒的 PLEASE 被正确跳过。
- 其中 9 个在词表内，认对 8 个：thank you、yes、no、he/she/it、we/us、who、where、why。BAD 被认成 thank you。
- 7 个词表外的手势（SORRY、GOOD、I/ME、YOU、THEY/THEM、WHAT、WHEN）大多给出低置信度的错误结果。GOOD 被认成 thank you（85%），因为这两个手势在 ASL 里本来就非常像。
- 连续识别和视频同步播放（47.1 秒播完 47.0 秒的视频），字幕在每个手势结束后约 0.2 秒出现。

### 字母拼写模式

- **加速**（1x / 1.5x / 2x / 3x）：识别前按倍数抽帧，把慢速拼写压缩到训练时的节奏。母语者每个字母大约 0.2–0.35 秒；如果你比得慢、出现 `caaat` 这种重复字母，或者结果缺字母，就调高倍速。
  - 每次识别后会显示「各倍速对比」，一次看到 4 种倍速的结果。录完再切换倍速，会直接显示这一段在新倍速下的结果，不用重录。
  - 命令行可以一次对比所有倍速：`python asl_pipeline.py recordings/xxx_landmarks.npy`，也可以传 `.mp4`。
  - 倍速同样作用于视频片段识别。
  - 原本就比得快的录像不要开太高倍速：3x 会丢字母。
- 输出是小写字母、数字和 `@ . - /` 等符号。训练语料是地址、电话号码、网址、人名这类内容。

### 单词模式

- **每次录制只比一个词**：按空格开始，比完这个词再按空格。结果显示最可能的词和前 5 个候选及其概率。
- 只能识别词表里的 250 个词（点「词表」按钮查看）。这是 PopSign 项目面向幼儿的常用词，比如 hello、thank you、please、yes、no、mom、dad、water、milk、dog、cat、happy、sad、where、who。词表外的词会被识别成最像的那个词表内的词。
- 命令行：`python word_model.py xxx.mp4`（也可以传 `recordings/xxx_landmarks.npy`）。
- 同一个词在 ASL 里常有多种比法（地区差异、单手或双手），和训练数据不同的比法容易认错。

**拍摄建议**（两个模型的训练数据都是用手机前置摄像头录的）：
- 脸和上半身要在画面内。MediaPipe Holistic 需要先检测到人体，只拍手是检测不到手的。
- 画面里最好只有一个人，光线充足，手不要出画面。
- 左右手都可以。

## 文件

| 文件 | 作用 |
|---|---|
| `app.py` | PySide6 GUI：模式切换、摄像头预览 / 视频播放器、关键点叠加、录制或片段标记、识别结果、历史 |
| `asl_pipeline.py` | 关键点提取、字母拼写模型（预处理、Core ML 推理、CTC 解码），不依赖 GUI |
| `word_model.py` | 单词模型（TFLite 推理、前 5 候选），不依赖 GUI |
| `segmentation.py` | 自动切分（离线 `segment_signs` 和实时 `OnlineSegmenter`）、重采样到 30 fps |
| `download_models.py` | 从 Hugging Face 下载两个模型 |
| `tests/test_fixtures.py` | 字母拼写：用模型作者提供的真实比赛样例做端到端校验 |
| `tests/test_word_model.py` | 单词：在 WLASL 视频上测准确率 |

## 模型说明

### 字母拼写

- 模型：[Skunk0/openglasses-fingerspelling-ctc](https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc)，Apache-2.0。用 Google ASL Fingerspelling 比赛语料（CC-BY 4.0）训练，CTC 结构，作者报告的 CER 约 20.8%。
- **没有用 Kaggle 拼写比赛第一名（Henkel & Hanley）的模型**：他们的 [仓库](https://github.com/ChristofHenkel/kaggle-asl-fingerspelling-1st-place-solution) 只开源了训练代码，没有发布训练好的权重。
- 预处理完全按模型参考实现（[OpenGlasses `HolisticWindower.swift`](https://github.com/straff2002/OpenGlasses)）编写：
  1. 关键点顺序为 face 0–467、左手 468–488、pose 489–521、右手 522–542；没检测到的部位填 NaN；整帧都是 NaN 的帧丢弃。
  2. 统计整段的 NaN 数量判断惯用手；如果是左手，就把 x 改成 1−x 并交换左右关键点。
  3. 对 x、y、z 三个通道分别求整段的均值和标准差，做标准化。
  4. 按关键点交错展平为 1629 维，NaN 改为 0，补零到 768 帧并生成 mask。
  5. 输出 (384, 62) 的 CTC logits，按步长 2 取前 ⌈T/2⌉ 行做贪心解码。

### 单词

- 模型：Kaggle [Google - Isolated Sign Language Recognition](https://www.kaggle.com/competitions/asl-signs) 比赛第一名（hoyso48）的提交模型，镜像在 [sign/kaggle-asl-signs-1st-place](https://huggingface.co/sign/kaggle-asl-signs-1st-place)，MIT 许可。
- 预处理已经内置在 TFLite 模型里，输入就是原始关键点 `(帧数, 543, 3)`，关键点顺序和上面相同，NaN 照原样传入；输出是 250 个词的 logits，程序再做 softmax。

## 验证

```bash
python tests/test_fixtures.py      # 字母拼写
python tests/test_word_model.py    # 单词（首次运行会从 Hugging Face 下载约 40 MB 的 WLASL 视频）
```

- **字母拼写**：用两段真实比赛数据（`1747 nfs 205` 和左手样例 `murrieta california`）比对预处理特征、logits 和解码结果，都和参考实现一致。推理一个窗口约 10–20 ms。
- **单词**：在 [WLASL](https://huggingface.co/datasets/Voxel51/WLASL) 里取 20 个词、每个词 3 段视频，共 60 段。这些视频的录制者和摄像头都和训练数据不同。结果：第一候选准确率 **83%**，前 5 候选命中率 **95%**；推理约 2–10 ms。错得最多的是 who（被认成 mouth、lips）和 yes（被认成 stay、can）。
- MediaPipe Holistic 加界面整体约 15–30 FPS。

## 已知限制

- 字母拼写：模型窗口是 768 帧（按加速后的帧数算），1x 时约 25 秒，2x 时约 50 秒，超过会自动停止。
- 单词：只认识 250 个词，一段只能识别一个词。连续识别靠"手放下"来切分，如果几个手势之间手不放下，会被当成一段。
- 自动切分假设手势之间会回到休息姿势。手一直举着、只在胸前变换手型的连续手语，切不开。
- 识别准确率受光线、背景、比划速度影响。真实场景下的错误率会比 benchmark 里的数字高。
