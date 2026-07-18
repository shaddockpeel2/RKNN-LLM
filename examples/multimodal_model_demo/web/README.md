# Qwen3-VL 局域网 Web Demo

这个 Demo 把现有 RK3588 终端版 Qwen3-VL 图片问答封装为一个局域网网页。模型仍然运行在开发板上，电脑浏览器通过同一个 Wi-Fi 访问，不需要云服务或账号。

## 结构

```text
web/
├── server.py              # Python 3 标准库 HTTP/SSE 网关
├── tools.py               # 模型工具解析和安全音乐执行器
├── asr_service.py         # 独立 Sherpa-Onnx ASR 子进程和控制协议
├── run-web.sh             # 板端启动入口
├── build-web.sh           # worker 构建入口
├── CMakeLists.txt
├── static/
│   ├── index.html
│   ├── app.js
│   └── style.css
└── worker/
    └── qwen3_vl_worker.cpp # 常驻 RKNN + RKLLM 推理进程
```

`worker` 启动时只加载一次视觉模型和语言模型，并向 RKLLM 注册受限的音乐工具。每条网页消息最多带一张图片，图片由 RKNN 编码后传给 RKLLM；模型生成的文本通过 Unix socket 返回给 Python 网关，再以 SSE 流式推送到浏览器。模型只能选择白名单工具，不能执行 Shell 命令。

音乐控制不是写死歌曲列表：Python 每次执行 `play_music` 时动态扫描音乐目录，根据模型提取的歌曲名称匹配当前文件。后续把新的音频文件放进该目录即可，不需要修改代码。

语音输入使用独立的 `ASR/.venv` Python 进程运行 Sherpa-Onnx + RKNN。ASR 使用自己的 `ASR/rknn-runtime/librknnrt.so`，不会和 Qwen3-VL worker 的运行库混用；ASR 子进程是唯一的 ALSA 麦克风采集者。启用唤醒词时它常驻识别“小玉米”，网页按钮只发送模式切换命令，并在手动识别完成后把文本回填到聊天输入框。

## 构建 worker

在仓库根目录或开发机上执行：

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
GCC_COMPILER=aarch64-linux-gnu ./build-web.sh
```

如果直接在 RK3588 板上编译，可以使用板上的编译器前缀：

```bash
GCC_COMPILER=gcc ./build-web.sh
```

构建结果：

```text
web/install/bin/qwen3_vl_worker
web/install/lib/librknnrt.so
web/install/lib/librkllmrt.so
```

已有 `deploy/build-web/` 是旧的 CMake 生成目录，不是本 Demo 的源码，也不要从中复制 worker 文件。

## 启动

默认使用仓库中已有模型路径：

```bash
./run-web.sh
```

如果模型位于开发板其他目录，使用绝对路径：

```bash
./run-web.sh \
  --vision-model /data/models/qwen3-vl_vision_rk3588.rknn \
  --llm-model /data/models/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm \
  --port 8080
```

音乐默认读取仓库根目录的 `music/`，默认使用 `mpv`。可以覆盖目录或播放器：

```bash
./run-web.sh \
  --music-dir /data/music \
  --music-player mpv
```

启用 Type-C 耳机麦克风语音输入：

```bash
./run-web.sh \
  --enable-asr \
  --enable-wake-word \
  --wake-word "小玉米" \
  --wake-command-timeout 5 \
  --wake-sound /home/cat/rknn-llm-main/examples/song/new-message-sound.mp3 \
  --asr-device plughw:3,0
```

ASR 默认使用仓库中的：

```text
ASR/.venv/bin/python
ASR/rknn-runtime/librknnrt.so
ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/
```

USB 耳机重新插拔后，声卡编号可能变化。先执行 `arecord -l`，再把实际设备传给 `--asr-device`；不要把 `librknnrt.so 2.2.0` 覆盖系统运行库。

音乐目录只允许直接位于该目录中的常见音频文件（`ogg`、`mp3`、`wav`、`flac`、`m4a`、`aac`、`opus`）。歌曲名不能携带路径，播放进程由服务统一管理；播放新歌会先停止上一首。

脚本会：

1. 设置 RKNN/RKLLM 动态库路径；
2. 启动常驻 worker；
3. 等待 Unix socket 就绪；
4. 如果传入 `--enable-asr`，启动独立 ASR Python 进程并加载 RKNN 语音模型；
5. 如果同时传入 `--enable-wake-word`，ASR 进入常驻 `WAIT_WAKE` 模式；
6. 启动 Python Web 网关；
7. 打印局域网访问地址。

在同一个 Wi-Fi 的电脑浏览器打开：

```text
http://开发板IP:8080
```

查看开发板 IP：

```bash
hostname -I
# 或
ifconfig
```

停止时在运行窗口按 `Ctrl+C`，脚本会同时停止 Web 网关、ASR 子进程和 worker。

## 接口

- `GET /healthz`：检查 worker 是否在线以及当前是否忙碌，同时返回 ASR 状态。
- `POST /api/chat`：使用 `multipart/form-data`，字段为 `message` 和可选的 `image`；返回 `text/event-stream`。
- `POST /api/reset`：清理当前 RKLLM 上下文。网页刷新或点击“新建对话”时调用。
- `GET /api/asr/status`：查看 ASR 是否启用、模型是否就绪和当前麦克风设备。
- `GET /api/asr/stream`：通过 SSE 推送 `asr_status`、`asr_partial`、`asr_final`、`wake_ack`、`voice_token`、`voice_done`、`voice_error`。
- `POST /api/asr/start` / `POST /api/asr/stop`：开始或停止耳机麦克风监听。

当模型判断用户是在控制音乐时，链路如下：

```text
自然语言 → RKLLM 选择 play_music / stop_music
         → Python 校验工具参数并动态匹配 music/ 文件
         → 固定播放器进程
         → 播放结果作为 role=tool 返回模型
         → 模型生成自然语言确认或说明失败
