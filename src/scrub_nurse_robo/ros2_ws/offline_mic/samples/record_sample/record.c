/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M2/NEW M2/M07
@filename: record.c
@brief: 录音功能模块
*************************************************************************************/

#include "record.h"

// 全局变量
int record_finish = 0;
int init_success = 1;

// 静态变量
static record_handle_t record = {0};
static int target_sample_rate = 16000;  // 目标采样率

// 录音参数
static record_params_t param = {
    .format = 2,    // S16_LE
    .channel = 1,   // 单声道
    .rate = 0       // 动态获取
};

// 设置目标采样率
void set_target_sample_rate(int rate)
{
    target_sample_rate = rate;
    printf("[Record] Target sample rate: %d Hz\n", target_sample_rate);
}

// 获取PCM格式
static snd_pcm_format_t get_pcm_format(record_params_t* params)
{
    if (!params) return SND_PCM_FORMAT_S16_LE;
    
    switch (params->format) {
        case 0: return SND_PCM_FORMAT_S8;
        case 1: return SND_PCM_FORMAT_U8;
        case 2: return SND_PCM_FORMAT_S16_LE;
        case 3: return SND_PCM_FORMAT_S16_BE;
        default: return SND_PCM_FORMAT_S16_LE;
    }
}

// 重采样函数
static int resample_audio(const short* input, int input_samples,
                          short** output, int* output_samples,
                          int channels, double ratio)
{
    SRC_STATE* src_state;
    SRC_DATA src_data;
    int error;
    
    src_state = src_new(SRC_SINC_FASTEST, channels, &error);
    if (!src_state) {
        printf("[Record] Resampler init error: %s\n", src_strerror(error));
        return -1;
    }
    
    int max_output_samples = (int)(input_samples * ratio) + 1024;
    
    float* input_float = (float*)malloc(input_samples * sizeof(float));
    float* output_float = (float*)malloc(max_output_samples * sizeof(float));
    
    if (!input_float || !output_float) {
        free(input_float);
        free(output_float);
        src_delete(src_state);
        return -1;
    }
    
    for (int i = 0; i < input_samples; i++) {
        input_float[i] = (float)input[i] / 32768.0f;
    }
    
    *output = (short*)malloc(max_output_samples * sizeof(short));
    if (!*output) {
        free(input_float);
        free(output_float);
        src_delete(src_state);
        return -1;
    }
    
    src_data.data_in = input_float;
    src_data.data_out = output_float;
    src_data.input_frames = input_samples / channels;
    src_data.output_frames = max_output_samples / channels;
    src_data.src_ratio = ratio;
    src_data.end_of_input = 0;
    
    error = src_process(src_state, &src_data);
    
    if (error) {
        printf("[Record] Resampling error: %s\n", src_strerror(error));
        free(input_float);
        free(output_float);
        free(*output);
        src_delete(src_state);
        return -1;
    }
    
    *output_samples = src_data.output_frames_gen * channels;
    for (int i = 0; i < *output_samples; i++) {
        float sample = output_float[i] * 32768.0f;
        if (sample > 32767.0f) sample = 32767.0f;
        if (sample < -32768.0f) sample = -32768.0f;
        (*output)[i] = (short)sample;
    }
    
    free(input_float);
    free(output_float);
    src_delete(src_state);
    
    return 0;
}

