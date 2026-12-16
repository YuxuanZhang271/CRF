/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M2/NEW M2/M07
@filename: main.c
@brief: 主程序 - 唤醒录音识别（支持 M07）
@version:       date:       author:            comments:
@v1.0           22-4-16      hj,choi            main
@v2.0           26-5-26      hj                 add M07 support
*************************************************************************************/

#include "m2_com.h"
#include "m2n_com.h"
#include "m07_com.h"
#include "user_interface.h"
#include "record.h"

// 外部变量声明
extern int angle_int;
extern int if_awake;
extern int record_finish;

// 全局变量
static int once_awake;
static int wake_switch = 1;

void* com_wakeup(void* args)
{
    int fd = -1;
    
    if (SELECTED_DEVICE != DEVICE_M07) {
        fd = open_port(CONTROL_PORT);
        if (fd < 0) {
            printf("open serial port failed\n");
            return NULL;
        }
        set_opt(fd, SERIAL_BAUDRATE, 8, 'N', 1);
    }
    
    // 手动设置设备类型
    set_device_type(SELECTED_DEVICE);
    
    // 根据设备类型初始化
    if (current_device == DEVICE_M2N) {
        m2n_config_t config = {
            .control_port = CONTROL_PORT,
            .audio_port = AUDIO_PORT,
            .baudrate = B115200,
            .enable_audio_port = 0,
            .audio_port_save_file = 1,
            .audio_save_path = AUDIO_SAVE_PATH
        };
        m2n_init(&config);
        printf("[Main] M2N device initialized\n");
    } else if (current_device == DEVICE_M07) {
        // M07 设备初始化
        if (m07_init(CONTROL_PORT, SERIAL_BAUDRATE) != 0) {
            printf("[Main] M07 init failed\n");
            return NULL;
        }
        printf("[Main] M07 device initialized\n");
    } else {
        printf("[Main] M2 device, using legacy protocol\n");
    }
    
    unsigned char buffer;
    while (1) {
        usleep(1000);
        
        // M07
        if (current_device == DEVICE_M07) {
            int awake = m07_is_awake();
            if (awake) {
                usleep(500000);
                wake_switch = 0;
                m07_clear_awake();
                record_finish = 1;
            }
        } else {
            // M2/M2N
            if (read(fd, &buffer, 1) > 0) {
                deal_with_message(buffer);
            }
            
            // 获取唤醒状态和角度
            int awake = 0;
            int angle = 0;
            if (current_device == DEVICE_M2) {
                awake = if_awake;
                angle = angle_int;
            } else {
                awake = m2n_awake();
                angle = m2n_get_angle();
                if (awake && angle >= 0) {
                    angle_int = angle;
                }
            }
            
            if (awake) {
                usleep(500000);
                if (current_device == DEVICE_M2) {
                    wake_switch = 0;
                    if_awake = 0;
                } else {
                    wake_switch = 0;
                    m2n_clear_awake();
                }
                record_finish = 1;
            }
        }
    }
    
    if (fd >= 0) close(fd);
    return NULL;
}

// 录音时长控制线程
void* time_count(void* args)
{
    while (1) {
        if (!init_success) {
            sleep(time_per_order);
            record_finish = 1;
        }
        usleep(100000);
    }
    return NULL;
}

