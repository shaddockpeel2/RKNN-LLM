# RKNN / RKLLM 本地多模态 Web Demo

本项目基于 Rockchip 的 RKNN、RKLLM Runtime 和 RKLLM Toolkit，面向 RK3588 等 Rockchip NPU 平台运行本地大模型。

当前仓库重点验证的是一个 **Qwen3-VL-2B 局域网 Web Demo**：

- Qwen3-VL 在 RK3588 板端运行，支持图片问答和连续文字追问。
- 电脑浏览器通过局域网访问板端 Web 页面，不依赖云端 API。
- Python 标准库 Web 服务负责 HTTP、SSE 和会话管理。
- 常驻 C++ worker 负责 RKNN 视觉编码和 RKLLM 推理。
- 可选接入 Type-C/耳机麦克风，通过 Sherpa-Onnx + RKNN 完成流式中文 ASR。
- 模型可以通过白名单工具控制板端音乐播放和停止。

```text
局域网浏览器
      │ HTTP / SSE
      ▼
Python Web 网关
      │ Unix socket
      ▼
C++ Qwen3-VL worker
      ├── RKNN 视觉编码器
      └── RKLLM Qwen3-VL-2B

Type-C 麦克风 → 独立 ASR 进程 → 自动提交文本到 Web 网关
```

## 主要目录

```text
examples/multimodal_model_demo/web/
├── server.py                 # Python Web 网关和 SSE API
├── asr_service.py            # 独立 ASR 子进程
├── tools.py                  # 白名单音乐工具
├── worker/qwen3_vl_worker.cpp # RKNN + RKLLM 常驻 worker
├── build-web.sh              # worker 构建脚本
├── run-web.sh                # 板端启动脚本
└── static/                   # 浏览器页面

doc/
├── rk3588-qwen3-vl-web-reproduction.md # 完整复现和故障手册
└── sherpa-onnx-rk3588-asr.md           # ASR 环境说明
```

## 当前限制

第一版按单用户本地 Demo 设计：

- 单用户、单上下文、请求串行处理。
- 每轮最多上传一张图片。
- 页面会话只保存在内存中，不提供数据库和登录。
- 支持图片首问、纯文字追问、替换新图片和流式回答。
- `--enable-asr` 只启用 Type-C/耳机麦克风的手动语音输入。
- 额外传入 `--enable-wake-word` 后，ASR 进程会常驻监听唤醒词 `小玉米`。
- 唤醒后的指令等待 5 秒；识别完成后会话结束，音乐播放状态不受影响。
- 网页麦克风按钮会跳过唤醒词，识别结束后把文本回填到聊天输入框；确认内容后点击发送按钮提交。唤醒词产生的指令则由服务端自动提交，避免依赖浏览器保持打开。
- 音乐工具仅允许 `play_music` 和 `stop_music`，不会执行模型生成的 Shell 命令。
- 暂不包含 OCR、多人并发、历史持久化和取消生成。

## 快速复现

以下步骤默认在 RK3588 板端执行，仓库路径为：

```text
/home/cat/rknn-llm-main
```

### 1. 准备依赖和模型

需要准备：

- RK3588 Linux 环境以及可用的 RKNN NPU 驱动。
- `gcc`、`g++`、`cmake` 和 Python 3。
- Qwen3-VL 视觉模型：
  `examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn`
- Qwen3-VL 语言模型：
  `examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm`
- 如果播放音乐，需要安装 `mpv`。

模型和运行库被根目录 `.gitignore` 忽略，不会随 GitHub 源码上传。可以将模型放到默认路径，也可以在启动时使用 `--vision-model` 和 `--llm-model` 指定其他绝对路径。

检查模型：

```bash
cd /home/cat/rknn-llm-main

test -f examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn

test -f examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm
```

### 2. 构建 Web worker

直接在 RK3588 板端编译：

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
GCC_COMPILER=gcc ./build-web.sh
```

如果在开发机上使用交叉编译器：

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
GCC_COMPILER=aarch64-linux-gnu ./build-web.sh
```

构建结果位于：

```text
examples/multimodal_model_demo/web/install/bin/qwen3_vl_worker
examples/multimodal_model_demo/web/install/lib/
```

`deploy/build-web/` 是旧的构建缓存，不是当前 Web Demo 的源码来源。

