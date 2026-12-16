/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: NEW M2
@filename: m2n_com.c
@brief: 新版串口通信协议实现（支持双串口）
@version:       date:       author:            comments:
@v2.0           26-5-22                         optimized version with JSON
*************************************************************************************/

#include "m2n_com.h"
#include <sys/time.h>
#include <fcntl.h>
#include <termios.h>
#include <errno.h>
#include <time.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <sys/stat.h>

// 协议常量
#define FRAME_HEADER    0xA5
#define USER_ID         0x01
#define MSG_HANDSHAKE   0x01
#define MSG_DEVICE      0x04
#define MSG_USER_DATA   0x05
#define MSG_AUDIO_DATA  0x06
#define MSG_HANDSHAKE_ACK 0xFF

// 缓冲区大小
#define FRAME_BUF_SIZE  11528
#define READ_BUF_SIZE   4096
#define JSON_BUF_SIZE   2048

// 协议状态
typedef enum {
    HANDSHAKE_IDLE,
    HANDSHAKE_SENT,
    HANDSHAKE_CONFIRMED
} handshake_state_t;

// 内部数据结构
typedef struct {
    int control_fd;
    int audio_fd;
    m2n_config_t config;
    
    unsigned char recv_buf[FRAME_BUF_SIZE];
    int recv_len;
    
    handshake_state_t handshake_state;
    
    int angle;
    int awake;
    
    FILE* audio_file;
    
    pthread_mutex_t mutex;
    int initialized;
} m2n_context_t;

static m2n_context_t g_ctx = {0};
static pthread_t g_handshake_thread;
static pthread_t g_audio_thread;

// 计算校验和
static unsigned char calc_checksum(const unsigned char* data, int len)
{
    unsigned char sum = 0;
    for (int i = 0; i < len; i++) sum += data[i];
    return (~sum) + 1;
}

// 打开并配置串口
static int open_serial(const char* port, int baudrate)
{
    int fd = open(port, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        printf("[M2N] Failed to open %s: %s\n", port, strerror(errno));
        return -1;
    }
    
    struct termios opt;
    tcgetattr(fd, &opt);
    
    cfsetispeed(&opt, baudrate);
    cfsetospeed(&opt, baudrate);
    
    opt.c_cflag &= ~CSIZE;
    opt.c_cflag |= CS8 | CLOCAL | CREAD;
    opt.c_cflag &= ~(PARENB | CSTOPB | CRTSCTS);
    opt.c_lflag &= ~(ICANON | ECHO | ECHOE | ISIG);
    opt.c_iflag &= ~(IXON | IXOFF | IXANY | INLCR | ICRNL | IGNCR);
    opt.c_oflag &= ~OPOST;
    
    opt.c_cc[VMIN] = 0;
    opt.c_cc[VTIME] = 10;
    
    tcflush(fd, TCIFLUSH);
    tcsetattr(fd, TCSANOW, &opt);
    
    printf("[M2N] Opened %s\n", port);
    return fd;
}

// 发送数据到串口
static int serial_write(int fd, const unsigned char* data, int len)
{
    if (fd < 0) return -1;
    int written = write(fd, data, len);
    return (written == len) ? 0 : -1;
}

int m2n_send_message_with_id(uint16_t msg_id, uint8_t msg_type, 
                                     const unsigned char* data, uint16_t data_len)
{
    if (!g_ctx.initialized) return -1;
    if (data_len > 10232) return -1;
    
    unsigned char buf[FRAME_BUF_SIZE];
    int idx = 0;
    
    buf[idx++] = FRAME_HEADER;
    buf[idx++] = USER_ID;
    buf[idx++] = msg_type;
    buf[idx++] = data_len & 0xFF;
    buf[idx++] = (data_len >> 8) & 0xFF;
    buf[idx++] = msg_id & 0xFF;
    buf[idx++] = (msg_id >> 8) & 0xFF;
    
    if (data && data_len > 0) {
        memcpy(buf + idx, data, data_len);
        idx += data_len;
    }
    buf[idx] = calc_checksum(buf, idx);
    return serial_write(g_ctx.control_fd, buf, idx + 1);
}

