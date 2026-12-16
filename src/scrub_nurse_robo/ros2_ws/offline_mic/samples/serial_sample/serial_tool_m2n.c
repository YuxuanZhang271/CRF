/*************************************************************************************
@filename: serial_tool_m2n.c
@brief: 串口交互工具 - 控制串口通信和音频接收
*************************************************************************************/

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <signal.h>
#include <termios.h>
#include <fcntl.h>
#include <sys/select.h>
#include <sys/time.h>
#include <time.h>
#include <stdbool.h>

// 引入串口协议库
#include "m2_com.h"
#include "m2n_com.h"

// 配置常量
#define CONTROL_PORT "/dev/wheeltec_mic"
#define VIRTUAL_PORT "/dev/wheeltec_mic_virtual"
#define BAUD_RATE B115200
#define AUDIO_SAVE_PATH "../audio"

// 全局状态
static volatile bool g_running = true;
static volatile bool g_audio_saving = false;
static char g_current_audio_filename[256] = {0};

// 打印帮助信息
void print_help(void)
{
    printf("\n========================================\n");
    printf("串口交互工具 - 控制命令\n");
    printf("========================================\n");
    printf("  1 - 获取原始音频 (开启音频传输)\n");
    printf("  0 - 停止获取原始音频\n");
    printf("  2 - 手动唤醒\n");
    printf("  3 - 设置唤醒关键词\n");
    printf("  4 - 获取版本信息\n");
    printf("  h - 显示帮助\n");
    printf("  q - 退出程序\n");
    printf("========================================\n");
}



// 获取当前时间字符串，格式：YYYYMMDD_HHMMSS
void get_time_string(char* buffer, int size)
{
    struct timeval tv;
    struct tm* tm_info;
    
    gettimeofday(&tv, NULL);
    tm_info = localtime(&tv.tv_sec);
    
    strftime(buffer, size, "%Y%m%d_%H%M%S", tm_info);
    
    // 添加微秒部分
    char ms_str[16];
    snprintf(ms_str, sizeof(ms_str), "_%03ld", tv.tv_usec / 1000);
    strncat(buffer, ms_str, size - strlen(buffer) - 1);
}

// 生成音频文件名
void generate_audio_filename(char* buffer, int size)
{
    char time_str[64];
    get_time_string(time_str, sizeof(time_str));
    snprintf(buffer, size, "%s/audio_%s.pcm", AUDIO_SAVE_PATH, time_str);
}

// 发送消息
int send_json_message(const char* json_msg)
{
    if (!json_msg) return -1;
    return m2n_send_message(0x05, (unsigned char*)json_msg, strlen(json_msg));
}

// 发送获取原始音频消息
int send_get_original_audio(void)
{
    printf("[SEND] 发送获取原始音频消息...\n");
    
    // 先开启音频串口
    if (m2n_get_audio_port_enable() == 0) {
        printf("[AUDIO] 开启虚拟串口...\n");
        if (m2n_set_audio_port_enable(1) != 0) {
            printf("[AUDIO] 开启虚拟串口失败\n");
            return -1;
        }
        // 等待虚拟串口稳定
        usleep(500000);
    }
    
    // 生成新的音频文件名
    generate_audio_filename(g_current_audio_filename, sizeof(g_current_audio_filename));
    
    // 创建目录
    mkdir(AUDIO_SAVE_PATH, 0755);
    
    // 设置音频保存路径和保存标志
    g_audio_saving = true;
    
    // 发送开启音频命令
    const char* msg = "{\"type\":\"get_original_audio\",\"content\":{\"audio\":1}}";
    int ret = send_json_message(msg);
    
    if (ret == 0) {
        printf("[AUDIO] 音频接收已开启");
    }
    return ret;
}

// 发送停止获取原始音频消息
int send_stop_original_audio(void)
{
    printf("[SEND] 发送停止获取原始音频消息...\n");
    const char* msg = "{\"type\":\"get_original_audio\",\"content\":{\"audio\":0}}";
    int ret = send_json_message(msg);
    
    if (ret == 0) {
        printf("[AUDIO] 音频接收已关闭\n");
        g_audio_saving = false;
        
        // 关闭虚拟串口（节省资源）
        if (m2n_get_audio_port_enable() == 1) {
            printf("[AUDIO] 关闭虚拟串口...\n");
            m2n_set_audio_port_enable(0);
        }
    }
    return ret;
}

// 发送手动唤醒
int send_manual_wakeup(void)
{
    printf("[SEND] 发送手动唤醒消息...\n");
    return send_json_message("{\"type\":\"manual_wakeup\",\"content\":{\"beam\":0}}");
}

// 发送设置唤醒关键词
int send_wakeup_keywords(const char* keyword, const char* threshold)
{
    printf("[SEND] 设置唤醒词: %s, 阈值: %s\n", keyword, threshold);
    char json_msg[512];
    snprintf(json_msg, sizeof(json_msg),
             "{\"type\":\"wakeup_keywords\",\"content\":{\"keyword\":\"%s\",\"threshold\":\"%s\"}}",
             keyword, threshold);
    return send_json_message(json_msg);
}

