#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <unistd.h>
#include <vector>

#include <opencv2/opencv.hpp>

#include "image_enc.h"
#include "rkllm.h"

namespace {

const char* kVisionModelName = "qwen3-vl_vision_rk3588.rknn";
const char* kLanguageModelName = "qwen3-vl-2b-instruct_w8a8_rk3588.rkllm";
const char* kPlatePrompt =
    "<image>识别图片中的车牌文字。仅输出车牌号码本身，不要解释、不要标点、不要前后缀；"
    "没有清晰可辨的车牌时不输出任何字符。";

LLMHandle g_llm_handle = nullptr;
std::string g_output;

struct ModelPaths {
    std::string vision;
    std::string language;
};

bool file_exists(const std::string& path)
{
    return access(path.c_str(), R_OK) == 0;
}

std::string dirname(const std::string& path)
{
    const std::string::size_type separator = path.find_last_of('/');
    return separator == std::string::npos ? "." : path.substr(0, separator);
}

std::string executable_dir()
{
    char path[4096] = {};
    const ssize_t length = readlink("/proc/self/exe", path, sizeof(path) - 1);
    return length > 0 ? dirname(std::string(path, length)) : "";
}

std::vector<std::string> model_roots()
{
    std::vector<std::string> roots = {"data", "../data"};
    std::string directory = executable_dir();
    for (int depth = 0; !directory.empty() && depth < 6; ++depth) {
        roots.push_back(directory + "/../data");
        directory = dirname(directory);
    }
    return roots;
}

bool resolve_model_paths(ModelPaths* paths)
{
    const char* vision_override = std::getenv("PLATE_OCR_VISION_MODEL");
    const char* language_override = std::getenv("PLATE_OCR_LLM_MODEL");
    if (vision_override != nullptr || language_override != nullptr) {
        if (vision_override == nullptr || language_override == nullptr) {
            std::fprintf(stderr, "PLATE_OCR_VISION_MODEL and PLATE_OCR_LLM_MODEL must be set together\n");
            return false;
        }
        paths->vision = vision_override;
        paths->language = language_override;
        if (file_exists(paths->vision) && file_exists(paths->language)) {
            return true;
        }
        std::fprintf(stderr, "configured OCR model file is not readable\n");
        return false;
    }

    const std::vector<std::string> roots = model_roots();
    for (std::vector<std::string>::const_iterator root = roots.begin(); root != roots.end(); ++root) {
        const std::string vision = *root + "/rknn/" + kVisionModelName;
        const std::string language = *root + "/rkllm/" + kLanguageModelName;
        if (file_exists(vision) && file_exists(language)) {
            paths->vision = vision;
            paths->language = language;
            return true;
        }
    }

    std::fprintf(stderr, "OCR models not found; set PLATE_OCR_VISION_MODEL and PLATE_OCR_LLM_MODEL\n");
    return false;
}

std::string trim(const std::string& value)
{
    const std::string whitespace = " \t\r\n";
    const std::string::size_type first = value.find_first_not_of(whitespace);
    if (first == std::string::npos) {
        return "";
    }
    return value.substr(first, value.find_last_not_of(whitespace) - first + 1);
}

int collect_result(RKLLMResult* result, void*, LLMCallState state)
{
    if (state == RKLLM_RUN_NORMAL && result != nullptr && result->text != nullptr) {
        g_output += result->text;
    }
    if (state == RKLLM_RUN_ERROR) {
        std::fprintf(stderr, "rkllm inference failed\n");
    }
    return 0;
}

void release_resources(rknn_app_context_t* image_encoder, float* image_embedding)
{
    if (image_embedding != nullptr) {
        std::free(image_embedding);
    }
    release_imgenc(image_encoder);
    if (g_llm_handle != nullptr) {
        rkllm_destroy(g_llm_handle);
        g_llm_handle = nullptr;
    }
}

cv::Mat prepare_image(const char* image_path, const rknn_app_context_t& image_encoder)
{
    cv::Mat image = cv::imread(image_path);
    if (image.empty()) {
        return image;
    }

    cv::cvtColor(image, image, cv::COLOR_BGR2RGB);
    const int size = std::max(image.cols, image.rows);
    cv::Mat square(size, size, image.type(), cv::Scalar(127.5, 127.5, 127.5));
    image.copyTo(square(cv::Rect((size - image.cols) / 2, (size - image.rows) / 2, image.cols, image.rows)));

    cv::Mat resized;
    cv::resize(square, resized, cv::Size(image_encoder.model_width, image_encoder.model_height), 0, 0, cv::INTER_LINEAR);
    return resized;
}

}  // namespace

