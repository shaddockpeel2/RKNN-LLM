# RK3588 Sherpa-Onnx 实时语音识别配置

本文记录在鲁班猫 RK3588 开发板上使用 Sherpa-Onnx + RKNN NPU，通过 Type-C USB 耳机麦克风进行中文实时语音转文字的完整配置和验证过程。

> 验证日期：2026-07-16  
> 验证目录：`/home/cat/rknn-llm-main/ASR`  
> 验证平台：Linux `aarch64`、Python `3.9.2`、RK3588

## 1. 已完成的功能

本次配置已经完成并实测通过：

- 安装带 RKNN 支持的 `sherpa-onnx 1.13.4` Python/命令行包。
- 使用 RK3588 专用中文/英文流式 `Zipformer` 模型。
- 使用 RKNN NPU 进行语音模型推理。
- 识别 Type-C 耳机的 USB 麦克风。
- 通过 ALSA 进行实时拾音和流式识别。
- 中文实时语音可以持续输出中间识别结果。
- 官方样例音频和 Type-C 耳机麦克风均测试成功。

实测实时识别过程：

```text
Current sample rate: 16000
Recording started!
Use recording device: plughw:3,0
Started! Please speak
0:哇你个逗
1:说
2:现在开始测试语音识别
```

前面的结果是流式识别的临时结果，随着语音继续输入会被修正；最终识别结果为“现在开始测试语音识别”。

## 2. 目录结构

ASR 目录最终使用以下结构：

```text
ASR/
├── .venv/
├── rknn-runtime/
│   └── librknnrt.so
├── sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/
│   ├── decoder.rknn
│   ├── encoder.rknn
│   ├── joiner.rknn
│   ├── tokens.txt
│   └── test_wavs/
├── typec_mic_test.wav
└── sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16.tar.bz2
```

其中：

- `encoder.rknn`、`decoder.rknn`、`joiner.rknn` 是 RK3588 NPU 模型文件。
- `tokens.txt` 是模型词表。
- `rknn-runtime/librknnrt.so` 是 ASR 专用 RKNN Runtime。
- `typec_mic_test.wav` 是 16 kHz、单声道的测试录音文件。

## 3. 检查开发板和麦克风

进入 ASR 目录：

```bash
cd /home/cat/rknn-llm-main/ASR
```

检查平台：

```bash
python3 --version
uname -m
```

本次实际结果：

```text
Python 3.9.2
aarch64
```

检查录音设备：

```bash
arecord -l
```

本次 Type-C 耳机被识别为：

```text
card 3: 小米Type-C耳机
device 0: USB Audio
```

因此 ALSA 设备名为：

```text
plughw:3,0
```

> 注意：USB 设备重新插拔后声卡编号可能变化。每次测试前应重新执行 `arecord -l` 确认编号。

## 4. 创建并启用 Python 虚拟环境

本次使用的虚拟环境已经位于 `ASR/.venv`。启用方式：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate
```

如果是全新环境，可以先创建：

```bash
cd /home/cat/rknn-llm-main/ASR
python3 -m venv .venv
source .venv/bin/activate
```

启用后，命令提示符应出现：

```text
(.venv)
```

## 5. 安装带 RKNN 支持的 Sherpa-Onnx

不能直接安装普通 CPU 版本：

```bash
pip install sherpa-onnx
```

需要从 RKNN 专用 wheel 页面安装：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate

python -m pip install -f \
  https://k2-fsa.github.io/sherpa/onnx/rk-npu-cn.html \
  sherpa-onnx
```

本次实际安装结果：

```text
Successfully installed sherpa-onnx-1.13.4
```

检查 Python 包和 RKNN 动态链接：

```bash
python -c "import sherpa_onnx; print(sherpa_onnx.__file__)"
command -v sherpa-onnx
ldd "$(command -v sherpa-onnx)" | grep -E "librknnrt|libonnxruntime"
```

安装成功后应能看到 `sherpa-onnx` 命令，并且动态依赖中包含 `librknnrt.so`。

## 6. 准备 RK3588 中文流式模型

下载官方 RK3588 中文/英文流式 Zipformer 模型：

```bash
cd /home/cat/rknn-llm-main/ASR

wget -c \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16.tar.bz2
```

解压：

```bash
tar -xjf \
  sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16.tar.bz2
```

检查模型文件：

```bash
ls -lh sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/
```

必须存在以下文件：

```text
encoder.rknn
decoder.rknn
joiner.rknn
tokens.txt
```

## 7. 准备 ASR 专用 RKNN Runtime

开发板系统自带的 Runtime 版本为：

```text
librknnrt version: 2.3.2
```

使用该版本运行此 Sherpa-Onnx RKNN 模型时发生段错误。因此没有替换系统文件，而是在 ASR 目录内单独保存已验证的 `2.2.0` 版本：

```bash
cd /home/cat/rknn-llm-main/ASR
mkdir -p rknn-runtime
```

下载官方 `2.2.0` Runtime：

```bash
curl -fL \
  --retry 10 \
  --retry-delay 3 \
  --connect-timeout 10 \
  --max-time 600 \
  -C - \
  -o /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so \
  https://github.com/airockchip/rknn-toolkit2/raw/refs/tags/v2.2.0/rknpu2/runtime/Linux/librknn_api/aarch64/librknnrt.so

chmod 755 /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
```

