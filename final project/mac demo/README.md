# ASL Fingerspelling Mac Demo

用 Mac 摄像头录一段 ASL 字母拼写（fingerspelling），经 MediaPipe Holistic 提取关键点，再用开源 CTC 模型解码成文字，显示在 GUI 上。

```
Mac 摄像头 ──> MediaPipe Holistic (543 个关键点/帧) ──> 预处理 ──> CTC 模型 (Core ML) ──> 贪心解码 ──> GUI
```

## 快速开始

```bash
conda create -n asl-demo python=3.12 -y
conda activate asl-demo
pip install -r requirements.txt
python download_models.py      # 下载模型到 models/（约 31 MB）
python app.py                  # 首次启动会编译 Core ML 模型，约 30 秒；之后 <1 秒
```

第一次运行时 macOS 会请求相机权限。权限是给启动程序的终端（Terminal / iTerm / VS Code）的。如果被拒绝，到 **系统设置 → 隐私与安全性 → 相机** 里打开，然后重启终端。

## 使用

1. 按 **空格** 或「开始录制」开始录制，在镜头前拼写一个单词或短语。
2. 再按一次空格，程序停止录制并识别，结果显示在右侧，同时记入历史。
3. 勾选「录制时实时显示识别结果」时，录制过程中大约每 10 帧刷新一次临时结果。
4. 「打开视频文件识别…」可以直接识别已经录好的视频。
5. 勾选「保存录像和关键点」后，视频和关键点 `.npy` 会存到 `recordings/`，可以用来积累自己的测试集。
6. **加速**（1x / 1.5x / 2x / 3x）：识别前按倍数抽帧，把慢速拼写压缩到训练时的节奏。母语者每个字母大约 0.2–0.35 秒；如果你比得慢、出现 `caaat` 这种重复字母，或者结果缺字母，就调高倍速。
   - 每次识别后会显示「各倍速对比」，一次看到 4 种倍速的结果。录完再切换倍速，会直接显示这一段在新倍速下的结果，不用重录。
   - 命令行可以一次对比所有倍速：`python asl_pipeline.py recordings/xxx_landmarks.npy`，也可以传 `.mp4`。
   - 原本就比得快的录像不要开太高倍速：3x 会丢字母。

**拼写建议**（训练数据是用手机前置摄像头录的）：
- 脸和上半身要在画面内。MediaPipe Holistic 需要先检测到人体，只拍手是检测不到手的。
- 光线充足，手不要出画面，按正常速度拼写即可。
- 左右手都可以，程序会自动判断惯用手并做镜像。
- 输出是小写字母、数字和 `@ . - /` 等符号。训练语料是地址、电话号码、网址、人名这类内容。

## 文件

| 文件 | 作用 |
|---|---|
| `app.py` | PySide6 GUI：摄像头预览、关键点叠加、录制、识别结果、历史 |
| `asl_pipeline.py` | 关键点提取、预处理、Core ML 推理、CTC 解码（不依赖 GUI，可以单独复用） |
| `download_models.py` | 从 Hugging Face 下载模型 |
| `tests/test_fixtures.py` | 用模型作者提供的真实比赛样例做端到端校验 |

## 模型说明

- 模型：[Skunk0/openglasses-fingerspelling-ctc](https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc)，Apache-2.0。用 Google ASL Fingerspelling 比赛语料（CC-BY 4.0）训练，CTC 结构，作者报告的 CER 约 20.8%。
- **没有用 Kaggle 第一名（Henkel & Hanley）的模型**：他们的 [仓库](https://github.com/ChristofHenkel/kaggle-asl-fingerspelling-1st-place-solution) 只开源了训练代码，没有发布训练好的权重。如果以后自己训练出 `model.tflite`，可以在 `asl_pipeline.py` 里另写一个模型类替换 `FingerspellingModel`。关键点提取和 GUI 不用改，但第一名模型只取 130 个关键点，输入格式不同。
- 预处理完全按模型参考实现（[OpenGlasses `HolisticWindower.swift`](https://github.com/straff2002/OpenGlasses)）编写：
  1. 关键点顺序为 face 0–467、左手 468–488、pose 489–521、右手 522–542；没检测到的部位填 NaN；整帧都是 NaN 的帧丢弃。
  2. 统计整段的 NaN 数量判断惯用手；如果是左手，就把 x 改成 1−x 并交换左右关键点。
  3. 对 x、y、z 三个通道分别求整段的均值和标准差，做标准化。
  4. 按关键点交错展平为 1629 维，NaN 改为 0，补零到 768 帧并生成 mask。
  5. 输出 (384, 62) 的 CTC logits，按步长 2 取前 ⌈T/2⌉ 行做贪心解码。

## 验证

```bash
python tests/test_fixtures.py
```

测试用两段真实比赛数据（`1747 nfs 205` 和左手样例 `murrieta california`）比对预处理特征、logits 和解码结果，都和参考实现一致。在这台 Mac 上推理一个窗口约 10–20 ms，MediaPipe Holistic 加界面整体约 18 FPS。

## 已知限制

- 模型窗口是 768 帧（按加速后的帧数算）：1x 时约 25 秒，2x 时约 50 秒。超过会自动停止。
- 这是字母拼写模型，不能识别 HELLO、THANK YOU 这类单词手语。
- 识别准确率受光线、背景、拼写速度影响。真实场景下的错误率会比论文和 benchmark 里的数字高。
