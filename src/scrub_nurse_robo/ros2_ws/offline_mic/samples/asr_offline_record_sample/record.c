/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M2/NEW M2/M07
@filename: record.c
@brief: 录音功能模块（支持动态重采样，兼容M07/M2/M2N）
@version:       date:       author:            comments:
@v1.0           22-4-16      hj                 record
@v2.0           26-5-26                         add dynamic resampling
*************************************************************************************/

#include "record.h"

// 全局变量定义
int init_success = 0;       // 0:正在录音, 1:已停止
int record_finish = 0;
int save_pcm_local = 1;     // 默认保存PCM文件
int max_pcm_size = 10 * 1024 * 1024;  // 默认10MB
int init_rec = 0;

// 静态变量
static record_handle_t record = {0};
static int target_sample_rate = 16000;  // 目标采样率
static record_params_t param = {
    .format = 2,    // S16_LE
    .channel = 1,   // 单声道
    .rate = 0       // 动态获取
};

// 获取文件大小
int FileSize(const char* fname)
{
    struct stat statbuf;
    if (stat(fname, &statbuf) == 0)
        return statbuf.st_size;
    return -1;
}

// 设置目标采样率
void set_target_sample_rate(int rate)
{
    target_sample_rate = rate;
    printf("[Record] Target sample rate set to %d Hz\n", target_sample_rate);
}

// 设置是否保存PCM文件
void set_save_pcm_enable(int enable)
{
    save_pcm_local = enable;
    printf("[Record] Save PCM file: %s\n", enable ? "ENABLED" : "DISABLED");
}

// 通用格式选择
static snd_pcm_format_t get_format_from_params(record_params_t* params)
{
    if (params != NULL) {
        switch (params->format) {
            case 0: return SND_PCM_FORMAT_S8;
            case 1: return SND_PCM_FORMAT_U8;
            case 2: return SND_PCM_FORMAT_S16_LE;
            case 3: return SND_PCM_FORMAT_S16_BE;
            default: return SND_PCM_FORMAT_S16_LE;
        }
    }
    return SND_PCM_FORMAT_S16_LE;
}

// 重采样函数
static int resample_audio(const short* input, int input_samples,
                          short** output, int* output_samples,
                          int channels, double ratio)
{
    SRC_STATE* src_state;
    SRC_DATA src_data;
    int error;
    
    // 创建重采样器
    src_state = src_new(SRC_SINC_FASTEST, channels, &error);
    if (!src_state) {
        printf("[Record] Error initializing samplerate converter: %s\n", src_strerror(error));
        return -1;
    }
    
    // 计算输出缓冲区大小
    int max_output_samples = (int)(input_samples * ratio) + 1024;
    
    // 分配输入输出浮点缓冲区
    float* input_float = (float*)malloc(input_samples * sizeof(float));
    float* output_float = (float*)malloc(max_output_samples * sizeof(float));
    
    if (!input_float || !output_float) {
        printf("[Record] Error allocating float buffers\n");
        free(input_float);
        free(output_float);
        src_delete(src_state);
        return -1;
    }
    
    // 将short转换为float (-32768~32767 转换为 -1.0~1.0)
    for (int i = 0; i < input_samples; i++) {
        input_float[i] = (float)input[i] / 32768.0f;
    }
    
    // 分配输出short缓冲区
    *output = (short*)malloc(max_output_samples * sizeof(short));
    if (!*output) {
        printf("[Record] Error allocating output buffer\n");
        free(input_float);
        free(output_float);
        src_delete(src_state);
        return -1;
    }
    
    // 设置重采样参数
    src_data.data_in = input_float;
    src_data.data_out = output_float;
    src_data.input_frames = input_samples / channels;
    src_data.output_frames = max_output_samples / channels;
    src_data.src_ratio = ratio;
    src_data.end_of_input = 0;
    
    // 执行重采样
    error = src_process(src_state, &src_data);
    
    if (error) {
        printf("[Record] Error during resampling: %s\n", src_strerror(error));
        free(input_float);
        free(output_float);
        free(*output);
        src_delete(src_state);
        return -1;
    }
    
    // 将float转换回short
    *output_samples = src_data.output_frames_gen * channels;
    for (int i = 0; i < *output_samples; i++) {
        float sample = output_float[i] * 32768.0f;
        if (sample > 32767.0f) sample = 32767.0f;
        if (sample < -32768.0f) sample = -32768.0f;
        (*output)[i] = (short)sample;
    }
    
    // 清理资源
    free(input_float);
    free(output_float);
    src_delete(src_state);
    
    return 0;
}