// 普通消息发送（使用自增 msg_id）
int m2n_send_message(uint8_t msg_type, const unsigned char* data, uint16_t data_len)
{
    if (!g_ctx.initialized) return -1;
    if (data_len > 10232) return -1;
    
    static uint16_t msg_id = 0;
    int ret = m2n_send_message_with_id(msg_id++, msg_type, data, data_len);
    return ret;
}

// 发送握手确认
static int send_handshake_ack(uint16_t msg_id)
{
    unsigned char ack_data[] = {0xA5, 0x00, 0x00, 0x00};
    return m2n_send_message_with_id(msg_id, MSG_HANDSHAKE_ACK, ack_data, sizeof(ack_data));
}

// 发送确认响应
int m2n_send_ack(uint16_t msg_id, int code, const char* content)
{
    char json[512];
    snprintf(json, sizeof(json), "{\"code\":%d,\"content\":\"%s\"}", code, content);
    return m2n_send_message(MSG_USER_DATA, (unsigned char*)json, strlen(json));
}

// 保存音频数据
static void save_audio(const unsigned char* data, int len)
{
    if (!g_ctx.config.audio_port_save_file || len <= 0) return;
    
    if (!g_ctx.audio_file) {
        char filename[256];
        const char* path = g_ctx.config.audio_save_path ? g_ctx.config.audio_save_path : "./audio";
        
        char cmd[512];
        snprintf(cmd, sizeof(cmd), "mkdir -p %s", path);
        system(cmd);
        
        time_t now = time(NULL);
        struct tm* tm = localtime(&now);
        if (tm && tm->tm_year + 1900 > 2000) {
            char ts[32];
            strftime(ts, sizeof(ts), "%Y%m%d_%H%M%S", tm);
            snprintf(filename, sizeof(filename), "%s/audio_%s.pcm", path, ts);
        } else {
            snprintf(filename, sizeof(filename), "%s/audio.pcm", path);
        }
        
        printf("[M2N] Creating audio file: %s\n", filename);
        g_ctx.audio_file = fopen(filename, "wb");
        if (!g_ctx.audio_file) {
            printf("[M2N] ERROR: %s\n", strerror(errno));
            return;
        }
    }
    
    fwrite(data, 1, len, g_ctx.audio_file);
    fflush(g_ctx.audio_file);
}

// 处理唤醒消息（解析angle）
static void handle_wakeup(const char* json_str, int len)
{
    cJSON* root = cJSON_Parse(json_str);
    if (!root) {
        printf("[M2N] JSON parse error\n");
        return;
    }
    
    cJSON* type = cJSON_GetObjectItem(root, "type");
    if (type && strcmp(type->valuestring, "aiui_event") == 0) {
        cJSON* content = cJSON_GetObjectItem(root, "content");
        if (content) {
            cJSON* info = cJSON_GetObjectItem(content, "info");
            if (info && info->type == cJSON_String) {
                cJSON* info_json = cJSON_Parse(info->valuestring);
                if (info_json) {
                    cJSON* ivw = cJSON_GetObjectItem(info_json, "ivw");
                    if (ivw) {
                        cJSON* angle = cJSON_GetObjectItem(ivw, "angle");
                        if (angle && angle->type == cJSON_Number) {
                            pthread_mutex_lock(&g_ctx.mutex);
                            g_ctx.angle = (int)angle->valuedouble;
                            g_ctx.awake = 1;
                            pthread_mutex_unlock(&g_ctx.mutex);
                            printf("[M2N] Wakeup, angle=%d\n", g_ctx.angle);
                        }
                    }
                    cJSON_Delete(info_json);
                }
            }
        }
    }
    
    cJSON_Delete(root);
}

