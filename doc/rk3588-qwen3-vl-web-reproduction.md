# RK3588 Qwen3-VL 局域网 Web 复现手册

本文记录当前 RK3588 多模态 Web Demo 的关键设计、部署边界和后期复现步骤。目标是在另一块同类开发板，或当前工作区被清理后，能够按本文重新构建、启动并验证 Qwen3-VL、音乐控制和耳机麦克风 ASR。

## 1. 目标结果

最终运行形态如下：

```text
电脑浏览器（同一局域网）
        │ HTTP / SSE
        ▼
Python Web 网关 server.py
        │ Unix socket 长度帧协议
        ▼
常驻 C++ qwen3_vl_worker
        ├── RKNN 视觉编码器
        └── RKLLM Qwen3-VL-2B

Type-C 耳机麦克风
        │ ALSA
        ▼
独立 ASR Python 子进程
Sherpa-Onnx + RKNN Zipformer
        │ asr_partial / asr_final
        ▼
浏览器自动提交 /api/chat
```

第一版约束：

- 单用户、单上下文、请求串行处理。
- 不使用数据库、登录、云端 API 或浏览器 `MediaRecorder`。
- 每轮最多一张图片；支持图片首问、纯文字追问和替换新图片。
- ASR 由网页麦克风按钮控制，endpoint 检测到一句话结束后自动提交最终文本。
- 音乐只允许执行 `play_music` 和 `stop_music` 两个白名单工具。
- 暂不包含唤醒词、OCR、多人并发、历史持久化和取消生成。

## 2. 关键设计与职责边界

### 2.1 Python Web 网关

文件：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/web/server.py
```

职责：

- 提供静态网页和 HTTP API。
- 接收 `multipart/form-data` 文本及可选图片。
- 校验图片类型、大小和请求字段，图片写入临时文件。
- 通过 Unix socket 调用 C++ worker。
- 把 worker token 转为 SSE `token` 事件。
- 通过 `request_lock` 保证单用户串行处理。
- 请求完成后删除临时图片。
- `/api/reset` 调用 worker 清理 RKLLM KV cache。
- 管理 ASR 子进程及 ASR SSE 事件转发。

Python 服务不直接加载 RKNN/RKLLM，避免把原生推理生命周期和 HTTP 连接生命周期混在一起。

### 2.2 C++ worker

文件：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/web/worker/qwen3_vl_worker.cpp
```

职责：

- 启动时只初始化一次 RKNN 视觉编码器和 RKLLM。
- 通过 Unix socket 接收图片路径和 prompt。
- 请求级执行图片预处理、视觉 embedding 和 RKLLM 推理。
- 通过回调复制 token，再以长度帧发送回 Python。
- 严格串行使用同一个 RKLLM handle。
- 注册受限的音乐 function tools。

worker 不处理 HTTP，不读标准输入，不解析浏览器请求。

### 2.3 ASR 独立进程

文件：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/web/asr_service.py
```

ASR 必须独立于 Qwen worker 运行，原因是两者可能依赖不同版本的 `librknnrt.so`：

```text
Qwen worker：web/install/lib/librknnrt.so
ASR：        ASR/rknn-runtime/librknnrt.so
```

ASR 子进程使用：

```text
/home/cat/rknn-llm-main/ASR/.venv/bin/python
/home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
/home/cat/rknn-llm-main/ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/
```

Python 主服务只通过 JSON 行控制 ASR 子进程，不在同一个 Python 进程中加载 ASR RKNN 扩展。

### 2.4 音乐工具

文件：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/web/tools.py
```

数据流：

```text
自然语言
  → RKLLM 选择 play_music / stop_music
  → Python 解析并校验工具参数
  → 每次动态扫描 music/
  → 匹配歌曲文件
  → 固定参数启动 mpv
  → role=tool 结果回传 RKLLM
  → 模型生成用户可见的自然语言回复
```

安全边界：

- 不执行任意 Shell。
- 歌曲名不能包含路径穿越字符。
- 只允许音乐目录内的普通文件。
- 只允许 `.aac`、`.flac`、`.m4a`、`.mp3`、`.ogg`、`.opus`、`.wav`。
- 新歌放入音乐目录即可，不需要修改代码或重启服务。

