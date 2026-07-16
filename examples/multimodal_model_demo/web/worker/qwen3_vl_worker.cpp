// Copyright (c) 2025 by Rockchip Electronics Co., Ltd. All Rights Reserved.
//
// Licensed under the Apache License, Version 2.0.

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include <arpa/inet.h>
#include <fcntl.h>
#include <opencv2/opencv.hpp>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <unistd.h>

#include "image_enc.h"
#include "rkllm.h"

namespace {

constexpr uint8_t kOpChat = 1;
constexpr uint8_t kOpReset = 2;
constexpr uint8_t kOpPing = 3;
constexpr uint8_t kOpToolResult = 4;

constexpr uint8_t kEventToken = 1;
constexpr uint8_t kEventDone = 2;
constexpr uint8_t kEventError = 3;
constexpr uint8_t kEventReset = 4;
constexpr uint8_t kEventPong = 5;

constexpr uint32_t kMaxFrameSize = 16U * 1024U * 1024U;
constexpr uint32_t kMaxPromptSize = 64U * 1024U;
constexpr uint32_t kMaxPathSize = 4096U;

// Keep the model-facing contract small. The executor, not the model, owns paths and processes.
constexpr const char* kToolSystemPrompt =
    "你是运行在 RK3588 开发板上的本地助手。理解用户的自然语言意图。"
    "当用户明确要求播放音乐时，调用 play_music；当用户要求停止音乐时，调用 stop_music。"
    "歌曲名称只填写用户提到的名称，不要编造路径、Shell 命令或其他工具。"
    "如果用户没有提出音乐控制需求，就正常回答，不要调用工具。";
constexpr const char* kFunctionTools =
    R"([{"type":"function","function":{"name":"play_music","description":"播放用户指定的音乐。用户可以只说歌曲名，也可以使用播放、放一首、来点音乐等自然表达。","parameters":{"type":"object","properties":{"name":{"type":"string","description":"歌曲名称，可包含或不包含音频扩展名；不要填写路径。"}},"required":["name"]}}},{"type":"function","function":{"name":"stop_music","description":"停止当前正在播放的音乐。","parameters":{"type":"object","properties":{},"additionalProperties":false}}}])";
constexpr const char* kToolResponseTag = "<tool_response>";

volatile std::sig_atomic_t g_stop = 0;

void handle_signal(int) {
    g_stop = 1;
}

bool send_all(int fd, const void* data, size_t size) {
    const char* cursor = static_cast<const char*>(data);
    while (size > 0) {
        const ssize_t sent = send(fd, cursor, size, MSG_NOSIGNAL);
        if (sent < 0) {
            if (errno == EINTR) {
                continue;
            }
            return false;
        }
        if (sent == 0) {
            return false;
        }
        cursor += sent;
        size -= static_cast<size_t>(sent);
    }
    return true;
}

bool receive_all(int fd, void* data, size_t size) {
    char* cursor = static_cast<char*>(data);
    while (size > 0) {
        const ssize_t received = recv(fd, cursor, size, 0);
        if (received < 0) {
            if (errno == EINTR) {
                continue;
            }
            return false;
        }
        if (received == 0) {
            return false;
        }
        cursor += received;
        size -= static_cast<size_t>(received);
    }
    return true;
}

bool send_frame(int fd, uint8_t event, const std::string& body) {
    const uint64_t frame_size = static_cast<uint64_t>(body.size()) + 1U;
    if (frame_size > kMaxFrameSize) {
        return false;
    }

    const uint32_t network_size = htonl(static_cast<uint32_t>(frame_size));
    if (!send_all(fd, &network_size, sizeof(network_size))) {
        return false;
    }
    if (!send_all(fd, &event, sizeof(event))) {
        return false;
    }
    return body.empty() || send_all(fd, body.data(), body.size());
}

bool receive_frame(int fd, std::vector<uint8_t>* payload) {
    uint32_t network_size = 0;
    if (!receive_all(fd, &network_size, sizeof(network_size))) {
        return false;
    }

    const uint32_t frame_size = ntohl(network_size);
    if (frame_size == 0 || frame_size > kMaxFrameSize) {
        return false;
    }

    payload->resize(frame_size);
    return receive_all(fd, payload->data(), payload->size());
}

bool read_u32(const std::vector<uint8_t>& payload, size_t* offset, uint32_t* value) {
    if (*offset + sizeof(uint32_t) > payload.size()) {
        return false;
    }

    uint32_t network_value = 0;
    std::memcpy(&network_value, payload.data() + *offset, sizeof(network_value));
    *offset += sizeof(network_value);
    *value = ntohl(network_value);
    return true;
}

bool read_bytes(const std::vector<uint8_t>& payload,
               size_t* offset,
               uint32_t size,
               std::string* value) {
    if (*offset + size > payload.size()) {
        return false;
    }

    value->assign(reinterpret_cast<const char*>(payload.data() + *offset), size);
    *offset += size;
    return true;
}

bool send_error(int fd, const std::string& message) {
    return send_frame(fd, kEventError, message);
}

cv::Mat expand_to_square(const cv::Mat& image, const cv::Scalar& background_color) {
    if (image.cols == image.rows) {
        return image.clone();
    }

    const int size = std::max(image.cols, image.rows);
    cv::Mat result(size, size, image.type(), background_color);
    const int x_offset = (size - image.cols) / 2;
    const int y_offset = (size - image.rows) / 2;
    image.copyTo(result(cv::Rect(x_offset, y_offset, image.cols, image.rows)));
    return result;
}

struct Engine {
    LLMHandle llm = nullptr;
    rknn_app_context_t image_encoder{};
    bool image_encoder_ready = false;
};

struct RequestStream {
    int client_fd = -1;
    bool terminal = false;
};

int result_callback(RKLLMResult* result, void* userdata, LLMCallState state) {
    RequestStream* stream = static_cast<RequestStream*>(userdata);
    if (stream == nullptr) {
        return 0;
    }

    if (state == RKLLM_RUN_NORMAL && result != nullptr && result->text != nullptr) {
        if (!send_frame(stream->client_fd, kEventToken, result->text)) {
            // The worker finishes the current inference even if the browser disconnects.
            stream->terminal = true;
        }
        return 0;
    }

    if (state == RKLLM_RUN_FINISH) {
        stream->terminal = true;
        send_frame(stream->client_fd, kEventDone, "");
        return 0;
    }

    if (state == RKLLM_RUN_ERROR) {
        stream->terminal = true;
        send_error(stream->client_fd, "RKLLM inference failed");
    }
    return 0;
}

bool configure_engine(Engine* engine,
                      const std::string& encoder_path,
                      const std::string& llm_path,
                      int max_new_tokens,
                      int max_context_len,
                      int core_num,
                      const std::string& platform) {
    RKLLMParam param = rkllm_createDefaultParam();
    param.model_path = llm_path.c_str();
    param.top_k = 1;
    param.max_new_tokens = max_new_tokens;
    param.max_context_len = max_context_len;
    param.skip_special_token = true;
    param.is_async = false;
    param.extend_param.base_domain_id =
        (platform == "rk3588" || platform == "rk3576") ? 1 : 0;

    RKLLMCallback callback{};
    callback.result_callback = result_callback;
    if (rkllm_init(&engine->llm, &param, &callback) != 0) {
        std::cerr << "rkllm_init failed" << std::endl;
        return false;
    }

    if (rkllm_set_function_tools(
            engine->llm, kToolSystemPrompt, kFunctionTools, kToolResponseTag) != 0) {
        std::cerr << "rkllm_set_function_tools failed" << std::endl;
        rkllm_destroy(engine->llm);
        engine->llm = nullptr;
        return false;
    }

    if (init_imgenc(encoder_path.c_str(), &engine->image_encoder, core_num) != 0) {
        std::cerr << "init_imgenc failed" << std::endl;
        rkllm_destroy(engine->llm);
        engine->llm = nullptr;
        return false;
    }
    engine->image_encoder_ready = true;
    return true;
}

void destroy_engine(Engine* engine) {
    if (engine->image_encoder_ready) {
        release_imgenc(&engine->image_encoder);
        engine->image_encoder_ready = false;
    }
    if (engine->llm != nullptr) {
        rkllm_destroy(engine->llm);
        engine->llm = nullptr;
    }
}

bool run_generation(Engine* engine, int client_fd, RKLLMInput* input) {
    RKLLMInferParam infer_params{};
    infer_params.mode = RKLLM_INFER_GENERATE;
    infer_params.keep_history = 1;

    RequestStream stream;
    stream.client_fd = client_fd;
    stream.terminal = false;
    const int ret = rkllm_run(engine->llm, input, &infer_params, &stream);
    if (ret != 0 && !stream.terminal) {
        send_error(client_fd, "RKLLM request failed");
        return false;
    }
    if (ret == 0 && !stream.terminal) {
        stream.terminal = true;
        send_frame(client_fd, kEventDone, "");
    }
    return ret == 0;
}

bool run_tool_result(Engine* engine, int client_fd, const std::string& result) {
    const std::string tool_payload = "[" + result + "]";
    RKLLMInput input{};
    input.role = "tool";
    input.input_type = RKLLM_INPUT_PROMPT;
    input.prompt_input = tool_payload.c_str();
    return run_generation(engine, client_fd, &input);
}

bool run_chat(Engine* engine,
              int client_fd,
              const std::string& image_path,
              const std::string& prompt) {
    if (prompt.empty()) {
        send_error(client_fd, "Prompt cannot be empty");
        return false;
    }

    RKLLMInput input{};
    input.role = "user";

    std::string multimodal_prompt;
    std::vector<float> image_embedding;
    cv::Mat resized_image;

    if (image_path.empty()) {
        input.input_type = RKLLM_INPUT_PROMPT;
        input.prompt_input = prompt.c_str();
    } else {
        cv::Mat image = cv::imread(image_path, cv::IMREAD_COLOR);
        if (image.empty()) {
            send_error(client_fd, "Unable to decode uploaded image");
            return false;
        }

        cv::cvtColor(image, image, cv::COLOR_BGR2RGB);
        cv::Mat square_image = expand_to_square(image, cv::Scalar(127.5, 127.5, 127.5));
        cv::resize(square_image,
                   resized_image,
                   cv::Size(engine->image_encoder.model_width,
                            engine->image_encoder.model_height),
                   0,
                   0,
                   cv::INTER_LINEAR);

        image_embedding.resize(static_cast<size_t>(engine->image_encoder.model_output_elems));
        if (run_imgenc(&engine->image_encoder, resized_image.data, image_embedding.data()) != 0) {
            send_error(client_fd, "Image encoder inference failed");
            return false;
        }

        multimodal_prompt = prompt;
        if (multimodal_prompt.find("<image>") == std::string::npos) {
            multimodal_prompt = "<image>" + multimodal_prompt;
        }

        input.input_type = RKLLM_INPUT_MULTIMODAL;
        input.multimodal_input.prompt = const_cast<char*>(multimodal_prompt.c_str());
        input.multimodal_input.image.image_embed = image_embedding.data();
        input.multimodal_input.image.n_image_tokens =
            static_cast<size_t>(engine->image_encoder.model_image_token);
        input.multimodal_input.image.n_image = 1;
        input.multimodal_input.image.image_start = "<|vision_start|>";
        input.multimodal_input.image.image_end = "<|vision_end|>";
        input.multimodal_input.image.image_content = "<|image_pad|>";
        input.multimodal_input.image.image_width =
            static_cast<size_t>(engine->image_encoder.model_width);
        input.multimodal_input.image.image_height =
            static_cast<size_t>(engine->image_encoder.model_height);
    }

    return run_generation(engine, client_fd, &input);
}

bool handle_request(Engine* engine, int client_fd, const std::vector<uint8_t>& payload) {
    if (payload.empty()) {
        send_error(client_fd, "Empty worker request");
        return false;
    }

    const uint8_t operation = payload[0];
    if (operation == kOpPing) {
        return send_frame(client_fd, kEventPong, "ready");
    }

    if (operation == kOpReset) {
        const int ret = rkllm_clear_kv_cache(engine->llm, 1, nullptr, nullptr);
        if (ret != 0) {
            send_error(client_fd, "Unable to clear conversation context");
            return false;
        }
        return send_frame(client_fd, kEventReset, "ok");
    }

    if (operation != kOpChat && operation != kOpToolResult) {
        send_error(client_fd, "Unknown worker operation");
        return false;
    }

    size_t offset = 1;
    uint32_t path_size = 0;
    uint32_t prompt_size = 0;
    std::string image_path;
    std::string prompt;
    if (!read_u32(payload, &offset, &path_size) ||
        !read_u32(payload, &offset, &prompt_size) ||
        path_size > kMaxPathSize ||
        prompt_size > kMaxPromptSize ||
        !read_bytes(payload, &offset, path_size, &image_path) ||
        !read_bytes(payload, &offset, prompt_size, &prompt) ||
        offset != payload.size() ||
        (operation == kOpToolResult && path_size != 0)) {
        send_error(client_fd, "Malformed worker request");
        return false;
    }

    if (operation == kOpToolResult) {
        return run_tool_result(engine, client_fd, prompt);
    }
    return run_chat(engine, client_fd, image_path, prompt);
}

int create_server_socket(const std::string& socket_path) {
    unlink(socket_path.c_str());

    const int server_fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (server_fd < 0) {
        std::perror("socket");
        return -1;
    }

    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    if (socket_path.size() >= sizeof(address.sun_path)) {
        std::cerr << "worker socket path is too long" << std::endl;
        close(server_fd);
        return -1;
    }
    std::strncpy(address.sun_path, socket_path.c_str(), sizeof(address.sun_path) - 1);

    if (bind(server_fd,
             reinterpret_cast<const sockaddr*>(&address),
             sizeof(address)) < 0) {
        std::perror("bind");
        close(server_fd);
        return -1;
    }
    chmod(socket_path.c_str(), S_IRUSR | S_IWUSR);

    if (listen(server_fd, 1) < 0) {
        std::perror("listen");
        close(server_fd);
        unlink(socket_path.c_str());
        return -1;
    }
    return server_fd;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::cerr << "Usage: " << argv[0]
                  << " <vision.rknn> <language.rkllm> <socket>"
                  << " [max_new_tokens] [max_context_len] [core_num] [platform]"
                  << std::endl;
        return 2;
    }

