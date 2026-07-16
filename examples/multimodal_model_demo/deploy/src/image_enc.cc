#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include "image_enc.h"

static void dump_tensor_attr(rknn_tensor_attr* attr)
{
    printf("  index=%d, name=%s, n_dims=%d, dims=[%d, %d, %d, %d], n_elems=%d, size=%d, fmt=%s, type=%s, qnt_type=%s, "
            "zp=%d, scale=%f\n",
            attr->index, attr->name, attr->n_dims, attr->dims[0], attr->dims[1], attr->dims[2], attr->dims[3],
            attr->n_elems, attr->size, get_format_string(attr->fmt), get_type_string(attr->type),
            get_qnt_type_string(attr->qnt_type), attr->zp, attr->scale);
    fflush(stdout);
}

static int select_npu_core(rknn_context ctx, const int core_num)
{
    printf("===the core num is %d===\n", core_num);
    fflush(stdout);

    if (core_num == 2) {
        return rknn_set_core_mask(ctx, RKNN_NPU_CORE_0_1);
    }
    if (core_num == 3) {
        return rknn_set_core_mask(ctx, RKNN_NPU_CORE_0_1_2);
    }
    return rknn_set_core_mask(ctx, RKNN_NPU_CORE_AUTO);
}

static int set_image_embed_shape(rknn_app_context_t* app_ctx)
{
    app_ctx->model_image_token = 0;
    app_ctx->model_embed_size = 0;
    app_ctx->model_output_elems = 0;

    int canonical_index = 0;
    int min_token_count = 0;
    for (int i = 0; i < app_ctx->io_num.n_output; i++) {
        rknn_tensor_attr* output = &app_ctx->output_attrs[i];
        app_ctx->model_output_elems += output->n_elems;

        if (output->n_dims >= 2 && output->dims[0] > 0 && output->dims[1] > 0) {
            if (min_token_count == 0 || output->dims[0] < min_token_count) {
                min_token_count = output->dims[0];
                canonical_index = i;
            }
        }
    }

    rknn_tensor_attr* canonical_output = &app_ctx->output_attrs[canonical_index];
    if (canonical_output->n_dims >= 2) {
        app_ctx->model_image_token = canonical_output->dims[0];
        app_ctx->model_embed_size = canonical_output->dims[1];
    }

    if (app_ctx->model_image_token <= 0 || app_ctx->model_embed_size <= 0 || app_ctx->model_output_elems <= 0) {
        printf("invalid output shape for image embedding\n");
        return -1;
    }

    printf("image token=%d, embed size=%d, output num=%d, output elems=%d, canonical output=%d\n",
        app_ctx->model_image_token, app_ctx->model_embed_size, app_ctx->io_num.n_output,
        app_ctx->model_output_elems, canonical_index);
    fflush(stdout);
    return 0;
}

static int set_image_input_shape(rknn_app_context_t* app_ctx)
{
    rknn_tensor_attr* input = &app_ctx->input_attrs[0];
    if (input->n_dims < 4) {
        printf("invalid input shape: n_dims=%d\n", input->n_dims);
        return -1;
    }

    if (input->fmt == RKNN_TENSOR_NCHW) {
        app_ctx->model_channel = input->dims[1];
        app_ctx->model_height  = input->dims[2];
        app_ctx->model_width   = input->dims[3];
    } else {
        app_ctx->model_height  = input->dims[1];
        app_ctx->model_width   = input->dims[2];
        app_ctx->model_channel = input->dims[3];
    }

    printf("model input height=%d, width=%d, channel=%d\n",
        app_ctx->model_height, app_ctx->model_width, app_ctx->model_channel);
    fflush(stdout);
    return 0;
}