```

语音输入链路如下，ASR 不参与意图判断；唤醒词和网页按钮共用同一个 ASR 状态机：

```text
Type-C 耳机麦克风
  → 独立 Sherpa-Onnx/RKNN 进程（唯一 ALSA 采集者）
  → WAIT_WAKE：严格匹配“小玉米”
  → CAPTURE_COMMAND：网页显示“正在听指令”，实时展示 asr_partial
  → asr_final → 网页自动加入用户消息并由 Python 服务端直接提交 Qwen
  → voice_token / voice_done → 网页实时展示模型回复
  → 音乐操作或普通文本处理完成
  → 自动回到 WAIT_WAKE
```

Qwen 正在使用 NPU 生成时，ASR 暂停；音乐播放器独立运行，音乐播放期间可以再次唤醒并执行停止或换歌操作。

后端只执行 `play_music` 和 `stop_music` 两个白名单工具。模型提供的内容永远不会拼接为 Shell 命令；路径穿越、目录外文件和不支持的扩展名都会被拒绝。

SSE 事件：

```text
event: token
data: {"text":"..."}

event: done
data: {}
```

第一版是单用户串行模型；语音输入支持常驻唤醒词或网页手动输入，不提供专用唤醒模型、登录、历史持久化、多人并发、取消生成、多图和 OCR 功能。上传的临时图片在本轮请求结束后删除。

## 常见问题

### 页面能打开，但提示模型未连接

确认 worker 已成功初始化，并检查：

```bash
ls -l web/install/bin/qwen3_vl_worker
ls -l web/install/lib
```

然后查看启动窗口中的 RKNN/RKLLM 日志。模型路径必须是当前板端可读的绝对路径。

### 浏览器访问不到页面

确认浏览器和开发板连接的是同一个 Wi-Fi，并确认端口未被防火墙拦截：

```bash
curl http://127.0.0.1:8080/healthz
```

### 图片问答失败

当前视觉输入仍遵循终端 Demo 的预处理和特殊 token：

```text
<|vision_start|>
<|vision_end|>
<|image_pad|>
```

同时图片提示会自动补上 `<image>` 标记。图片尺寸会按 RKNN 模型输入缩放到模型要求的大小。

### 语音按钮不可用或提示 ASR 未就绪

确认是使用 `--enable-asr` 启动，并检查 ASR 文件：

```bash
ls -l ASR/.venv/bin/python
ls -l ASR/rknn-runtime/librknnrt.so
ls -l ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16
```

ASR 模型首次加载需要短暂时间。查看启动窗口中的 `[asr]` 日志；ASR 失败不会阻止文字/图片 Web 服务启动。

### 语音识别不到耳机

先确认 ALSA 设备：

```bash
arecord -l
```

然后使用实际的声卡编号启动，例如：

```bash
./run-web.sh --enable-asr --asr-device plughw:3,0
```

ASR 使用 `ASR/rknn-runtime/librknnrt.so`，不要删除或覆盖这份已验证的运行库。

### 语音识别结果先错后对

这是流式识别的正常现象。页面只会把 `asr_partial` 作为预览，只有 sherpa-onnx endpoint 检测到句末后才使用 `asr_final` 自动提交给大模型。可以通过 `--asr-rule1-silence` 和 `--asr-rule2-silence` 调整等待静音时长。

### 音乐控制失败

确认板上存在播放器：

```bash
command -v mpv
```

如果模型能回答文字但没有播放，查看启动日志中是否有 `rkllm_set_function_tools failed`，并确认使用的是与当前 `rkllm.h` 匹配的 `librkllmrt.so`。如果提示找不到歌曲，确认音频文件已经放入 `--music-dir` 指定目录；无需把文件名加入代码列表。

### 上一轮回答卡住

首版严格按单请求串行处理。如果浏览器中断连接，worker 会继续完成当前 RKLLM 调用并释放资源；等待该轮结束后再发送下一条消息。若 worker 进程异常退出，重新执行 `run-web.sh`。

OCR 相关目标没有纳入这个 Web Demo，原有终端程序仍保留作为回退测试基线。