// 初始化录音
static int record_init(record_handle_t* handle, record_params_t* params)
{
    if (!handle || !params) return -1;
    
    int err;
    unsigned int buffer_time, period_time;
    
    sleep(1);
    
    if (snd_pcm_open(&handle->pcm, RECORD_DEVICE_NAME, SND_PCM_STREAM_CAPTURE, 0) < 0) {
        fprintf(stderr, "[Record] Failed to open device: %s\n", RECORD_DEVICE_NAME);
        return -1;
    }
    
    snd_pcm_hw_params_t* hw_params;
    snd_pcm_hw_params_alloca(&hw_params);
    
    if ((err = snd_pcm_hw_params_any(handle->pcm, hw_params)) < 0) goto error;
    if ((err = snd_pcm_hw_params_set_access(handle->pcm, hw_params, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0) goto error;
    
    handle->format = get_pcm_format(params);
    if ((err = snd_pcm_hw_params_set_format(handle->pcm, hw_params, handle->format)) < 0) goto error;
    if ((err = snd_pcm_hw_params_set_channels(handle->pcm, hw_params, params->channel)) < 0) goto error;
    
    unsigned int sample_rate = params->rate;
    if ((err = snd_pcm_hw_params_set_rate_near(handle->pcm, hw_params, &sample_rate, 0)) < 0) goto error;
    handle->rate = sample_rate;
    
    if ((err = snd_pcm_hw_params_get_buffer_time_max(hw_params, &buffer_time, 0)) < 0) goto error;
    if (buffer_time > 500000) buffer_time = 500000;
    period_time = buffer_time / 4;
    
    if ((err = snd_pcm_hw_params_set_buffer_time_near(handle->pcm, hw_params, &buffer_time, 0)) < 0) goto error;
    if ((err = snd_pcm_hw_params_set_period_time_near(handle->pcm, hw_params, &period_time, 0)) < 0) goto error;
    
    if ((err = snd_pcm_hw_params(handle->pcm, hw_params)) < 0) goto error;
    if ((err = snd_pcm_prepare(handle->pcm)) < 0) goto error;
    
    snd_pcm_hw_params_get_period_size(hw_params, &handle->chunk_size, 0);
    handle->bits_per_sample = snd_pcm_format_width(handle->format) / 8;
    handle->bits_per_frame = handle->bits_per_sample * params->channel;
    handle->chunk_bytes = handle->chunk_size * handle->bits_per_frame;
    
    handle->buffer = (unsigned char*)malloc(handle->chunk_bytes);
    if (!handle->buffer) {
        printf("[Record] Buffer allocation failed\n");
        goto error;
    }

    return 0;
    
error:
    printf("[Record] Init error: %s\n", snd_strerror(err));
    snd_pcm_close(handle->pcm);
    return -1;
}

// 清理录音
static void record_cleanup(void)
{
    if (record.buffer) {
        free(record.buffer);
        record.buffer = NULL;
    }
    if (!init_success) {
        snd_pcm_close(record.pcm);
        record.pcm = NULL;
    }
    init_success = 1;
    printf("[Record] 停止录音......\n");
}

// 录音主函数
int get_the_record_sound(const char* filename)
{
    if (!filename) {
        printf("[Record] Invalid filename\n");
        return -1;
    }
    
    // 确保目录存在
    char dir_cmd[256];
    snprintf(dir_cmd, sizeof(dir_cmd), "mkdir -p %s", SOUND_PATH);
    system(dir_cmd);
    
    FILE* pcm_file = fopen(filename, "wb");
    if (!pcm_file) {
        printf("[Record] Failed to create file: %s\n", filename);
        return -1;
    }
    
    init_success = record_init(&record, &param);
    if (init_success != 0) {
        fclose(pcm_file);
        return -1;
    }
    
    // 检查是否需要重采样
    double ratio = 1.0;
    int need_resample = (record.rate != target_sample_rate);
    if (need_resample) {
        ratio = (double)target_sample_rate / (double)record.rate;
        // printf("[Record] Resampling: %uHz -> %dHz (ratio: %.3f)\n", 
        //        record.rate, target_sample_rate, ratio);
    }
    
    printf("[Record] 正在录音......\n");
    
    int ret;
    int chunk_count = 0;
    record_finish = 0;
    
    while (!init_success && !record_finish) {
        ret = snd_pcm_readi(record.pcm, record.buffer, record.chunk_size);
        
        if (ret == -EAGAIN) {
            snd_pcm_wait(record.pcm, 1000);
            continue;
        } else if (ret == -EPIPE) {
            snd_pcm_prepare(record.pcm);
            printf("[Record] Underrun, recovering...\n");
            continue;
        } else if (ret < 0) {
            printf("[Record] Read error: %s\n", snd_strerror(ret));
            break;
        }
        
        if (ret > 0) {
            chunk_count++;
            int input_samples = ret * param.channel;
            
            if (need_resample) {
                short* resampled_data = NULL;
                int resampled_samples = 0;
                
                if (resample_audio((short*)record.buffer, input_samples,
                                  &resampled_data, &resampled_samples,
                                  param.channel, ratio) == 0 && resampled_samples > 0) {
                    fwrite(resampled_data, sizeof(short), resampled_samples, pcm_file);
                    fflush(pcm_file);
                    free(resampled_data);
                }
            } else {
                fwrite(record.buffer, record.bits_per_sample, input_samples, pcm_file);
                fflush(pcm_file);
            }
        }
    }
    
    fclose(pcm_file);
    record_cleanup();
    
    return 0;
}