## 3. 目录和资源要求

仓库根目录：

```text
/home/cat/rknn-llm-main
```

Web 源码：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/web
```

Web 模块主要文件：

```text
web/
├── server.py
├── tools.py
├── asr_service.py
├── build-web.sh
├── run-web.sh
├── CMakeLists.txt
├── README.md
├── static/
│   ├── index.html
│   ├── app.js
│   └── style.css
└── worker/
    └── qwen3_vl_worker.cpp
```

默认 Qwen 模型：

```text
/home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn
/home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm
```

默认音乐目录：

```text
/home/cat/rknn-llm-main/music
```

启动前检查：

```bash
cd /home/cat/rknn-llm-main

uname -m
python3 --version
command -v cmake
command -v mpv

test -f examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn

test -f examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm

test -f ASR/.venv/bin/python

test -f ASR/rknn-runtime/librknnrt.so

test -f ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/encoder.rknn

test -f ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/decoder.rknn

test -f ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/joiner.rknn

test -f ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/tokens.txt
```

如果使用 ASR，先确认 ALSA 设备：

```bash
arecord -l
```

当前验证设备是：

```text
plughw:3,0
```

USB 耳机重新插拔后声卡编号可能变化，不能盲目复用这个编号。

## 4. 首次配置 ASR

如果 `ASR/.venv` 或模型目录已经存在，可跳过本节。

### 4.1 创建虚拟环境

```bash
cd /home/cat/rknn-llm-main/ASR
python3 -m venv .venv
source .venv/bin/activate
```

### 4.2 安装带 RKNN 支持的 Sherpa-Onnx

不要直接依赖普通 CPU 版本。使用 RKNN wheel 页面：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate

python -m pip install -f \
  https://k2-fsa.github.io/sherpa/onnx/rk-npu-cn.html \
  sherpa-onnx
```

检查 Python 包：

```bash
ASR/.venv/bin/python -c \
  "import sherpa_onnx; print(sherpa_onnx.__file__)"
```

Web 启动时必须使用：

```text
ASR/.venv/bin/python
```

不要依赖全局 `PATH` 中是否存在 `sherpa-onnx-alsa`。

### 4.3 准备模型

模型目录必须包含：

```text
encoder.rknn
decoder.rknn
joiner.rknn
tokens.txt
```

如果需要重新下载：

```bash
cd /home/cat/rknn-llm-main/ASR

wget -c \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16.tar.bz2

tar -xjf \
  sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16.tar.bz2
```

### 4.4 准备 ASR 专用 Runtime

ASR 使用自己的 Runtime，不要覆盖系统的 RKNN Runtime：

```text
/home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
```

该设计用于隔离 ASR 的 `librknnrt.so 2.2.0` 与 Qwen worker 运行库。详细的 ASR 原始配置记录见：

```text
/home/cat/rknn-llm-main/doc/sherpa-onnx-rk3588-asr.md
```

## 5. 编译 Web worker

进入 Web 目录：

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
```

### 5.1 直接在 RK3588 板端编译

```bash
GCC_COMPILER=gcc ./build-web.sh
```

脚本会自动使用 `gcc` 和 `g++`。

### 5.2 在开发机交叉编译

```bash
GCC_COMPILER=aarch64-linux-gnu ./build-web.sh
```

脚本会使用：

```text
aarch64-linux-gnu-gcc
aarch64-linux-gnu-g++
```

将生成的 Web 模块和构建产物部署到板端后，确认板端的 worker、模型和 ASR 资源路径一致，或在启动时通过参数显式覆盖。

构建产物：

```text
web/install/bin/qwen3_vl_worker
web/install/lib/librknnrt.so
web/install/lib/librkllmrt.so
```

`web/build/`、`web/install/`、`web/run/` 和 `web/__pycache__/` 属于运行或构建产物，已由 `web/.gitignore` 忽略，不应作为源码复制或提交的依据。

不要从以下旧缓存目录复制 worker：

```text
deploy/build-web/
```

## 6. 启动服务

### 6.1 仅测试文字、图片和音乐

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
./run-web.sh --port 8080
```