// 处理控制消息（响应）
static void handle_control(const char* json_str, int len, uint16_t msg_id)
{
    cJSON* root = cJSON_Parse(json_str);
    if (!root) {
        m2n_send_ack(msg_id, -1, "Invalid JSON");
        return;
    }
    
    cJSON* type = cJSON_GetObjectItem(root, "type");
    if (!type) {
        m2n_send_ack(msg_id, -1, "Missing type");
        cJSON_Delete(root);
        return;
    }
    
    if (strcmp(type->valuestring, "manual_wakeup") == 0) {
        m2n_send_ack(msg_id, 0, "success");
        pthread_mutex_lock(&g_ctx.mutex);
        g_ctx.awake = 1;
        pthread_mutex_unlock(&g_ctx.mutex);
    }
    else if (strcmp(type->valuestring, "set_audio_port") == 0) {
        cJSON* content = cJSON_GetObjectItem(root, "content");
        if (content) {
            cJSON* enable = cJSON_GetObjectItem(content, "enable");
            if (enable && enable->type == cJSON_Number) {
                m2n_set_audio_port_enable(enable->valueint);
                m2n_send_ack(msg_id, 0, "success");
            } else {
                m2n_send_ack(msg_id, -1, "Invalid enable");
            }
        } else {
            m2n_send_ack(msg_id, -1, "Missing content");
        }
    }
    else if (strcmp(type->valuestring, "get_audio_port_status") == 0) {
        char status[64];
        snprintf(status, sizeof(status), "{\"enable\":%d}", g_ctx.config.enable_audio_port);
        m2n_send_ack(msg_id, 0, status);
    }
    else if (strcmp(type->valuestring, "version") == 0) {
        m2n_send_ack(msg_id, 0, "WHEELTEC mic v2.0");
    }
    else {
        char err[128];
        snprintf(err, sizeof(err), "Unknown type: %s", type->valuestring);
        m2n_send_ack(msg_id, -1, err);
    }
    
    cJSON_Delete(root);
}

// 处理接收到的消息
static void process_message(const unsigned char* buf, int len)
{
    if (len < 7) return;
    
    uint8_t msg_type = buf[2];
    int data_len = buf[3] | (buf[4] << 8);
    uint16_t msg_id = buf[5] | (buf[6] << 8);
    const unsigned char* data = buf + 7;
    
    switch (msg_type) {
        case MSG_HANDSHAKE:
            if (data_len >= 4 && data[0] == 0xA5) {
                pthread_mutex_lock(&g_ctx.mutex);
                if (g_ctx.handshake_state != HANDSHAKE_CONFIRMED) {
                    g_ctx.handshake_state = HANDSHAKE_CONFIRMED;
                    printf("[M2N] Handshake confirmed\n");
                    send_handshake_ack(msg_id);
                }
                pthread_mutex_unlock(&g_ctx.mutex);
            }
            break;
            
        case MSG_DEVICE: {
            char json[JSON_BUF_SIZE] = {0};
            int copy_len = data_len < JSON_BUF_SIZE-1 ? data_len : JSON_BUF_SIZE-1;
            memcpy(json, data, copy_len);
            handle_wakeup(json, copy_len);
            break;
        }
        
        case MSG_USER_DATA: {
            char json[JSON_BUF_SIZE] = {0};
            int copy_len = data_len < JSON_BUF_SIZE-1 ? data_len : JSON_BUF_SIZE-1;
            memcpy(json, data, copy_len);
            printf("[M2N] Received: %s\n", json);
            handle_control(json, copy_len, msg_id);
            break;
        }
        
        case MSG_AUDIO_DATA:
            save_audio(data, data_len);
            break;
            
        default:
            printf("[M2N] Unknown type: 0x%02X\n", msg_type);
            break;
    }
}

// 控制串口数据处理
int m2n_process_byte(unsigned char byte)
{
    if (!g_ctx.initialized) return -1;
    
    static unsigned char buf[FRAME_BUF_SIZE];
    static int len = 0;
    
    buf[len++] = byte;
    
    if (len >= 2 && (buf[0] != FRAME_HEADER || buf[1] != USER_ID)) {
        memmove(buf, buf + 1, len - 1);
        len--;
        return 0;
    }
    
    if (len >= 7) {
        int data_len = buf[3] | (buf[4] << 8);
        int total_len = 7 + data_len + 1;
        
        if (total_len > FRAME_BUF_SIZE) {
            len = 0;
            return 0;
        }
        
        if (len == total_len) {
            unsigned char checksum = calc_checksum(buf, total_len - 1);
            if (checksum == buf[total_len - 1]) {
                process_message(buf, total_len);
            } else {
                printf("[M2N] Checksum error\n");
            }
            len = 0;
        } else if (len > total_len) {
            len = 0;
        }
    }
    
    return 0;
}