// 初始化录音参数
int Record_Params_Init(record_handle_t* pcm_handle, record_params_t* params)
{
    int er;
    unsigned int buffer_time, period_time;
    
    if (pcm_handle == NULL) {
        return -1;
    }
    
    sleep(1);
    
    if (snd_pcm_open(&(pcm_handle->pcm), RECORD_DEVICE_NAME, SND_PCM_STREAM_CAPTURE, 0) < 0) {
        fprintf(stderr, "[Record] Error snd_pcm_open [%s]\n", RECORD_DEVICE_NAME);
        return -1;
    }
    
    // hwparams参数结构体
    snd_pcm_hw_params_t* hwparams;
    snd_pcm_hw_params_alloca(&hwparams);
    
    // 初始化完整的配置空间
    if ((er = snd_pcm_hw_params_any(pcm_handle->pcm, hwparams)) < 0) {
        printf("[Record] 初始化参数结构失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 数据存储方式设置
    if ((er = snd_pcm_hw_params_set_access(pcm_handle->pcm, hwparams, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0) {
        printf("[Record] 访问类型设置失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 获取格式设置
    pcm_handle->format = get_format_from_params(params);
    
    // 设置pcm数据格式
    if ((er = snd_pcm_hw_params_set_format(pcm_handle->pcm, hwparams, pcm_handle->format)) < 0) {
        printf("[Record] 设置pcm数据格式失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 设置channel
    if ((er = snd_pcm_hw_params_set_channels(pcm_handle->pcm, hwparams, params->channel)) < 0) {
        printf("[Record] channel设置失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 获取采样率并设置
    unsigned int sample_rate = params->rate;
    if ((er = snd_pcm_hw_params_set_rate_near(pcm_handle->pcm, hwparams, &sample_rate, 0)) < 0) {
        printf("[Record] 采样率设置失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    pcm_handle->rate = sample_rate;
    //printf("[Record] Actual sample rate: %u Hz\n", sample_rate);
    
    // 设置缓冲区时间
    if ((er = snd_pcm_hw_params_get_buffer_time_max(hwparams, &buffer_time, 0)) < 0) {
        printf("[Record] snd_pcm_hw_params_get_buffer_time_max fail.\n");
        goto Init_fail;
    }
    if (buffer_time > 500000) {
        buffer_time = 500000;
    }
    period_time = buffer_time / 4;
    
    if ((er = snd_pcm_hw_params_set_buffer_time_near(pcm_handle->pcm, hwparams, &buffer_time, 0)) < 0) {
        printf("[Record] snd_pcm_hw_params_set_buffer_time_near fail.\n");
        goto Init_fail;
    }
    if ((er = snd_pcm_hw_params_set_period_time_near(pcm_handle->pcm, hwparams, &period_time, 0)) < 0) {
        printf("[Record] snd_pcm_hw_params_set_period_time_near fail.\n");
        goto Init_fail;
    }
    
    // 将配置参数写入驱动程序
    if ((er = snd_pcm_hw_params(pcm_handle->pcm, hwparams)) < 0) {
        printf("[Record] 写入配置参数失败: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 准备音频接口
    if ((er = snd_pcm_prepare(pcm_handle->pcm)) < 0) {
        printf("[Record] 无法使用音频接口: [%s]\n", snd_strerror(er));
        goto Init_fail;
    }
    
    // 获取相关参数
    snd_pcm_uframes_t buffer_size;
    snd_pcm_hw_params_get_period_size(hwparams, &(pcm_handle->chunk_size), 0);
    snd_pcm_hw_params_get_buffer_size(hwparams, &buffer_size);
    if (pcm_handle->chunk_size == buffer_size) {
        printf("[Record] Can't use period equal to buffer size (%lu == %lu).\n", 
               pcm_handle->chunk_size, buffer_size);
        goto Init_fail;
    }
    
    // 分配缓冲区
    pcm_handle->bits_per_sample = snd_pcm_format_width(pcm_handle->format) / 8;
    pcm_handle->bits_per_frame = pcm_handle->bits_per_sample * params->channel;
    pcm_handle->chunk_bytes = pcm_handle->chunk_size * pcm_handle->bits_per_frame;
    
    pcm_handle->buffer = (unsigned char*)malloc(pcm_handle->chunk_bytes);
    if (!pcm_handle->buffer) {
        printf("[Record] Error malloc\n");
        goto Init_fail;
    }
    
    printf("[Record] 已初始化录音参数\n");
    return 0;
    
Init_fail:
    snd_pcm_close(pcm_handle->pcm);
    return -1;
}

// 停止录音并释放资源
int finish_to_record_sound(void)
{
    if (record.buffer) {
        free(record.buffer);
        record.buffer = NULL;
    }
    
    if (!init_success) {
        snd_pcm_close(record.pcm);
    }
    
    init_success = 1;
    printf("[Record] 停止录音........\n");
    return 0;
}

// 录音主函数（支持动态重采样）
int get_the_record_sound(const char* filename)
{
    int ret = 0;
    FILE* pcm_file = NULL;
    const char* filename_ptr = filename;
    
    if (save_pcm_local) {
        pcm_file = fopen(filename_ptr, "wb");
        if (pcm_file == NULL) {
            printf("[Record] 无法创建音频文件: %s\n", filename_ptr);
            return -1;
        }
    }
    
    init_success = Record_Params_Init(&record, &param);
    
    if (init_success != 0) {
        printf("[Record] 录音参数初始化失败\n");
        if (pcm_file) fclose(pcm_file);
        return -1;
    }
    
    // 计算重采样比例（如果需要）
    double ratio = 1.0;
    int need_resample = (record.rate != target_sample_rate);
    
    if (need_resample) {
        ratio = (double)target_sample_rate / (double)record.rate;
        // printf("[Record] Resampling needed: %uHz -> %dHz (ratio: %.6f)\n", 
        //        record.rate, target_sample_rate, ratio);
    }
    
    printf("[Record] 正在录音........\n");
    init_rec = 1;
    
    while (!init_success)
    {
        ret = snd_pcm_readi(record.pcm, record.buffer, record.chunk_size);
        
        if (ret == -EAGAIN) {
            snd_pcm_wait(record.pcm, 1000);
            continue;
        }
        else if (ret == -EPIPE) {
            snd_pcm_prepare(record.pcm);
            printf("[Record] PCM underrun, recovered.\n");
            continue;
        }
        else if (ret == -ESTRPIPE) {
            printf("[Record] snd_pcm_readi return ESTRPIPE.\n");
            break;
        }
        else if (ret < 0) {
            printf("[Record] snd_pcm_readi return fail: %d\n", ret);
            break;
        }
        else if (ret != record.chunk_size) {
            printf("[Record] Incomplete read: %d/%lu\n", ret, record.chunk_size);
        }
        
        if (ret > 0)
        {
            int input_samples = ret * param.channel;
            
            if (need_resample) {
                // 需要重采样
                short* resampled_data = NULL;
                int resampled_samples = 0;
                
                if (resample_audio((short*)record.buffer, input_samples,
                                  &resampled_data, &resampled_samples,
                                  param.channel, ratio) == 0) {
                    
                    if (resampled_samples > 0) {
                        // 保存重采样后的数据到文件
                        if (save_pcm_local && pcm_file) {
                            if (FileSize(filename_ptr) != -1) {
                                int file_size = FileSize(filename_ptr);
                                if (file_size > max_pcm_size) {
                                    remove(filename_ptr);
                                    pcm_file = fopen(filename_ptr, "wb");
                                }
                            }
                            fwrite(resampled_data, sizeof(short), resampled_samples, pcm_file);
                            fflush(pcm_file);
                        }
                    }
                    free(resampled_data);
                } else {
                    printf("[Record] Resampling failed, using original data\n");
                    if (save_pcm_local && pcm_file) {
                        fwrite(record.buffer, record.bits_per_sample, input_samples, pcm_file);
                    }
                }
            } else {
                // 不需要重采样（M2/M2N 16kHz）
                if (save_pcm_local && pcm_file) {
                    if (FileSize(filename_ptr) != -1) {
                        int file_size = FileSize(filename_ptr);
                        if (file_size > max_pcm_size) {
                            remove(filename_ptr);
                            pcm_file = fopen(filename_ptr, "wb");
                        }
                    }
                    fwrite(record.buffer, record.bits_per_sample, input_samples, pcm_file);
                    fflush(pcm_file);
                }
            }
        }
        
        if (record_finish) {
            break;
        }
    }
    
    if (pcm_file) {
        fclose(pcm_file);
    }
    
    finish_to_record_sound();
    printf("[Record] 录音结束\n");
    return 0;
}