### 6.2 启用 Type-C 耳机 ASR

```bash
cd /home/cat/rknn-llm-main/examples/multimodal_model_demo/web
./run-web.sh \
  --port 8080 \
  --enable-asr \
  --asr-device plughw:3,0
```

启动脚本会依次：

1. 检查 Qwen 模型和 ASR 资源。
2. 设置 Qwen worker 的 `LD_LIBRARY_PATH`。
3. 启动常驻 `qwen3_vl_worker`。
4. 等待 `web/run/worker.sock` 创建。
5. 启动独立 ASR Python 进程并加载模型。
6. 启动 Python Web 服务。
7. 打印局域网访问地址。

启动成功时应看到：

```text
Vision Desk is ready
Open from the same Wi-Fi: http://开发板IP:8080
```

同一个 `web/run/worker.sock` 只允许一套服务使用。不要同时启动两个 `run-web.sh` 实例。

可选参数：

```text
--vision-model PATH
--llm-model PATH
--host HOST
--port PORT
--worker PATH
--music-dir PATH
--music-player CMD
--asr-device NAME
--asr-python PATH
--asr-model-dir PATH
--asr-runtime-dir PATH
--asr-num-threads N
--asr-rule1-silence S
--asr-rule2-silence S
--asr-rule3-utterance S
```

例如使用外部模型和音乐目录：

```bash
./run-web.sh \
  --vision-model /data/models/qwen3-vl_vision_rk3588.rknn \
  --llm-model /data/models/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm \
  --music-dir /data/music \
  --enable-asr \
  --asr-device plughw:3,0
```

## 7. 启动后基础检查

另开一个终端：

```bash
curl -sS http://127.0.0.1:8080/healthz | python3 -m json.tool
```

正常结果至少应满足：

```json
{
    "ok": true,
    "model_loaded": true,
    "busy": false,
    "platform": "rk3588",
    "asr": {
        "enabled": true,
        "ready": true,
        "listening": false
    }
}
```

检查网页静态资源：

```bash
curl -I http://127.0.0.1:8080/
curl -I http://127.0.0.1:8080/static/app.js
```

检查进程：

```bash
pgrep -af 'qwen3_vl_worker|server.py|asr_service.py'
```

worker 启动日志中应出现：

```text
Function tools set successfully.
qwen3_vl_worker ready
```

## 8. 命令行验证 Qwen 对话

### 8.1 纯文字首问

```bash
curl -N -sS \
  -F 'message=请只回复“服务正常”。' \
  http://127.0.0.1:8080/api/chat
```

预期收到类似 SSE：

```text
event: token
data: {"text":"服务"}

event: token
data: {"text":"正常"}

event: done
data: {}
```

### 8.2 图片首问

将 `/absolute/path/test.jpg` 替换为实际图片：

```bash
curl -N -sS \
  -F 'message=请描述这张图片。' \
  -F 'image=@/absolute/path/test.jpg;type=image/jpeg' \
  http://127.0.0.1:8080/api/chat
```

支持的图片类型：

```text
image/jpeg
image/png
image/webp
```

### 8.3 纯文字追问

上一条请求完成后，直接发送：

```bash
curl -N -sS \
  -F 'message=请用一句话总结刚才的内容。' \
  http://127.0.0.1:8080/api/chat
```

该请求复用当前单用户上下文。

### 8.4 清空上下文

```bash
curl -sS -X POST http://127.0.0.1:8080/api/reset
```

刷新网页或点击“新建对话”也会触发重置。

## 9. 浏览器端到端验证

在与开发板同一网络的电脑上打开：

```text
http://开发板IP:8080
```

按下面顺序验收：

1. 页面状态显示“模型在线”。
2. 输入纯文字问题，确认回答逐 token 出现。
3. 上传一张图片并提问，确认图片预览和回答正常。
4. 不上传新图，发送纯文字追问，确认上下文仍在。
5. 上传另一张图片，确认新图片可替换上一轮视觉输入。
6. 点击“新建对话”，确认本地消息和远端 KV cache 都被清空。
7. 刷新页面，确认页面重新调用 `/api/reset`。
8. 发送空问题、错误图片格式和超大图片，确认前端显示可读错误。