// 音频串口接收线程
static void* audio_thread_func(void* arg)
{
    unsigned char read_buf[READ_BUF_SIZE];
    unsigned char frame_buf[FRAME_BUF_SIZE];
    int frame_len = 0;
    int total_bytes = 0;
    int valid_frames = 0;
    
    printf("[M2N] Audio thread started\n");
    
    while (g_ctx.initialized && g_ctx.config.enable_audio_port) {
        if (g_ctx.audio_fd < 0) {
            usleep(100000);
            continue;
        }
        
        int n = read(g_ctx.audio_fd, read_buf, sizeof(read_buf));
        if (n <= 0) {
            usleep(1000);
            continue;
        }
        
        total_bytes += n;
        
        for (int i = 0; i < n; i++) {
            frame_buf[frame_len++] = read_buf[i];
            
            while (frame_len >= 7) {
                int header_pos = -1;
                for (int j = 0; j <= frame_len - 7; j++) {
                    if (frame_buf[j] == FRAME_HEADER && frame_buf[j+1] == USER_ID) {
                        header_pos = j;
                        break;
                    }
                }
                
                if (header_pos == -1) {
                    frame_len = 0;
                    break;
                }
                
                if (header_pos > 0) {
                    memmove(frame_buf, frame_buf + header_pos, frame_len - header_pos);
                    frame_len -= header_pos;
                    continue;
                }
                
                int data_len = frame_buf[3] | (frame_buf[4] << 8);
                int total_len = 7 + data_len + 1;
                
                if (total_len < 8 || total_len > FRAME_BUF_SIZE) {
                    memmove(frame_buf, frame_buf + 1, frame_len - 1);
                    frame_len--;
                    continue;
                }
                
                if (frame_len < total_len) break;
                
                unsigned char checksum = calc_checksum(frame_buf, total_len - 1);
                if (checksum == frame_buf[total_len - 1]) {
                    if (frame_buf[2] == MSG_AUDIO_DATA) {
                        valid_frames++;
                        save_audio(frame_buf + 7, data_len);
                        // if (valid_frames % 50 == 0) {
                        //     printf("[M2N] Audio frames: %d\n", valid_frames);
                        // }
                    }
                }
                
                if (frame_len > total_len) {
                    memmove(frame_buf, frame_buf + total_len, frame_len - total_len);
                    frame_len -= total_len;
                } else {
                    frame_len = 0;
                }
            }
        }
        
        static int last_print = 0;
        if (total_bytes - last_print > 1024 * 1024) {
            last_print = total_bytes;
        }
        
        usleep(1000);
    }
    
    printf("[M2N] Audio stopped: %d bytes, %d frames\n", total_bytes, valid_frames);
    return NULL;
}

// ==================== 公共接口 ====================

int m2n_awake(void)
{
    if (!g_ctx.initialized) return 0;
    pthread_mutex_lock(&g_ctx.mutex);
    int awake = g_ctx.awake;
    pthread_mutex_unlock(&g_ctx.mutex);
    return awake;
}

int m2n_get_angle(void)
{
    if (!g_ctx.initialized) return 0;
    pthread_mutex_lock(&g_ctx.mutex);
    int angle = g_ctx.angle;
    pthread_mutex_unlock(&g_ctx.mutex);
    return angle;
}

void m2n_clear_awake(void)
{
    if (!g_ctx.initialized) return;
    pthread_mutex_lock(&g_ctx.mutex);
    g_ctx.awake = 0;
    pthread_mutex_unlock(&g_ctx.mutex);
}

int m2n_handshake_done(void)
{
    if (!g_ctx.initialized) return 0;
    pthread_mutex_lock(&g_ctx.mutex);
    int done = (g_ctx.handshake_state == HANDSHAKE_CONFIRMED);
    pthread_mutex_unlock(&g_ctx.mutex);
    return done;
}

