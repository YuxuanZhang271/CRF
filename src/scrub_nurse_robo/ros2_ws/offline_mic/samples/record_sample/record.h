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
#include <time.h>
#include <alsa/asoundlib.h>
#include <sys/stat.h>
#include <samplerate.h>

// 设备名称（根据实际设备修改）
// M2:   hw:CARD=XFMDPV0018
// M2N:  hw:CARD=L6Microphone
// M07:  hw:CARD=Device,DEV=0
//虚拟机（M2/M2N）: hw:CARD=AudioPCI,DEV=0
#define RECORD_DEVICE_NAME "hw:CARD=XFMDPV0018,DEV=0"

// 录音时长（秒）
#define RECORD_TIME 10

// 录音保存路径
#define SOUND_PATH "../audio/"

// 全局变量声明
extern int init_success;
extern int record_finish;

// 录音句柄结构体
typedef struct {
    snd_pcm_t *pcm;
    snd_pcm_format_t format;
    unsigned int rate;
    unsigned int channels;
    unsigned int bits_per_sample;
    unsigned int bits_per_frame;
    snd_pcm_uframes_t chunk_size;
    size_t chunk_bytes;
    unsigned char *buffer;
} record_handle_t;

// 录音参数结构体
typedef struct {
    int format;
    int channel;
    int rate;
} record_params_t;

// 函数声明
int get_the_record_sound(const char* filename);
void set_target_sample_rate(int rate);

#endif // RECORD_H