检查 Runtime：

```bash
stat -c '%n %s bytes' /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
file /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
strings /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so | grep "librknnrt version"
```

本次实际验证结果：

```text
librknnrt version: 2.2.0 (c195366594@2024-09-14T12:18:56)
```

> 不要把这个文件直接覆盖 `/lib/aarch64-linux-gnu/librknnrt.so`。ASR 运行时通过 `LD_LIBRARY_PATH` 优先加载目录内的版本，避免影响其他 RKNN/RKLLM 程序。

## 8. 设置 ASR 运行时环境

每次启动 ASR 前执行：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate

export LD_LIBRARY_PATH="/home/cat/rknn-llm-main/ASR/rknn-runtime:${LD_LIBRARY_PATH:-}"
```

确认 Sherpa-Onnx 使用的是 ASR 目录内的 Runtime：

```bash
ldd "$(command -v sherpa-onnx)" | grep -E "librknnrt|libonnxruntime"
```

应看到类似：

```text
librknnrt.so => /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
```

## 9. 使用官方样例音频验证模型

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate
export LD_LIBRARY_PATH="/home/cat/rknn-llm-main/ASR/rknn-runtime:${LD_LIBRARY_PATH:-}"

sherpa-onnx \
  --num-threads=1 \
  --provider=rknn \
  --encoder=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/encoder.rknn \
  --decoder=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/decoder.rknn \
  --joiner=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/joiner.rknn \
  --tokens=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/tokens.txt \
  ./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/test_wavs/4.wav
```

本次实际结果：

```text
Start to create recognizer
Recognizer created in 0.31754 s
Number of threads: 1, Elapsed seconds: 4, Audio duration (s): 18, Real time factor (RTF) = 4/18 = 0.23
```

这证明以下链路已经正常：

```text
音频文件
  -> Sherpa-Onnx
  -> provider=rknn
  -> librknnrt 2.2.0
  -> RK3588 NPU
  -> 中文文字
```

## 10. Type-C 耳机实时语音识别

确认 Type-C 耳机为 `plughw:3,0` 后执行：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate

export LD_LIBRARY_PATH="/home/cat/rknn-llm-main/ASR/rknn-runtime:${LD_LIBRARY_PATH:-}"

sherpa-onnx-alsa \
  --num-threads=1 \
  --provider=rknn \
  --encoder=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/encoder.rknn \
  --decoder=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/decoder.rknn \
  --joiner=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/joiner.rknn \
  --tokens=./sherpa-onnx-rk3588-streaming-zipformer-small-bilingual-zh-en-2023-02-16/tokens.txt \
  plughw:3,0
```

启动成功时会看到：

```text
Current sample rate: 16000
Recording started!
Use recording device: plughw:3,0
Started! Please speak
```

此时直接对着 Type-C 耳机麦克风说话。按 `Ctrl+C` 停止识别。

## 11. 常见问题

### 11.1 `python: 未找到命令`

系统默认 Python 命令可能不存在。进入虚拟环境后再执行 Python 命令：

```bash
cd /home/cat/rknn-llm-main/ASR
source .venv/bin/activate
```

### 11.2 `file too short`

说明 `librknnrt.so` 下载不完整，通常是下载过程被中断。检查文件大小：

```bash
stat -c '%s bytes' /home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
```

如果是 `0 bytes` 或文件类型不是 `ELF 64-bit ... ARM aarch64`，不能继续运行，应使用带 `-C -` 的 `curl` 命令续传或重新下载。

### 11.3 运行时出现段错误

确认是否误用了系统的 `2.3.2`：

```bash
strings /lib/aarch64-linux-gnu/librknnrt.so | grep "librknnrt version"
```

启动 ASR 前必须设置：

```bash
export LD_LIBRARY_PATH="/home/cat/rknn-llm-main/ASR/rknn-runtime:${LD_LIBRARY_PATH:-}"
```

然后确认：

```bash
ldd "$(command -v sherpa-onnx)" | grep librknnrt
```

输出必须指向：

```text
/home/cat/rknn-llm-main/ASR/rknn-runtime/librknnrt.so
```

### 11.4 Type-C 耳机设备编号变化

重新插拔耳机后重新查看：

```bash
arecord -l
```

如果声卡编号变为 `card 2`，实时命令末尾就应改为：

```text
plughw:2,0
```

### 11.5 识别结果先错后对

流式识别会先打印临时结果。例如：

```text
0:说
1:现在开始测试语音识别
```

这是正常的在线解码行为。等待一句话结束后，后续结果会修正；智能家居场景应使用最终结果或配合 endpoint 判断一句话结束。

## 12. 参考资料

- [Sherpa-Onnx RKNN 安装文档](https://k2-fsa.github.io/sherpa/onnx/rknn/install.html)
- [Sherpa-Onnx RK3588 模型文档](https://k2-fsa.github.io/sherpa/onnx/rknn/models.html)
- [Sherpa-Onnx ASR 模型发布页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models)
- [RKNN-Toolkit2 Runtime](https://github.com/airockchip/rknn-toolkit2)