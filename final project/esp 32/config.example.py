# Settings for main.py. flash.sh copies this to config.py the first time; config.py is
# git-ignored because it may hold the Wi-Fi password.

# Wi-Fi (WPA2 with a password; eduroam-style logins do not work on the ESP32).
# Leave WIFI_SSID empty to use the network lab 5 saved on the board (device_config.py).
WIFI_SSID = ""
WIFI_PASSWORD = ""
if not WIFI_SSID:
    try:
        from device_config import WIFI_SSID, WIFI_PASSWORD
    except ImportError:
        pass

SERVER = "http://34.74.231.112:5000"   # the GCP ASL server (change when the VM's IP changes)
ESP_ID = "esp32"                       # name shown in GET /home/state
TOKEN = ""                             # only if the server sets HOME_TOKEN
POLL_MS = 500                          # how often to ask the server for commands

LED_PIN = 25                           # the lamp: GPIO25 = A1 on the Feather V2
OLED_DRIVER = "ssd1306"                # 0.96" boards; "sh1106" for most 1.3" boards
OLED_ADDR = None                       # None = find 0x3C / 0x3D automatically
