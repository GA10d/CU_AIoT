# EECS E4764 Lab 6 – Code

Zhewen Guo, Xianghao Zhang, Jiyang Yin

The UCI HAR dataset, the NormWear repository and checkpoints, and Wi-Fi/API credentials are not included.
Copy `device_config.example.py` / `board_config.example.py` to the real config file and fill in your own values;
set the Gemini key in `task2/task2.py` (`API_KEY`) or the `GEMINI_API_KEY` environment variable (Task 3).

```text
task1/  dataset.py              PyTorch Dataset (UCIHARSignals) + DataLoader, [B, 6, 128]
task2/  testgemini.py           Gemini API connectivity test (Task 2.1)
        task2.py                Prompt formatting, CoT vs. direct inference, accuracy on test samples (Task 2.2 / CP1)
        results/                Saved prompts, raw responses and accuracy summaries
task3/  client.py               PC interface: classify_HAR command -> ESP32 capture -> Gemini -> OLED (CP2)
        esp32/                  ESP32 firmware: ADXL345 50 Hz sampling, Lab 5 command server, OLED display
        tests/                  Offline tests (no hardware / API calls)
task4/  server/app.py           Flask server: POST /upload stores windows in data.jsonl, GET /samples (CP3)
        esp32/                  ESP32 firmware that records a 3x128 window and POSTs it to the cloud server
task5/  setup_vm.sh             GCP VM environment setup (NormWear, CPU PyTorch)
        normwear_utils.py       NormWear loading + embedding helpers, linear head definition
        uci_har.py              UCI HAR loader used on the VM
        zero_shot.py            Task 5.1 zero-shot NormWear inference on the full test set
        linear_probe.py         Task 5.2 embedding extraction + few-shot nn.Linear(768, 6) training
        app.py                  Task 5.3 Flask server: /upload, /samples, /classify (NormWear + linear head)
        esp32/                  ESP32 firmware: A = classify (CP4), C = upload (CP3), B = choose true label
        results/                Accuracy JSONs and the trained linear head (linear_head.pt)
```