浏览器页面只维护内存消息，不提供历史持久化。

## 10. ASR 控制链路验证

### 10.1 查看 ASR 状态

```bash
curl -sS http://127.0.0.1:8080/api/asr/status | python3 -m json.tool
```

未启用 ASR 时会返回 `enabled=false`，此时页面麦克风按钮不可用。

### 10.2 观察 ASR SSE

终端 A 建立长连接：

```bash
curl -N http://127.0.0.1:8080/api/asr/stream
```

终端 B 控制开始和停止：

```bash
curl -sS -X POST http://127.0.0.1:8080/api/asr/start
sleep 5
curl -sS -X POST http://127.0.0.1:8080/api/asr/stop
```

终端 A 应收到：

```text
asr_status，ready=true，listening=false
asr_status，listening=true
asr_status，listening=false
```

测试结束后，在终端 A 按 `Ctrl+C` 断开 SSE。

### 10.3 实际说话和自动提交

1. 浏览器打开 Web 页面。
2. 确认右下角麦克风按钮已启用。
3. 点击麦克风按钮。
4. 对着 Type-C 耳机麦克风说一句完整中文，例如：

   ```text
   播放起风了
   ```

5. 说完后保持约 1～2 秒静音。
6. 页面应先显示 `asr_partial` 中间结果。
7. endpoint 检测到句末后显示最终文字。
8. 最终文字自动进入普通 `/api/chat` 流程。
9. 如果是音乐意图，应继续触发 `play_music` 工具。

如果最终文本没有出现，先单独测试 `arecord -l`、ASR 状态和 SSE，不要同时修改多个参数。

ASR 句末时间可调整：

```bash
./run-web.sh \
  --enable-asr \
  --asr-device plughw:3,0 \
  --asr-rule1-silence 1.6 \
  --asr-rule2-silence 0.9 \
  --asr-rule3-utterance 20
```

## 11. 音乐工具验证

检查音乐文件和播放器：

```bash
ls -lh /home/cat/rknn-llm-main/music
command -v mpv
```

当前验证文件：

```text
/home/cat/rknn-llm-main/music/起风了.ogg
```

通过浏览器或 ASR 发送：

```text
播放起风了
```

另开终端检查：

```bash
pgrep -af mpv
```

停止播放：

```text
停止播放音乐
```

验证动态扫描：

1. 将新的 `.ogg`、`.mp3` 或 `.wav` 文件放入 `/home/cat/rknn-llm-main/music/`。
2. 不重启 Web 服务。
3. 使用自然语言请求新歌。
4. 确认模型可以匹配新增文件。

验证安全边界：

- 请求歌曲名带路径时应失败。
- 不存在的歌曲应返回可读说明。
- 同名或模糊匹配多个文件时应提示不唯一。
- 音乐目录外的文件不应被播放。

## 12. 错误边界验证

### 缺少 prompt

```bash
curl -i -sS -X POST \
  -F 'message=' \
  http://127.0.0.1:8080/api/chat
```

应返回 HTTP 400。

### 非法图片

```bash
curl -i -sS \
  -F 'message=测试' \
  -F 'image=@/absolute/path/file.txt;type=text/plain' \
  http://127.0.0.1:8080/api/chat
```

应拒绝不支持的图片类型。

### 模型忙

在一条 `/api/chat` 尚未结束时，再发送第二条请求，应返回 HTTP 503，而不是并发进入同一个 RKLLM handle。

### worker 不存在

停止 worker 后访问：

```bash
curl -i -sS http://127.0.0.1:8080/healthz
```

网页应显示服务不可用，不应显示 Python traceback。

### 浏览器断开

关闭正在生成的网页连接，然后等待当前 worker 请求结束。首版不会强制中断 RKLLM，而是等待当前调用完成并释放本轮图片资源。

## 13. 停止和清理

在启动 `run-web.sh` 的终端按：

```text
Ctrl+C
```

然后确认资源已释放：

```bash
pgrep -af 'qwen3_vl_worker|server.py|asr_service.py|mpv' || true

if [[ -S /home/cat/rknn-llm-main/examples/multimodal_model_demo/web/run/worker.sock ]]; then
  echo 'worker socket still exists'
else
  echo 'worker socket removed'
fi
```