int m2n_set_audio_port_enable(int enable)
{
    if (!g_ctx.initialized) return -1;
    
    pthread_mutex_lock(&g_ctx.mutex);
    
    if (enable && !g_ctx.config.enable_audio_port) {
        g_ctx.config.enable_audio_port = 1;
        
        if (g_ctx.audio_fd < 0) {
            g_ctx.audio_fd = open_serial(g_ctx.config.audio_port, g_ctx.config.baudrate);
        }
        
        if (g_ctx.audio_fd >= 0) {
            tcflush(g_ctx.audio_fd, TCIFLUSH);
            unsigned char discard[4096];
            while (read(g_ctx.audio_fd, discard, sizeof(discard)) > 0);
            pthread_create(&g_audio_thread, NULL, audio_thread_func, NULL);
            printf("[M2N] Audio port enabled\n");
        } else {
            g_ctx.config.enable_audio_port = 0;
            pthread_mutex_unlock(&g_ctx.mutex);
            return -1;
        }
    } else if (!enable && g_ctx.config.enable_audio_port) {
        g_ctx.config.enable_audio_port = 0;
        
        if (g_ctx.audio_fd >= 0) {
            close(g_ctx.audio_fd);
            g_ctx.audio_fd = -1;
        }
        if (g_ctx.audio_file) {
            fclose(g_ctx.audio_file);
            g_ctx.audio_file = NULL;
        }
        printf("[M2N] Audio port disabled\n");
    }
    
    pthread_mutex_unlock(&g_ctx.mutex);
    return 0;
}

int m2n_get_audio_port_enable(void)
{
    if (!g_ctx.initialized) return 0;
    pthread_mutex_lock(&g_ctx.mutex);
    int enable = g_ctx.config.enable_audio_port;
    pthread_mutex_unlock(&g_ctx.mutex);
    return enable;
}

static void* handshake_thread_func(void* arg)
{
    send_handshake_ack(0);
    usleep(500000);
    
    pthread_mutex_lock(&g_ctx.mutex);
    if (g_ctx.handshake_state != HANDSHAKE_CONFIRMED) {
        g_ctx.handshake_state = HANDSHAKE_CONFIRMED;
    }
    pthread_mutex_unlock(&g_ctx.mutex);
    
    return NULL;
}

int m2n_init(const m2n_config_t* config)
{
    if (g_ctx.initialized) return 0;
    
    memset(&g_ctx, 0, sizeof(g_ctx));
    
    if (config) {
        g_ctx.config = *config;
    } else {
        g_ctx.config.control_port = "/dev/wheeltec_mic";
        g_ctx.config.audio_port = "/dev/wheeltec_mic_virtual";
        g_ctx.config.baudrate = B115200;
        g_ctx.config.enable_audio_port = 0;
        g_ctx.config.audio_port_save_file = 0;
        g_ctx.config.audio_save_path = "../audio/";
    }
    
    g_ctx.control_fd = open_serial(g_ctx.config.control_port, g_ctx.config.baudrate);
    if (g_ctx.control_fd < 0) {
        printf("[M2N] Failed to open control port\n");
        return -1;
    }
    
    if (g_ctx.config.enable_audio_port) {
        g_ctx.audio_fd = open_serial(g_ctx.config.audio_port, g_ctx.config.baudrate);
        if (g_ctx.audio_fd >= 0) {
            pthread_create(&g_audio_thread, NULL, audio_thread_func, NULL);
        } else {
            printf("[M2N] Warning: Failed to open audio port\n");
            g_ctx.config.enable_audio_port = 0;
        }
    } else {
        g_ctx.audio_fd = -1;
    }
    
    pthread_mutex_init(&g_ctx.mutex, NULL);
    g_ctx.initialized = 1;
    
    pthread_create(&g_handshake_thread, NULL, handshake_thread_func, NULL);
    
    printf("[M2N] Initialized (audio: %s)\n", 
           g_ctx.config.enable_audio_port ? "enabled" : "disabled");
    return 0;
}

void m2n_deinit(void)
{
    if (!g_ctx.initialized) return;
    
    printf("[M2N] Deinitializing...\n");
    g_ctx.initialized = 0;
    
    pthread_join(g_handshake_thread, NULL);
    if (g_audio_thread) pthread_join(g_audio_thread, NULL);
    
    if (g_ctx.audio_fd >= 0) close(g_ctx.audio_fd);
    if (g_ctx.control_fd >= 0) close(g_ctx.control_fd);
    if (g_ctx.audio_file) fclose(g_ctx.audio_file);
    
    pthread_mutex_destroy(&g_ctx.mutex);
    printf("[M2N] Deinitialized\n");
}

int m2n_get_control_fd(void) { return g_ctx.initialized ? g_ctx.control_fd : -1; }
int m2n_get_audio_fd(void) { return g_ctx.initialized ? g_ctx.audio_fd : -1; }