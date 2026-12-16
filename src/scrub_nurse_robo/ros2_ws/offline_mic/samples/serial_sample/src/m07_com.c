/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M07
@filename: m07_com.c
@brief: M07 串口通信协议实现（精简版 - 只有唤醒检测）
@version:       date:       author:            comments:
@v1.0           26-5-26                        initial version
*************************************************************************************/

#include "m07_com.h"
#include <sys/time.h>

// 协议状态机
typedef enum {
    M07_STATE_IDLE,
    M07_STATE_GOT_DE,
    M07_STATE_GOT_5B
} m07_state_t;

// 内部数据结构
typedef struct {
    int serial_fd;
    int initialized;
    int debug_mode;
    
    m07_state_t state;
    int awake_flag;
    
    struct timeval last_awake_time;
    double min_interval;
} m07_context_t;

// 全局上下文
static m07_context_t g_m07_ctx = {0};

// 获取当前时间（秒）
static double get_time_seconds(void)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (double)tv.tv_sec + (double)tv.tv_usec / 1000000.0;
}

// 更新最后唤醒时间
static void update_last_awake_time(void)
{
    gettimeofday(&g_m07_ctx.last_awake_time, NULL);
}

// 打开串口
static int m07_open_serial(const char* port, int baudrate)
{
    int fd = open(port, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        printf("[M07] Failed to open %s: %s\n", port, strerror(errno));
        return -1;
    }
    
    // 恢复为阻塞模式
    if (fcntl(fd, F_SETFL, 0) < 0) {
        printf("[M07] fcntl failed!\n");
    }
    
    struct termios tty;
    if (tcgetattr(fd, &tty) != 0) {
        close(fd);
        return -1;
    }
    
    // 设置波特率
    speed_t speed;
    switch (baudrate) {
        case 9600:   speed = B9600; break;
        case 19200:  speed = B19200; break;
        case 38400:  speed = B38400; break;
        case 57600:  speed = B57600; break;
        case 115200: speed = B115200; break;
        default:     speed = B115200; break;
    }
    cfsetispeed(&tty, speed);
    cfsetospeed(&tty, speed);
    
    // 8N1 配置
    tty.c_cflag &= ~PARENB;
    tty.c_cflag &= ~CSTOPB;
    tty.c_cflag &= ~CSIZE;
    tty.c_cflag |= CS8;
    tty.c_cflag &= ~CRTSCTS;
    tty.c_cflag |= CREAD | CLOCAL;
    
    tty.c_iflag &= ~(IXON | IXOFF | IXANY);
    tty.c_lflag &= ~(ICANON | ECHO | ECHOE | ISIG);
    tty.c_oflag &= ~OPOST;
    
    tty.c_cc[VMIN] = 0;
    tty.c_cc[VTIME] = 10;
    
    tcflush(fd, TCIOFLUSH);
    tcsetattr(fd, TCSANOW, &tty);
    
    printf("[M07] Opened %s @ %d baud\n", port, baudrate);
    return fd;
}

// 关闭串口
static void m07_close_serial(void)
{
    if (g_m07_ctx.serial_fd >= 0) {
        close(g_m07_ctx.serial_fd);
        g_m07_ctx.serial_fd = -1;
    }
}

// 处理唤醒事件
static void m07_handle_wakeup(void)
{
    double now = get_time_seconds();
    double last = (double)g_m07_ctx.last_awake_time.tv_sec + 
                  (double)g_m07_ctx.last_awake_time.tv_usec / 1000000.0;
    double interval = now - last;
    
    if (interval >= g_m07_ctx.min_interval) {
        g_m07_ctx.awake_flag = 1;
        update_last_awake_time();
        printf("[M07] Wakeup detected!\n");
    } else if (g_m07_ctx.debug_mode) {
        printf("[M07] Wakeup ignored (%.2fs < %.2fs)\n", interval, g_m07_ctx.min_interval);
    }
}

// 处理单个字节（状态机）
int m07_process_byte(unsigned char byte)
{
    if (!g_m07_ctx.initialized) return -1;
    
    switch (g_m07_ctx.state) {
        case M07_STATE_IDLE:
            if (byte == M07_FRAME_HEADER_0) {
                g_m07_ctx.state = M07_STATE_GOT_DE;
            }
            break;
            
        case M07_STATE_GOT_DE:
            if (byte == M07_FRAME_HEADER_1) {
                g_m07_ctx.state = M07_STATE_GOT_5B;
            } else {
                g_m07_ctx.state = M07_STATE_IDLE;
            }
            break;
            
        case M07_STATE_GOT_5B:
            // 第三个字节非0表示唤醒
            if (byte != 0) {
                m07_handle_wakeup();
            }
            g_m07_ctx.state = M07_STATE_IDLE;
            break;
            
        default:
            g_m07_ctx.state = M07_STATE_IDLE;
            break;
    }
    
    return 0;
}

// ==================== 公共接口 ====================

int m07_init(const char* port, int baudrate)
{
    if (g_m07_ctx.initialized) {
        return 0;
    }
    
    memset(&g_m07_ctx, 0, sizeof(g_m07_ctx));
    
    const char* port_name = port ? port : "/dev/wheeltec_mic";
    int baud = (baudrate > 0) ? baudrate : 115200;
    
    g_m07_ctx.state = M07_STATE_IDLE;
    g_m07_ctx.debug_mode = 0;
    g_m07_ctx.min_interval = 1.0;
    g_m07_ctx.awake_flag = 0;
    
    update_last_awake_time();
    
    g_m07_ctx.serial_fd = m07_open_serial(port_name, baud);
    if (g_m07_ctx.serial_fd < 0) {
        return -1;
    }
    
    g_m07_ctx.initialized = 1;
    
    printf("[M07] Initialized on %s\n", port_name);
    return 0;
}

void m07_deinit(void)
{
    if (!g_m07_ctx.initialized) return;
    m07_close_serial();
    g_m07_ctx.initialized = 0;
    printf("[M07] Deinitialized\n");
}

int m07_is_awake(void)
{
    if (!g_m07_ctx.initialized) return 0;
    
    // 读取并处理串口数据
    unsigned char buf[256];
    int n = read(g_m07_ctx.serial_fd, buf, sizeof(buf));
    if (n > 0) {
        for (int i = 0; i < n; i++) {
            m07_process_byte(buf[i]);
        }
    }
    
    return g_m07_ctx.awake_flag;
}

void m07_clear_awake(void)
{
    if (!g_m07_ctx.initialized) return;
    g_m07_ctx.awake_flag = 0;
}

int m07_get_serial_fd(void)
{
    return g_m07_ctx.initialized ? g_m07_ctx.serial_fd : -1;
}

void m07_set_debug(int enable)
{
    g_m07_ctx.debug_mode = enable;
    printf("[M07] Debug mode: %s\n", enable ? "ON" : "OFF");
}