int main(int argc, char** argv)
{
    if (argc != 2) {
        std::fprintf(stderr, "Usage: %s IMAGE_PATH\n", argv[0]);
        return 2;
    }

    ModelPaths model_paths;
    if (!resolve_model_paths(&model_paths)) {
        return 2;
    }

    // RKNN/RKLLM emit runtime diagnostics to stdout. Keep it separate from the machine-readable result.
    const int result_stdout = dup(STDOUT_FILENO);
    if (result_stdout == -1 || dup2(STDERR_FILENO, STDOUT_FILENO) == -1) {
        std::fprintf(stderr, "failed to redirect runtime logs: %s\n", std::strerror(errno));
        return 2;
    }

    int exit_code = 1;
    rknn_app_context_t image_encoder = {};
    float* image_embedding = nullptr;

    RKLLMParam parameter = rkllm_createDefaultParam();
    parameter.model_path = model_paths.language.c_str();
    parameter.top_k = 1;
    parameter.top_p = 1.0F;
    parameter.temperature = 0.0F;
    parameter.max_new_tokens = 16;
    parameter.max_context_len = 4096;
    parameter.skip_special_token = true;
    parameter.extend_param.base_domain_id = 1;

    RKLLMCallback callback = {};
    callback.result_callback = collect_result;
    if (rkllm_init(&g_llm_handle, &parameter, &callback) != 0) {
        std::fprintf(stderr, "failed to load language model\n");
        goto finish;
    }

    if (init_imgenc(model_paths.vision.c_str(), &image_encoder, 1) != 0) {
        std::fprintf(stderr, "failed to load vision model\n");
        goto finish;
    }

    {
        cv::Mat image = prepare_image(argv[1], image_encoder);
        if (image.empty()) {
            std::fprintf(stderr, "failed to read image: %s\n", argv[1]);
            goto finish;
        }

        image_embedding = static_cast<float*>(std::calloc(image_encoder.model_output_elems, sizeof(float)));
        if (image_embedding == nullptr) {
            std::fprintf(stderr, "failed to allocate image embedding\n");
            goto finish;
        }
        if (run_imgenc(&image_encoder, image.data, image_embedding) != 0) {
            std::fprintf(stderr, "image encoding failed\n");
            goto finish;
        }
    }

    {
        RKLLMInput input = {};
        input.input_type = RKLLM_INPUT_MULTIMODAL;
        input.role = "user";
        input.multimodal_input.prompt = const_cast<char*>(kPlatePrompt);
        input.multimodal_input.image.image_embed = image_embedding;
        input.multimodal_input.image.n_image_tokens = image_encoder.model_image_token;
        input.multimodal_input.image.n_image = 1;
        input.multimodal_input.image.image_start = "<|vision_start|>";
        input.multimodal_input.image.image_end = "<|vision_end|>";
        input.multimodal_input.image.image_content = "<|image_pad|>";
        input.multimodal_input.image.image_width = image_encoder.model_width;
        input.multimodal_input.image.image_height = image_encoder.model_height;

        RKLLMInferParam infer_parameter = {};
        infer_parameter.mode = RKLLM_INFER_GENERATE;
        infer_parameter.keep_history = 0;
        if (rkllm_run(g_llm_handle, &input, &infer_parameter, nullptr) != 0) {
            std::fprintf(stderr, "language inference failed\n");
            goto finish;
        }
    }

    exit_code = 0;

finish:
    release_resources(&image_encoder, image_embedding);
    std::fflush(stdout);
    if (dup2(result_stdout, STDOUT_FILENO) == -1) {
        std::fprintf(stderr, "failed to restore stdout: %s\n", std::strerror(errno));
        exit_code = 1;
    }
    close(result_stdout);

    if (exit_code == 0) {
        const std::string plate_text = trim(g_output);
        if (!plate_text.empty()) {
            std::fwrite(plate_text.data(), 1, plate_text.size(), stdout);
        }
    }
    return exit_code;
}