int init_imgenc(const char* model_path, rknn_app_context_t* app_ctx, const int core_num)
{
    int ret;
    rknn_context ctx = 0;

    printf("[imgenc] init rknn from path: %s\n", model_path);
    fflush(stdout);
    ret = rknn_init(&ctx, (void*)model_path, 0, 0, NULL);
    printf("[imgenc] rknn_init returned: %d\n", ret);
    fflush(stdout);
    if (ret < 0) {
        printf("rknn_init fail! ret=%d\n", ret);
        return -1;
    }

    printf("[imgenc] query in/out num...\n");
    fflush(stdout);
    rknn_input_output_num io_num;
    memset(&io_num, 0, sizeof(io_num));
    ret = rknn_query(ctx, RKNN_QUERY_IN_OUT_NUM, &io_num, sizeof(io_num));
    printf("[imgenc] query in/out num returned: %d\n", ret);
    fflush(stdout);
    if (ret != RKNN_SUCC || io_num.n_input <= 0 || io_num.n_output <= 0) {
        printf("rknn_query in/out num fail! ret=%d, input=%d, output=%d\n", ret, io_num.n_input, io_num.n_output);
        rknn_destroy(ctx);
        return -1;
    }
    printf("model input num: %d, output num: %d\n", io_num.n_input, io_num.n_output);
    fflush(stdout);

    app_ctx->rknn_ctx = ctx;
    app_ctx->io_num = io_num;
    app_ctx->input_attrs = (rknn_tensor_attr*)calloc(io_num.n_input, sizeof(rknn_tensor_attr));
    app_ctx->output_attrs = (rknn_tensor_attr*)calloc(io_num.n_output, sizeof(rknn_tensor_attr));
    if (app_ctx->input_attrs == NULL || app_ctx->output_attrs == NULL) {
        printf("malloc tensor attrs failed\n");
        release_imgenc(app_ctx);
        return -1;
    }

    printf("input tensors:\n");
    fflush(stdout);
    for (int i = 0; i < io_num.n_input; i++) {
        app_ctx->input_attrs[i].index = i;
        printf("[imgenc] query input attr %d...\n", i);
        fflush(stdout);
        ret = rknn_query(ctx, RKNN_QUERY_INPUT_ATTR, &(app_ctx->input_attrs[i]), sizeof(rknn_tensor_attr));
        printf("[imgenc] query input attr %d returned: %d\n", i, ret);
        fflush(stdout);
        if (ret != RKNN_SUCC) {
            printf("rknn_query input attr fail! index=%d ret=%d\n", i, ret);
            release_imgenc(app_ctx);
            return -1;
        }
        dump_tensor_attr(&(app_ctx->input_attrs[i]));
    }

    printf("output tensors:\n");
    fflush(stdout);
    for (int i = 0; i < io_num.n_output; i++) {
        app_ctx->output_attrs[i].index = i;
        printf("[imgenc] query output attr %d...\n", i);
        fflush(stdout);
        ret = rknn_query(ctx, RKNN_QUERY_OUTPUT_ATTR, &(app_ctx->output_attrs[i]), sizeof(rknn_tensor_attr));
        printf("[imgenc] query output attr %d returned: %d\n", i, ret);
        fflush(stdout);
        if (ret != RKNN_SUCC) {
            printf("rknn_query output attr fail! index=%d ret=%d\n", i, ret);
            release_imgenc(app_ctx);
            return -1;
        }
        dump_tensor_attr(&(app_ctx->output_attrs[i]));
    }

    if (set_image_embed_shape(app_ctx) != 0 || set_image_input_shape(app_ctx) != 0) {
        release_imgenc(app_ctx);
        return -1;
    }

    printf("[imgenc] set npu core...\n");
    fflush(stdout);
    ret = select_npu_core(ctx, core_num);
    printf("[imgenc] rknn_set_core_mask returned: %d\n", ret);
    fflush(stdout);
    if (ret < 0) {
        printf("rknn_set_core_mask fail! ret=%d\n", ret);
        release_imgenc(app_ctx);
        return -1;
    }

    return 0;
}

int release_imgenc(rknn_app_context_t* app_ctx)
{
    if (app_ctx->input_attrs != NULL) {
        free(app_ctx->input_attrs);
        app_ctx->input_attrs = NULL;
    }
    if (app_ctx->output_attrs != NULL) {
        free(app_ctx->output_attrs);
        app_ctx->output_attrs = NULL;
    }
    if (app_ctx->rknn_ctx != 0) {
        rknn_destroy(app_ctx->rknn_ctx);
        app_ctx->rknn_ctx = 0;
    }
    return 0;
}

int run_imgenc(rknn_app_context_t* app_ctx, void* img_data, float* out_result)
{
    int ret;
    rknn_input inputs[1];
    rknn_output* outputs = (rknn_output*)calloc(app_ctx->io_num.n_output, sizeof(rknn_output));
    if (outputs == NULL) {
        printf("malloc rknn outputs failed\n");
        return -1;
    }

    memset(inputs, 0, sizeof(inputs));

    inputs[0].index = 0;
    inputs[0].type  = RKNN_TENSOR_UINT8;
    inputs[0].fmt   = RKNN_TENSOR_NHWC;
    inputs[0].size  = app_ctx->model_width * app_ctx->model_height * app_ctx->model_channel;
    inputs[0].buf   = img_data;

    ret = rknn_inputs_set(app_ctx->rknn_ctx, 1, inputs);
    if (ret < 0) {
        printf("rknn_input_set fail! ret=%d\n", ret);
        free(outputs);
        return -1;
    }

    ret = rknn_run(app_ctx->rknn_ctx, nullptr);
    if (ret < 0) {
        printf("rknn_run fail! ret=%d\n", ret);
        free(outputs);
        return -1;
    }

    for (int j = 0; j < app_ctx->io_num.n_output; j++) {
        outputs[j].want_float = 1;
    }
    ret = rknn_outputs_get(app_ctx->rknn_ctx, app_ctx->io_num.n_output, outputs, NULL);
    if (ret < 0) {
        printf("rknn_outputs_get fail! ret=%d\n", ret);
        free(outputs);
        return ret;
    }

    float* out_cursor = out_result;
    for (int j = 0; j < app_ctx->io_num.n_output; j++) {
        memcpy(out_cursor, outputs[j].buf, outputs[j].size);
        out_cursor += outputs[j].size / sizeof(float);
    }

    rknn_outputs_release(app_ctx->rknn_ctx, app_ctx->io_num.n_output, outputs);
    free(outputs);

    return ret;
}