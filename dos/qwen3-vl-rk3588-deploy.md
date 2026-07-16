# RK3588 部署 Qwen3-VL-2B：RKNN + RKLLM 多模态 C++ Demo 实战

## 一、前言

本文记录在 RK3588 Linux 开发板上部署 Qwen3-VL-2B 多模态模型的过程，包括：

- 修改 Linux 编译脚本；
- 编译 RKNN + RKLLM C++ Demo；
- 处理 Qwen3-VL 视觉模型的多输出问题；
- 在板端运行图片问答；
- 开启上下文对话；
- 使用 Qwen3-VL 进行基础 OCR。

本次部署采用如下架构：

```text
输入图片
    ↓
RKNN 视觉编码器
    ↓
图像特征向量
    ↓
RKLLM Qwen3-VL-2B
    ↓
文本回答
```

RKNN 负责视觉特征提取，RKLLM 负责语言理解和文本生成，C++ Demo 负责图片预处理、特征传递和交互式问答。

## 二、环境信息

本次测试环境如下：

```text
硬件：RK3588
系统：Linux
CPU 架构：aarch64
GCC：aarch64-linux-gnu-gcc
RKNN Runtime：2.3.2
RKNN Driver：0.9.7
RKLLM Runtime：1.3.0
目标平台：rk3588
```

检查系统架构：

```bash
uname -m
```

正常输出：

```text
aarch64
```

检查交叉编译器：

```bash
which aarch64-linux-gnu-gcc
which aarch64-linux-gnu-g++
```

如果系统没有编译器，可以安装：

```bash
sudo apt update
sudo apt install gcc-aarch64-linux-gnu g++-aarch64-linux-gnu
```

## 三、模型和目录结构

本次使用的模型文件如下：

```text
examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn
examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm
```

主要目录：

```text
examples/multimodal_model_demo/
├── data/
│   ├── demo.jpg
│   ├── rknn/
│   │   └── qwen3-vl_vision_rk3588.rknn
│   └── rkllm/
│       └── qwen3-vl-2b-instruct_w8a8_rk3588.rkllm
├── deploy/
│   ├── 3rdparty/
│   ├── src/
│   │   ├── image_enc.cc
│   │   ├── image_enc.h
│   │   ├── img_encoder.cpp
│   │   └── main.cpp
│   ├── CMakeLists.txt
│   └── build-linux.sh
└── export/
    ├── export_vision.py
    ├── export_vision_rknn.py
    └── export_rkllm.py
```

## 四、Qwen3-VL 模型转换注意事项

如果已经有 `.rknn` 和 `.rkllm` 模型，可以直接从编译步骤开始。

如果重新转换 Qwen3-VL，视觉模型不要使用 Qwen2-VL 专用脚本 `export_vision_qwen2.py`，应使用通用的 `export_vision.py`。

导出视觉 ONNX：

```bash
cd examples/multimodal_model_demo

python export/export_vision.py \
  --path /path/to/Qwen3-VL \
  --model_name qwen3-vl \
  --height 448 \
  --width 448 \
  --batch_size 1
```

转换为 RKNN：

```bash
python export/export_vision_rknn.py \
  --path ./onnx/qwen3-vl_vision.onnx \
  --model_name qwen3-vl \
  --target-platform rk3588 \
  --height 448 \
  --width 448 \
  --batch_size 1
```

本次模型的视觉输入固定为：

```text
输入尺寸：448 × 448
batch_size：1
```

运行时的图片预处理尺寸必须和导出模型保持一致。

## 五、修改 Linux 编译脚本

官方脚本有时会写死其他机器上的交叉编译器路径，例如：

```bash
~/opts/gcc-arm-10.2-2020.11-x86_64-aarch64-none-linux-gnu
```

如果板卡或编译环境中已经有系统级交叉编译器，可以将 `build-linux.sh` 改为：