// 发送获取版本
int send_get_version(void)
{
    printf("[SEND] 发送获取版本消息...\n");
    return send_json_message("{\"type\":\"version\"}");
}

// 键盘输入处理
void process_key_input(char key)
{
    switch (key) {
        case '0': send_stop_original_audio(); break;
        case '1': send_get_original_audio(); break;
        case '2': send_manual_wakeup(); break;
        case '3':
            {
                char keyword[64] = "小微小微";
                char threshold[16] = "900";
                printf("唤醒词 [小微小微]: ");
                fflush(stdout);
                char input[64] = {0};
                if (fgets(input, sizeof(input), stdin)) {
                    input[strcspn(input, "\n")] = 0;
                    if (strlen(input) > 0) strcpy(keyword, input);
                }
                printf("阈值 500-1500 [900]: ");
                fflush(stdout);
                memset(input, 0, sizeof(input));
                if (fgets(input, sizeof(input), stdin)) {
                    input[strcspn(input, "\n")] = 0;
                    if (strlen(input) > 0) strcpy(threshold, input);
                }
                send_wakeup_keywords(keyword, threshold);
            }
            break;
        case '4': send_get_version(); break;
        case 'h': print_help(); break;
        case 'q': g_running = false; break;
        default: break;
    }
}

// 键盘输入线程
void* keyboard_input_thread(void* arg)
{
    struct termios oldt, newt;
    tcgetattr(STDIN_FILENO, &oldt);
    newt = oldt;
    newt.c_lflag &= ~(ICANON | ECHO);
    tcsetattr(STDIN_FILENO, TCSANOW, &newt);
    
    printf("\n键盘监听已启动，输入 'h' 查看帮助\n");
    
    while (g_running) {
        char ch = getchar();
        if (ch != EOF) process_key_input(ch);
        usleep(10000);
    }
    
    tcsetattr(STDIN_FILENO, TCSANOW, &oldt);
    return NULL;
}

// 控制串口处理线程
void* control_serial_thread(void* arg)
{
    int fd = m2n_get_control_fd();
    
    if (fd < 0) {
        printf("[CTRL] 无效的文件描述符，线程退出\n");
        return NULL;
    }
    
    // 设置串口为非阻塞模式，便于select使用
    int flags = fcntl(fd, F_GETFL, 0);
    fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    
    while (g_running) {
        fd_set readfds;
        struct timeval tv = {0, 100000};  // 100ms
        FD_ZERO(&readfds);
        FD_SET(fd, &readfds);
        
        int ret = select(fd + 1, &readfds, NULL, NULL, &tv);
        if (ret > 0) {
            unsigned char buffer[1024];
            int len = read(fd, buffer, sizeof(buffer));
            if (len > 0) {
                for (int i = 0; i < len; i++) {
                    m2n_process_byte(buffer[i]);
                }
            }
        }
        
        // 检查唤醒状态
        if (m2n_awake()) {
            printf("\n[WAKEUP] 唤醒! 角度: %d°\n", m2n_get_angle());
            m2n_clear_awake();
        }
        
        // 微小延迟，避免CPU占用过高
        usleep(10000);
    }
    
    printf("[CTRL] 控制串口监听退出\n");
    return NULL;
}

// 主函数
int main(int argc, char* argv[])
{
    const char* control_port = CONTROL_PORT;
    const char* virtual_port = VIRTUAL_PORT;
    
    if (argc >= 2) control_port = argv[1];
    if (argc >= 3) virtual_port = argv[2];
    
    printf("========================================\n");
    printf("串口交互工具 v1.0\n");
    printf("========================================\n");
    printf("控制串口: %s\n", control_port);
    printf("虚拟串口: %s\n", virtual_port);
    printf("========================================\n");
    
    // 初始化 M2N 协议（默认不开启音频串口）
    m2n_config_t config = {
        .control_port = control_port,
        .audio_port = virtual_port,
        .baudrate = BAUD_RATE,
        .enable_audio_port = 0,      // 默认关闭虚拟串口
        .audio_port_save_file = 1,   // 启用文件保存
        .audio_save_path = AUDIO_SAVE_PATH
    };
    
    if (m2n_init(&config) != 0) {
        printf("[ERROR] M2N 初始化失败\n");
        return -1;
    }
    
    // 创建线程
    pthread_t ctrl_thread, key_thread;
    
    pthread_create(&ctrl_thread, NULL, control_serial_thread, NULL);
    pthread_create(&key_thread, NULL, keyboard_input_thread, NULL);
    
    // 等待退出
    pthread_join(key_thread, NULL);
    
    // 清理
    g_running = false;
    pthread_join(ctrl_thread, NULL);
    
    // 确保关闭音频串口
    if (m2n_get_audio_port_enable()) {
        m2n_set_audio_port_enable(0);
    }
    
    m2n_deinit();
    printf("[INFO] 程序退出\n");
    return 0;
}