// 解析识别结果
Effective_Result show_result(const char* string, const int input_confidence)
{
    Effective_Result current = {0};
    current.effective_confidence = 0;
    strcpy(current.effective_word, "");
    current.effective_id = 0;
    
    if (!string || strlen(string) <= 250) {
        return current;
    }
    
    char* p1 = strstr(string, "<rawtext>");
    char* p2 = strstr(string, "</rawtext>");
    char* p3 = strstr(string, "<confidence>");
    char* p4 = strstr(string, "</confidence>");
    
    if (!p1 || !p2 || !p3 || !p4) {
        return current;
    }
    
    int n3 = p3 - string;
    int n4 = p4 - string;
    int conf_len = n4 - n3 - strlen("<confidence>");
    if (conf_len <= 0 || conf_len >= 10) {
        return current;
    }
    
    char asr_confidence[10] = {0};
    strncpy(asr_confidence, string + n3 + strlen("<confidence>"), conf_len);
    int confidence_int = atoi(asr_confidence);
    
    if (confidence_int < input_confidence) {
        return current;
    }
    
    int n1 = p1 - string;
    int n2 = p2 - string;
    int text_len = n2 - n1 - strlen("<rawtext>");
    if (text_len <= 0 || text_len >= 32) {
        return current;
    }
    
    char asr_result[32] = {0};
    strncpy(asr_result, string + n1 + strlen("<rawtext>"), text_len);
    
    char* str_todo = strstr(p3, "id=");
    if (str_todo) {
        char* str_todo_back = strstr(str_todo, ">");
        if (str_todo_back) {
            char str_orderID[8] = {0};
            int id_len = str_todo_back - str_todo - 5;
            if (id_len > 0 && id_len < 8) {
                strncpy(str_orderID, str_todo + 4, id_len);
                current.effective_id = atoi(str_orderID);
            }
        }
    }
    
    current.effective_confidence = confidence_int;
    strcpy(current.effective_word, asr_result);
    
    return current;
}

int main()
{
    pthread_t pid1, pid2;
    
    printf("========================================\n");
    printf("Device Type: ");
    switch (SELECTED_DEVICE) {
        case DEVICE_M2:  printf("M2 \n"); break;
        case DEVICE_M2N: printf("M2N\n"); break;
        case DEVICE_M07: printf("M07\n"); break;
        default:         printf("Unknown\n"); break;
    }
    printf("========================================\n");
    
    // 创建线程
    if (pthread_create(&pid1, NULL, com_wakeup, NULL) != 0) {
        printf("Failed to create wakeup thread\n");
        return -1;
    }
    
    if (pthread_create(&pid2, NULL, time_count, NULL) != 0) {
        printf("Failed to create timer thread\n");
        return -1;
    }
    
    // 主循环
    while (1) {
        if (!if_awake && wake_switch) {
            printf(">>>>> 待唤醒，请用唤醒词进行唤醒！\n");
        }
        
        while (!if_awake && wake_switch) {
            sleep(1);
        }
        
        printf("\n>>>>> 唤醒成功，已开启录音！\n");
        if (SELECTED_DEVICE != DEVICE_M07) {
            printf("angle : [%d]\n", angle_int);
        }
        
        once_awake = awake_count;
        wake_switch = 1;
        
        while (once_awake > 0) {
            record_finish = 0;
            once_awake--;
            
            const char file1[] = DENOISE_SOUND_PATH;
            remove(file1);
            
            get_the_record_sound(file1);
            
            printf("\n>>>>> 正在识别...\n");
            unsigned char file[] = DENOISE_SOUND_PATH;
            Recognise_Result result = deal_with_record(file, ASR_RES_PATH, GRM_BUILD_PATH, GRM_FILE, LEX_NAME);
            
            if (result.whether_recognised && result.whole_content) {
                printf(">>>>> 是否识别成功: [是]\n");
                
                Effective_Result effective_ans = show_result(result.whole_content, confidence);
                printf(">>>>> 关键字的置信度: [%d]\n", effective_ans.effective_confidence);
                
                if (effective_ans.effective_confidence >= confidence) {
                    printf(">>>>> 关键字识别结果: [%s]\n", effective_ans.effective_word);
                } else {
                    printf(">>>>> 关键字置信度较低，文本不予显示\n");
                }
            } else {
                printf(">>>>> 是否识别成功: [否]\n");
                if (result.fail_reason) {
                    printf(">>>>> 错误原因: [%s]\n", result.fail_reason);
                } else {
                    printf(">>>>> 未能检测到有效声音，请重试\n");
                }
            }
            if (!wake_switch) {
                break;
            }
        }
        sleep(1);
    }
    
    return 0;
}