```bash
set -e

rm -rf build
mkdir build
cd build

GCC_COMPILER=${GCC_COMPILER:-aarch64-linux-gnu}

cmake .. \
    -DCMAKE_C_COMPILER=${GCC_COMPILER}-gcc \
    -DCMAKE_CXX_COMPILER=${GCC_COMPILER}-g++ \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_SYSTEM_NAME=Linux \
    -DCMAKE_SYSTEM_PROCESSOR=aarch64

make -j8
make install
```

也可以手动编译：

```bash
cd examples/multimodal_model_demo/deploy

rm -rf build
mkdir build
cd build

cmake .. \
  -DCMAKE_C_COMPILER=/usr/bin/aarch64-linux-gnu-gcc \
  -DCMAKE_CXX_COMPILER=/usr/bin/aarch64-linux-gnu-g++

make -j8
make install
```

执行构建脚本：

```bash
cd examples/multimodal_model_demo/deploy
chmod +x build-linux.sh
./build-linux.sh
```

编译成功后，产物位于：

```text
examples/multimodal_model_demo/deploy/install/demo_Linux_aarch64/
```

主要文件：

```text
imgenc
 demo
lib/librknnrt.so
lib/librkllmrt.so
demo.jpg
```

其中：

- `imgenc`：单独运行 RKNN 视觉编码器；
- `demo`：完整的图片问答程序；
- `librknnrt.so`：RKNN 运行库；
- `librkllmrt.so`：RKLLM 运行库。

注意，当前这个 `CMakeLists.txt` 实际只生成 `imgenc` 和 `demo`，不一定会生成旧文档中提到的独立 `llm` 文件。

## 六、Qwen3-VL 多输出适配

这是本次部署中最关键的修改点。

原始 Demo 主要按照 Qwen2-VL 的输出形式编写，默认多个输出具有相同的尺寸。但是查询 Qwen3-VL 的 RKNN 模型后，实际输出如下：

```text
输入：
pixel: [1, 448, 448, 3]

输出 0：
input.207: [784, 1024]

输出 1：
4649: [196, 2048]

输出 2：
1498: [196, 2048]

输出 3：
2549: [196, 2048]

输出 4：
3600: [196, 2048]
```

可以看到，Qwen3-VL 有 5 个输出，并且输出形状不一致。

如果继续使用 Qwen2-VL 的固定计算方式：

```cpp
float img_vec[
    model_image_token *
    model_embed_size *
    output_num
];
```

会产生以下问题：

1. 根据第一个输出错误推断图像 token 数量；
2. 在栈上申请较大的变长数组，可能造成栈溢出；
3. 按统一形状拷贝不同输出，造成越界读取或错误的图像特征。

本次修改为：

- 统计所有输出的真实 `n_elems`；
- 使用堆内存申请图像特征缓存；
- 按每个输出的实际 `size` 依次拷贝；
- 根据 Qwen3-VL 的输出识别图像 token 数量。

最终查询结果：

```text
output num   = 5
output elems = 2408448
image token  = 196
embed size   = 2048
```

示意代码如下：

```cpp
int output_elems = 0;

for (int i = 0; i < io_num.n_output; ++i) {
    output_elems += output_attrs[i].n_elems;
}

float* img_vec = static_cast<float*>(
    malloc(output_elems * sizeof(float))
);
```

输出拷贝时使用每个输出的真实大小：

```cpp
float* out_cursor = out_result;

for (int i = 0; i < io_num.n_output; ++i) {
    memcpy(out_cursor, outputs[i].buf, outputs[i].size);
    out_cursor += outputs[i].size / sizeof(float);
}
```

## 七、运行 Demo

先设置运行库路径：

```bash
cd examples/multimodal_model_demo/deploy
export LD_LIBRARY_PATH=./install/demo_Linux_aarch64/lib
```

先单独测试视觉编码器：

```bash
./install/demo_Linux_aarch64/imgenc \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/demo.jpg \
  1
```

参数分别是：

```text
RKNN 模型路径
输入图片路径
NPU 核心数量
```

运行完整多模态 Demo：