不要用 `killall python3` 这类宽泛命令，避免影响其他服务。启动脚本只清理自己启动的 Web、ASR 和 worker 进程。

## 14. 常见故障定位顺序

### 14.1 worker 没有启动

按顺序检查：

```bash
ls -l /home/cat/rknn-llm-main/examples/multimodal_model_demo/web/install/bin/qwen3_vl_worker
ls -l /home/cat/rknn-llm-main/examples/multimodal_model_demo/web/install/lib
ls -l /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rknn
ls -l /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rkllm
```

然后直接查看启动窗口中的 RKNN/RKLLM 日志。重点关注模型路径、动态库版本和 NPU 初始化错误。

### 14.2 编译器找不到

```bash
command -v gcc
command -v g++
command -v aarch64-linux-gnu-gcc
command -v aarch64-linux-gnu-g++
```

板端使用：

```bash
GCC_COMPILER=gcc ./build-web.sh
```

交叉编译使用：

```bash
GCC_COMPILER=aarch64-linux-gnu ./build-web.sh
```

### 14.3 ASR 未就绪

```bash
ls -l /home/cat/rknn-llm-main/ASR/.venv/bin/python
ls -l /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
ls -l /home/cat/rknn-llm-main/ASR/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16

/home/cat/rknn-llm-main/ASR/.venv/bin/python \
  -c 'import sherpa_onnx; print("sherpa import ok")'
```

ASR 失败不会阻止文字和图片 Web 服务启动；查看启动窗口中的 `[asr]` 日志。

### 14.4 找不到耳机麦克风

```bash
arecord -l
```

重新把真实设备传给：

```bash
./run-web.sh --enable-asr --asr-device plughw:X,0
```

其中 `X` 是 `arecord -l` 显示的声卡编号。

### 14.5 浏览器无法访问

在板端先确认服务监听：

```bash
curl -sS http://127.0.0.1:8080/healthz
hostname -I
```

电脑和板端必须处于同一局域网，端口 `8080` 也不能被防火墙拦截。

### 14.6 音乐没有声音

```bash
command -v mpv
pgrep -af mpv
ls -lh /home/cat/rknn-llm-main/music
```

服务只负责启动播放器。还需要确认板端音频输出、耳机/扬声器音量和 ALSA 输出设备正常。

## 15. 当前已验证和未验证项

已验证：

- Web worker 成功编译。
- RKNN 视觉编码器和 RKLLM 只初始化一次。
- RKLLM function tools 注册成功。
- `healthz` 可同时报告 Qwen 和 ASR 状态。
- ASR 独立进程可加载真实模型和专用 Runtime。
- ASR SSE、开始监听、停止监听生命周期正常。
- ASR 运行期间 Qwen 文字 SSE 对话正常。
- 音乐播放、停止、歌曲不存在和动态目录匹配逻辑已验证。
- 服务退出时 Web、ASR、worker 和 Unix socket 可以清理。

需要在目标板上人工确认：

- 对着实际耳机麦克风说话时的 `asr_partial`。
- endpoint 产生 `asr_final` 后浏览器自动提交。
- ASR 语音控制音乐时，板端扬声器或耳机实际出声。
- 更换多个音乐文件后的重名和模糊匹配体验。

## 16. 复现检查清单

```text
[ ] 确认 uname -m 为 aarch64
[ ] 确认 Qwen 视觉模型和 RKLLM 模型存在
[ ] 确认 worker 构建成功
[ ] 确认 ASR Python、模型和专用 librknnrt.so 存在
[ ] 执行 arecord -l 并记录真实麦克风设备
[ ] 启动 ./run-web.sh --enable-asr --asr-device <device>
[ ] /healthz 返回 model_loaded=true 和 asr.ready=true
[ ] 浏览器完成文字首问
[ ] 浏览器完成图片问答和纯文字追问
[ ] 浏览器完成刷新或新建对话重置
[ ] 浏览器完成 partial/final/自动提交语音链路
[ ] 完成播放音乐和停止音乐验证
[ ] 确认停止服务后没有遗留进程和 worker.sock
```