### 3. 启动文字和图片 Web 服务

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
./run-web.sh --port 8080
```

启动成功后，脚本会打印类似下面的局域网地址：

```text
Vision Desk is ready
Open from the same Wi-Fi: http://板端IP:8080
```

在与板端处于同一局域网的电脑浏览器中打开该地址。

### 4. 检查服务状态

在另一个终端执行：

```bash
curl -sS http://127.0.0.1:8080/healthz | python3 -m json.tool
```

正常情况下应看到 `ok: true` 和 `model_loaded: true`。

### 5. 使用命令行验证纯文本和图片问答

纯文本请求：

```bash
curl -N -sS \
  -F 'message=请只回复“服务正常”。' \
  http://127.0.0.1:8080/api/chat
```

图片请求：

```bash
curl -N -sS \
  -F 'message=请描述这张图片。' \
  -F 'image=@/absolute/path/test.jpg;type=image/jpeg' \
  http://127.0.0.1:8080/api/chat
```

接口以 SSE 流返回 `token` 和 `done` 事件。上一轮完成后，可以直接发送纯文字追问：

```bash
curl -N -sS \
  -F 'message=请用一句话总结刚才的内容。' \
  http://127.0.0.1:8080/api/chat
```

清空当前上下文：

```bash
curl -sS -X POST http://127.0.0.1:8080/api/reset
```

### 6. 可选启用耳机麦克风 ASR

ASR 与 Qwen worker 使用独立进程和独立 `librknnrt.so`，避免运行库冲突。首次使用前，需要准备：

```text
ASR/.venv/bin/python
ASR/rknn-runtime/librknnrt.so
ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/
```

ASR 模型目录至少包含：

```text
encoder.rknn
decoder.rknn
joiner.rknn
tokens.txt
```

先查看实际麦克风设备：

```bash
arecord -l
```

然后启动，例如当前验证设备为 `plughw:3,0`：

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
./run-web.sh \
  --port 8080 \
  --enable-asr \
  --enable-wake-word \
  --wake-word "小玉米" \
  --wake-command-timeout 5 \
  --wake-sound "/home/cat/rknn-llm-main/examples/song/new-message-sound.mp3" \
  --asr-device plughw:3,0
```

查看 ASR 状态：

```bash
curl -sS http://127.0.0.1:8080/api/asr/status | python3 -m json.tool
```

打开网页后，点击麦克风按钮可以跳过唤醒词直接录入一句指令。启用 `--enable-wake-word` 后，ASR 会在服务端常驻等待“小玉米”；网页关闭时，唤醒后的音乐指令仍会由服务端执行。Qwen 正在使用 NPU 生成时，ASR 暂停，生成结束后自动恢复。

ASR 的完整安装、模型下载、运行库隔离和设备排查见 [`doc/rk3588-qwen3-vl-web-reproduction.md`](doc/rk3588-qwen3-vl-web-reproduction.md)。

### 7. 可选验证音乐控制

确保 `mpv` 已安装，并将音频文件放入：

```text
/home/cat/rknn-llm-main/music/
```

当前服务会在每次播放时动态扫描该目录。可以在网页或语音输入中发送：

```text
播放起风了
停止播放音乐
```

播放文件必须位于音乐目录内，路径穿越和不支持的音频格式会被拒绝。音乐文件属于本地媒体，默认被 `.gitignore` 忽略。

### 8. 停止服务并确认清理

在启动服务的终端按 `Ctrl+C`。启动脚本会清理 Web、ASR、C++ worker 和 Unix socket。

```bash
pgrep -af 'qwen3_vl_worker|server.py|asr_service.py|mpv' || true

stat -c '%F %a %n' \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/web/run/worker.sock \
  2>/dev/null || true
```

正常情况下没有相关进程，`worker.sock` 不存在。

## 详细文档

- [RK3588 Qwen3-VL Web 完整复现手册](doc/rk3588-qwen3-vl-web-reproduction.md)
- [RK3588 Sherpa-Onnx ASR 配置说明](doc/sherpa-onnx-rk3588-asr.md)
- [Web Demo 模块说明](examples/multimodal_model_demo/web/README.md)
- [上游 RKLLM SDK 文档和示例](https://github.com/airockchip/rknn-llm)

## 提交前注意事项

模型、运行库、虚拟环境、构建产物、压缩包和本地媒体已加入 `.gitignore`。提交前建议检查：

```bash
git status --short
git status --short --ignored
```

不要为了提交模型而使用 `git add -f`，除非你明确确认 GitHub 仓库允许保存这些大文件并且已评估其许可证和仓库容量限制。
