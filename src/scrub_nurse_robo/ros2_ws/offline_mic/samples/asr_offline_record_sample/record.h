/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M2/NEW M2/M07
@filename: record.h
@brief: 录音功能模块头文件（支持动态重采样）
@version:       date:       author:            comments:
@v1.0           22-4-16      hj                 record
@v2.0           26-5-26                         add dynamic resampling for M07
*************************************************************************************/

#ifndef RECORD_H
#define RECORD_H

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <alsa/asoundlib.h>
#include <sys/stat.h>
#include <samplerate.h>

// 设备名称
// M2:   hw:CARD=XFMDPV0018
// M2N:  hw:CARD=L6Microphone
// M07:  hw:CARD=Device,DEV=0
//虚拟机（M2/M2N）: hw:CARD=AudioPCI,DEV=0
#define RECORD_DEVICE_NAME "hw:CARD=Device,DEV=0"

// 全局变量声明
extern int init_success;
extern int record_finish;
extern int save_pcm_local;      // 是否保存PCM文件
extern int max_pcm_size;        // 最大PCM文件大小（字节）
extern int init_rec;            // 录音初始化标志

// 录音句柄结构体
typedef struct {
    snd_pcm_t *pcm;
    snd_pcm_format_t format;
    unsigned int rate;           // 实际采样率
    unsigned int channels;
    unsigned int bits_per_sample;
    unsigned int bits_per_frame;
    snd_pcm_uframes_t chunk_size;
    size_t chunk_bytes;
    unsigned char *buffer;
} record_handle_t;

// 录音参数结构体
typedef struct {
    int format;     // 0:S8, 1:U8, 2:S16_LE, 3:S16_BE
    int channel;    // 声道数
    int rate;       // 采样率
} record_params_t;

// 函数声明
int Record_Params_Init(record_handle_t* pcm_handle, record_params_t* params);
int finish_to_record_sound(void);
int get_the_record_sound(const char* filename);
int FileSize(const char* fname);
void set_target_sample_rate(int rate);      // 设置目标采样率
void set_save_pcm_enable(int enable);       // 设置是否保存PCM文件

#endif // RECORD_H