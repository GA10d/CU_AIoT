# ESP32 智能家居端：灯 + OLED

树莓派拍到的手语，经 GCP 服务器识别成单词，再拼成一句话。这句话的结果会出现在 ESP32 上：
- **控灯的句子**（ROOM BLACK、LAMP PLEASE、SLEEP……）：开灯、关灯、调亮或调暗 GPIO25 上的 LED；
- **询问的句子**：TIME、WHERE、OUTSIDE RAIN……先在 OLED 上显示这句话，再显示答案（时间、地点、天气）；
- **其他句子**：在 OLED 上显示翻译好的英文句子，例如 YESTERDAY PIZZA → Yesterday I ate pizza. 字号随句子长短自动变化。

```
树莓派 ──JPEG──> GCP 服务器 ──单词──> 句子匹配 ──命令队列──> ESP32 每 0.5 秒来取一次
                 (MediaPipe + 单词模型)  (sentence_decoder.py)   (GET /home/poll)
```

ESP32 在家里的路由器后面，云上的服务器连不进来。所以和 lab 5 反过来：这次是 **ESP32 主动去服务器取命令**，服务器不用知道它的 IP。

## 接线（Adafruit ESP32 Feather V2）

| 部件 | 接到 | 说明 |
|---|---|---|
| LED（当作家里的灯） | **GPIO25（A1）** → 220 Ω 电阻 → LED 长脚；LED 短脚 → GND | 用 PWM 调亮度，分 4 档 |
| 128×64 OLED（I2C） | STEMMA QT 接口：SDA = GPIO22，SCL = GPIO20 | 接口的电源由 GPIO2（NEOPIXEL_I2C_POWER）控制，程序里会打开。地址 0x3C 或 0x3D，自动识别 |

- 0.96" 的 OLED 一般是 SSD1306 芯片；1.3" 的多半是 SH1106。如果画面错位两个像素或者花屏，就把 `config.py` 里的 `OLED_DRIVER` 改成 `"sh1106"`。
- 没接 OLED 也能跑，灯照样会控制，串口里会提示「OLED not found」。

## 烧录

板子上要先刷好 MicroPython，lab 5 已经刷过了。

```bash
./flash.sh --monitor
```

- 第一次运行时会从 `config.example.py` 生成 `config.py`。
- **Wi-Fi**：在 `config.py` 里填 `WIFI_SSID` 和 `WIFI_PASSWORD`，然后重新运行 `./flash.sh`。留空时沿用 lab 5 留在板子上的 `device_config.py`，那里存的网络是「NiuBi」。只能用要密码的普通 WPA2 网络，比如路由器或手机热点；eduroam、Columbia U Secure 这种要账号登录的网络，ESP32 连不上。`config.py` 不会被提交到 git。
- **服务器地址**：在 `config.py` 的 `SERVER` 里，默认是 `http://34.74.231.112:5000`。VM 的 IP 变了就改这里，然后重新运行 `./flash.sh`。
- 上传的文件：`main.py`、`oled.py`、`screen.py`、`config.py`。lab 5 的文件会留在板子上，但不会再运行，因为启动时只跑 `main.py`。

## 屏幕上显示什么

| 时候 | 显示 |
|---|---|
| 平时 | 「ASL HOME」、灯的开关和亮度条、上一句话、ESP32 的 IP；服务器连不上时最下面显示「Server offline」 |
| 正在比一句话 | 「SIGNING...」、已经认出的词，横线下面是目前翻译出来的句子 |
| 一句话结束 | 标题是手语词，下面是英文句子。字号按长短自动选：`Mom!` 用 3 倍字，`Turn on the light.` 用 2 倍，`Yesterday I ate pizza.` 用 2 倍高的窄字，更长的用 1 倍字；再长就去掉标题，还放不下就慢慢往上滚 |
| 询问的句子 | 先显示句子 3 秒，再显示答案 15 秒：TIME 是会走的时钟、日期和城市；WEATHER 是 YES / NO 和温度、天气；PLACE 是城市和经纬度 |
| 没看懂 | 「?」和认出的词，最后一行是 `Not understood`。只在手势都很没把握时出现，其他情况都会翻译成一句话 |

答案由服务器查好再发过来，ESP32 不用自己调 API：
- **位置**：根据 ESP32 的公网 IP，在 ip-api.com 上查，就是 ESP32 发轮询请求时用的那个地址；
- **天气**：Open-Meteo，不需要 API key；
- **时间**：按位置所在的时区算出来。

## 不比手语也能测试

```bash
curl -X POST http://34.74.231.112:5000/home/words -H 'Content-Type: application/json' -d '{"text": "lamp please"}'
```

```bash
curl -X POST http://34.74.231.112:5000/home/command -H 'Content-Type: application/json' -d '{"lamp": "off"}'
```

```bash
curl http://34.74.231.112:5000/home/state
```

- `/home/words`：输入一句话的单词，比如 `outside rain`、`now time`，流程和真的比手语一样：匹配句子、控灯、显示到屏幕。
- `/home/command`：直接发命令，`{"lamp": "on|off|up|down"}`、`{"text": "Hello"}` 或 `{"intent": "weather:rain_now"}`。
- `/home/state`：ESP32 是否在线、最近一次轮询、正在比的句子、最近识别出的句子。

## 文件

| 文件 | 作用 |
|---|---|
| `main.py` | 连 Wi-Fi、轮询服务器、执行命令、PWM 控灯（带 0.4 秒渐变） |
| `screen.py` | OLED 上的页面：标题栏、自动选字号的句子（换行、滚动）、会走的时钟、空闲画面 |
| `oled.py` | SSD1306 / SH1106 的 I2C 驱动（不需要另外装 `ssd1306.py`） |
| `config.example.py` | 设置：Wi-Fi、服务器地址、引脚、OLED 型号 |
| `flash.sh` | 用 mpremote 上传并重启 |