```bash
./install/demo_Linux_aarch64/demo \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/demo.jpg \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rknn/qwen3-vl_vision_rk3588.rknn \
  /home/cat/rknn-llm-main/examples/multimodal_model_demo/data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm \
  256 \
  4096 \
  1 \
  rk3588 \
  "<|vision_start|>" \
  "<|vision_end|>" \
  "<|image_pad|>"
```

参数说明：

```text
第 1 个参数：输入图片
第 2 个参数：vision RKNN 模型
第 3 个参数：LLM RKLLM 模型
第 4 个参数：max_new_tokens
第 5 个参数：max_context_len
第 6 个参数：RKNN NPU 核心数量
第 7 个参数：平台名称
第 8 个参数：image start token
第 9 个参数：image end token
第 10 个参数：image content token
```

Qwen3-VL 使用的图像特殊 token 为：

```text
<|vision_start|>
<|vision_end|>
<|image_pad|>
```

## 八、使用 ADB 推送到开发板

如果在 PC 上交叉编译，可以将产物推送到开发板：

```bash
adb push ./install/demo_Linux_aarch64 /data
```

推送模型：

```bash
adb push ./data/rknn/qwen3-vl_vision_rk3588.rknn /data/models
adb push ./data/rkllm/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm /data/models
```

进入开发板：

```bash
adb shell
cd /data/demo_Linux_aarch64
export LD_LIBRARY_PATH=./lib
```

运行时使用绝对模型路径最稳妥：

```bash
./demo \
  /data/demo_Linux_aarch64/demo.jpg \
  /data/models/qwen3-vl_vision_rk3588.rknn \
  /data/models/qwen3-vl-2b-instruct_w8a8_rk3588.rkllm \
  256 4096 1 rk3588 \
  "<|vision_start|>" \
  "<|vision_end|>" \
  "<|image_pad|>"
```

## 九、图片问答和 `<image>` 标记

程序启动后会显示预置问题：

```text
[0] <image>What is in the image?
[1] <image>这张图片中有什么？
```

输入 `1` 后，程序会自动替换成：

```text
<image>这张图片中有什么？
```

也可以直接输入：

```text
<image>请详细描述图片中的内容。
```

必须注意，下面两条请求不是同一种类型：

```text
这张图片是什么？有什么关键信息？
```

```text
<image>这张图片是什么？有什么关键信息？
```

当前 C++ Demo 通过是否包含 `<image>` 判断请求类型：

- 包含 `<image>`：使用 `RKLLM_INPUT_MULTIMODAL`，会传入图像特征；
- 不包含 `<image>`：使用 `RKLLM_INPUT_PROMPT`，属于纯文本请求。

如果不加 `<image>`，模型没有收到图片特征，可能会回答“无法查看或分析图片”。

## 十、上下文记忆

当前 Demo 中的配置通常是：

```cpp
rkllm_infer_params.keep_history = 0;
```

这表示每次请求不保留之前的对话上下文，因此连续提问时，模型可能不知道上一轮对话内容。

如果需要开启上下文，可以改为：

```cpp
rkllm_infer_params.keep_history = 1;
```

开启后，程序会保留历史对话，但历史内容会占用 `max_context_len`。本次配置为：

```text
max_context_len = 4096
```

当对话过长时，可以输入：

```text
clear
```

清理 KV Cache，然后继续对话。

正常退出程序建议输入：

```text
exit
```

不要使用 `Ctrl+Z` 退出。`Ctrl+Z` 只是挂起程序，可能留下 stopped 后台任务。若已经挂起，可以执行：

```bash
jobs
fg
```

回到程序后输入 `exit`，或者使用：

```bash
kill %1
```

## 十一、使用 Qwen3-VL 进行 OCR

Qwen3-VL 可以完成基础图片文字识别，不需要额外安装 OCR 引擎。

推荐提示词：

```text
<image>请识别图片中的所有文字，按照从上到下、从左到右的顺序逐字输出，不要补充图片中不存在的内容。
```

保持原有换行格式：