    const std::string encoder_path = argv[1];
    const std::string llm_path = argv[2];
    const std::string socket_path = argv[3];
    const int max_new_tokens = argc > 4 ? std::atoi(argv[4]) : 256;
    const int max_context_len = argc > 5 ? std::atoi(argv[5]) : 4096;
    const int core_num = argc > 6 ? std::atoi(argv[6]) : 1;
    const std::string platform = argc > 7 ? argv[7] : "rk3588";

    if (platform != "rk3588" && platform != "rk3576" &&
        platform != "rk3562" && platform != "rv1126b") {
        std::cerr << "Unsupported platform: " << platform << std::endl;
        return 2;
    }

    std::signal(SIGINT, handle_signal);
    std::signal(SIGTERM, handle_signal);
    std::signal(SIGPIPE, SIG_IGN);

    Engine engine;
    if (!configure_engine(&engine,
                          encoder_path,
                          llm_path,
                          max_new_tokens,
                          max_context_len,
                          core_num,
                          platform)) {
        destroy_engine(&engine);
        return 1;
    }

    const int server_fd = create_server_socket(socket_path);
    if (server_fd < 0) {
        destroy_engine(&engine);
        return 1;
    }

    std::cout << "qwen3_vl_worker ready" << std::endl;
    while (!g_stop) {
        struct pollfd server_poll{};
        server_poll.fd = server_fd;
        server_poll.events = POLLIN;
        const int poll_result = poll(&server_poll, 1, 250);
        if (g_stop) {
            break;
        }
        if (poll_result < 0) {
            if (errno == EINTR) {
                continue;
            }
            std::perror("poll");
            break;
        }
        if (poll_result == 0 || (server_poll.revents & POLLIN) == 0) {
            continue;
        }

        const int client_fd = accept(server_fd, nullptr, nullptr);
        if (client_fd < 0) {
            if (errno == EINTR) {
                continue;
            }
            std::perror("accept");
            break;
        }

        std::vector<uint8_t> request;
        if (receive_frame(client_fd, &request)) {
            handle_request(&engine, client_fd, request);
        }
        shutdown(client_fd, SHUT_RDWR);
        close(client_fd);
    }

    close(server_fd);
    unlink(socket_path.c_str());
    destroy_engine(&engine);
    return 0;
}