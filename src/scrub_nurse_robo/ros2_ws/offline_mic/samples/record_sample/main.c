/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M2/NEW M2/M07
@filename: main.c
@brief: 主程序 - 唤醒录音控制（支持 M2/M2N/M07）
@version:       date:       author:            comments:
@v1.0           22-4-16      hj,choi            main
@v2.0           26-5-26      hj                 support M2/M2N/M07
*************************************************************************************/

#include <pthread.h>
#include <signal.h>
#include "m2_com.h"
#include "m2n_com.h"
#include "m07_com.h"
#include "record.h"

// ==================== 配置区域 ====================
// 设备类型选择
// 0: M2 
// 1: M2N (新版)
// 2: M07 
#define SELECTED_DEVICE 0

// 串口配置
#define CONTROL_PORT "/dev/wheeltec_mic"
#define AUDIO_PORT   "/dev/wheeltec_mic_virtual"
// =================================================

extern int angle_int;
extern int if_awake;
extern int record_finish;
extern int init_success;

// 生成带时间戳的文件名
char* generate_filename(void)
{
    time_t current = time(NULL);
    struct tm* timer = localtime(&current);
    
    char* filename = (char*)malloc(80);
    if (!filename) return NULL;
    
    strftime(filename, 80, "%Y-%m-%d_%H:%M:%S.pcm", timer);
    return filename;
}

// 串口唤醒监听线程
void* com_wakeup_thread(void* args)
{
    int fd = -1;
    
    if (SELECTED_DEVICE != 2) {
        fd = open_port(CONTROL_PORT);
        if (fd < 0) {
            printf("open serial port failed\n");
            return NULL;
        }
        set_opt(fd, 115200, 8, 'N', 1);
        set_device_type(SELECTED_DEVICE == 0 ? DEVICE_M2 : DEVICE_M2N);
        
        if (SELECTED_DEVICE == 1) {
            m2n_config_t config = {
                .control_port = CONTROL_PORT,
                .audio_port = AUDIO_PORT,
                .baudrate = B115200,
                .enable_audio_port = 0,
                .audio_port_save_file = 0,
                .audio_save_path = "../"
            };
            m2n_init(&config);
            printf("[Main] M2N initialized\n");
        } else {
            printf("[Main] M2 initialized\n");
        }
    } else {
        m07_init(CONTROL_PORT, 115200);
        set_device_type(DEVICE_M07);
        printf("[Main] M07 initialized\n");
    }
    
    unsigned char buffer;
    while (1) {
        usleep(1000);
        
        if (SELECTED_DEVICE == 2) {
            if (m07_is_awake()) {
                if_awake = 1;
                m07_clear_awake();
                usleep(500000);
            }
        } else {
            if (read(fd, &buffer, 1) > 0) {
                deal_with_message(buffer);
            }
            
            int awake = (SELECTED_DEVICE == 0) ? if_awake : m2n_awake();
            int angle = (SELECTED_DEVICE == 0) ? angle_int : m2n_get_angle();
            
            if (awake) {
                if_awake = 1;
                if (SELECTED_DEVICE == 1) {
                    m2n_clear_awake();
                }
                if (angle >= 0) angle_int = angle;
                usleep(500000);
            }
        }
    }
    
    if (fd >= 0) close(fd);
    return NULL;
}

// 录音时长控制线程
void* timer_thread(void* args)
{
    while (1) {
        if (if_awake && !init_success) {
            sleep(RECORD_TIME);
            record_finish = 1;
            if_awake = 0;
        }
        usleep(100000);
    }
    return NULL;
}

// 信号处理
void signal_handler(int sig)
{
    printf("\nExiting...\n");
    if (SELECTED_DEVICE == 1) m2n_deinit();
    if (SELECTED_DEVICE == 2) m07_deinit();
    exit(0);
}

int main(void)
{
    pthread_t tid_wakeup, tid_timer;
    
    signal(SIGINT, signal_handler);
    
    printf("========================================\n");
    printf("Device: %s\n", 
           SELECTED_DEVICE == 0 ? "M2" :
           SELECTED_DEVICE == 1 ? "M2N" : "M07");
    printf("Record timeout: %d seconds\n", RECORD_TIME);
    printf("========================================\n");
    
    pthread_create(&tid_wakeup, NULL, com_wakeup_thread, NULL);
    pthread_create(&tid_timer, NULL, timer_thread, NULL);
    
    while (1) {
        if (!if_awake) {
            printf(">>>>> 待唤醒，请说唤醒词...\n");
        }
        
        while (!if_awake) {
            usleep(500000);
        }
        
        printf("\n>>>>> 唤醒成功！");
        if (SELECTED_DEVICE != 2) {
            printf(" 角度: %d°", angle_int);
        }
        printf("\n");
        
        char* filename = generate_filename();
        if (filename) {
            char fullpath[512];
            snprintf(fullpath, sizeof(fullpath), "%s%s", SOUND_PATH, filename);
            free(filename);
            
            record_finish = 0;
            get_the_record_sound(fullpath);
            printf(">>>>> 录音已保存: %s\n", fullpath);
        }
        
        while (record_finish == 0) {
            usleep(100000);
        }
    }
    
    return 0;
}