```text
<image>请提取图片中的文字，并尽量保持原有的换行和段落格式。
```

识别表格：

```text
<image>请识别图片中的表格内容，并按照 Markdown 表格格式输出。无法确认的内容请标记为“无法识别”。
```

如果希望做成预置问题，可以在 `main.cpp` 中增加：

```cpp
pre_input.push_back(
    "<image>请识别图片中的所有文字，"
    "按从上到下、从左到右逐字输出，"
    "不要猜测图片中不存在的内容。"
);
```

当前视觉模型输入固定为 `448 × 448`，因此小字体、远距离文字和复杂表格的识别效果可能有限。

如果需要更高精度 OCR，可以采用：

```text
文字区域检测/裁剪
        ↓
图片放大
        ↓
专用 OCR 模型
        ↓
Qwen3-VL 进行语义整理
```

Qwen3-VL 更适合图片理解、场景描述和图文问答。对于要求逐字、逐字符准确识别的工业 OCR 场景，建议搭配 PaddleOCR、PP-OCR 等专用 OCR 模型。

## 十二、常见问题

### 1. 编译器路径不存在

原因是官方脚本写死了其他机器上的交叉编译器路径。

解决方法：

```bash
which aarch64-linux-gnu-gcc
which aarch64-linux-gnu-g++
```

然后修改 `build-linux.sh`。

### 2. `image_enc.h: not a directory`

原因是 CMake 把头文件路径当成了 include 目录。

错误写法：

```cmake
include_directories(src/image_enc.h ${LIBRKNNRT_INCLUDES})
```

正确写法：

```cmake
include_directories(src ${LIBRKNNRT_INCLUDES})
```

### 3. `imgenc` 启动后段错误

如果 Qwen3-VL RKNN 模型有多个不同形状的输出，不能继续使用 Qwen2-VL 的固定输出假设。

需要查询每个输出的：

```text
n_dims
dims
n_elems
size
```

并根据每个输出的实际大小申请和拷贝内存。

### 4. 模型回答无法查看图片

检查输入是否包含：

```text
<image>
```

例如：

```text
<image>请描述这张图片。
```

没有 `<image>` 时，当前 Demo 会将请求作为纯文本处理。

### 5. 对话没有上下文

检查：

```cpp
rkllm_infer_params.keep_history
```

如果设置为 `0`，每轮对话不会保留历史；改成 `1` 后才能使用连续上下文。

## 十三、最终测试结果

本次部署最终验证结果：

```text
RKLLM 初始化成功
RKNN 初始化成功
视觉模型推理成功
图像 token 数量：196
图片问答成功
```

示例回答：

```text
The image shows a scene of an astronaut on the moon,
wearing a spacesuit and holding a green bottle of beer.
```

## 十四、总结

本次部署的关键点如下：

1. 修改 `build-linux.sh`，使用实际可用的 `aarch64-linux-gnu-gcc/g++`；
2. Qwen3-VL 不能直接照搬 Qwen2-VL 的视觉输出处理逻辑；
3. Qwen3-VL vision RKNN 存在多个不同形状的输出，需要按真实大小处理；
4. 图像问答输入必须包含 `<image>`；
5. `keep_history=0` 时没有上下文记忆，改成 `1` 后可以连续对话；
6. `inputs.json` 和 `llm_inputs.json` 只用于量化校准，板端运行不依赖它们；
7. Qwen3-VL 可以进行基础 OCR，但高精度 OCR 建议使用专用 OCR 模型。

## 参考资料

- Rockchip RKNN-LLM 官方示例代码
- Rockchip RKLLM SDK 文档
- Qwen3-VL 官方模型说明
- 本次实际使用的 RK3588 开发板、Runtime 和模型文件

本文基于实际开发板环境整理，编译器路径、Runtime 版本和模型文件路径需要根据实际环境调整。

建议 CSDN 标签：

```text
RK3588、Qwen3-VL、RKNN、RKLLM、多模态大模型、边缘计算、OCR、嵌入式 AI
```