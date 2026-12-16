/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: NEW M2
@filename: m2_com.c
@brief: M2 串口通信协议实现
@version:       date:       author:            comments:
@v1.0           22-4-16      choi                com
@v2.0           26-5-18      hj                  manual device selection
*************************************************************************************/

#include "m2_com.h"
#include "m2n_com.h"
#include "m07_com.h"

#define FRAME_HEADER      0XA5
#define USER_ID           0X01

// 全局变量
unsigned char Receive_Data[1024] = {0};
int angle_int = 0;
int if_awake = 0;

// 设备类型选择（默认M2）
device_type_t current_device = DEVICE_M2;
static int serial_fd = -1;

// 获取串口文件描述符
int get_serial_fd(void)
{
    return serial_fd;
}

// 手动设置设备类型
void set_device_type(device_type_t type)
{
    current_device = type;
    if (type == DEVICE_M2) {
        printf("[Device] Set to M2 \n");
    } else if (type == DEVICE_M2N)
    {
        printf("[Device] Set to M2N \n");
    } else {
        printf("[Device] Set to M07 \n");
    }
}

int deal_with_m07(unsigned char buffer)
{
    return m07_process_byte(buffer);
}

// M2协议处理函数
int deal_with_m2(unsigned char buffer)
{
    static int count = 0, frame_len = 0, msg_id = 0;
    Receive_Data[count] = buffer;
    
    if (Receive_Data[0] != FRAME_HEADER || (count == 1 && Receive_Data[1] != USER_ID)) {
        count = 0;
        frame_len = 0;
        msg_id = 0;
    } else {
        count++;
    }
    
    if (count == 7) {
        msg_id = data_trans(Receive_Data[6], Receive_Data[5]);
        frame_len = data_trans(Receive_Data[4], Receive_Data[3]) + 7 + 1;
    }
    
    if (count == frame_len) {
        unsigned char str[1024] = {0};
        cJSON *json1, *json2, *content, *info, *ivw, *angle;
        
        switch (Receive_Data[2]) {
            case 0X04:
                if (check_sum(frame_len - 1) == Receive_Data[frame_len - 1]) {
                    if_awake = 1;
                    record_finish = 1;
                    
                    for (int i = 0; i < frame_len - 8; i++) {
                        str[i] = Receive_Data[i + 7];
                    }
                    
                    json1 = cJSON_Parse(str);
                    content = cJSON_GetObjectItem(json1, "content");
                    info = cJSON_GetObjectItemCaseSensitive(content, "info");
                    json2 = cJSON_Parse(info->valuestring);
                    ivw = cJSON_GetObjectItem(json2, "ivw");
                    angle = cJSON_GetObjectItem(ivw, "angle");
                    angle_int = angle->valueint;
                    
                    cJSON_Delete(json1);
                    cJSON_Delete(json2);
                } else {
                    printf("[M2] check failed!\n");
                }
                break;
            default:
                break;
        }
        
        count = 0;
        frame_len = 0;
        msg_id = 0;
        memset(Receive_Data, 0, 1024);
    }
    return 0;
}

unsigned char check_sum(int count_num)
{
    unsigned char check_sum = 0;
    for (int i = 0; i < count_num; i++) {
        check_sum = check_sum + Receive_Data[i];
    }
    return ~check_sum + 1;
}

short data_trans(unsigned char data_high, unsigned char data_low)
{
    short transition_16 = 0;
    transition_16 |= data_high << 8;
    transition_16 |= data_low;
    return transition_16;
}

int open_port(char* uartname)
{
    serial_fd = open(uartname, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (-1 == serial_fd) {
        perror("Can't Open Serial Port");
        return -1;
    }
    
    // 恢复串口为阻塞状态
    if (fcntl(serial_fd, F_SETFL, 0) < 0) {
        printf("fcntl failed!\n");
    }
    
    return serial_fd;
}

int set_opt(int fd, int nSpeed, int nBits, unsigned char nEvent, int nStop)
{
    struct termios newtio, oldtio;
    if (tcgetattr(fd, &oldtio) != 0) {
        perror("SetupSerial 1");
        return -1;
    }
    
    bzero(&newtio, sizeof(newtio));
    newtio.c_cflag |= CLOCAL | CREAD;
    newtio.c_cflag &= ~CSIZE;
    
    switch (nBits) {
        case 7: newtio.c_cflag |= CS7; break;
        case 8: newtio.c_cflag |= CS8; break;
    }
    
    switch (nEvent) {
        case 'O':
            newtio.c_cflag |= PARENB;
            newtio.c_cflag |= PARODD;
            newtio.c_iflag |= (INPCK | ISTRIP);
            break;
        case 'E':
            newtio.c_iflag |= (INPCK | ISTRIP);
            newtio.c_cflag |= PARENB;
            newtio.c_cflag &= ~PARODD;
            break;
        case 'N':
            newtio.c_cflag &= ~PARENB;
            break;
    }
    
    switch (nSpeed) {
        case 115200:
            cfsetispeed(&newtio, B115200);
            cfsetospeed(&newtio, B115200);
            break;
        case 921600:
            cfsetispeed(&newtio, B921600);
            cfsetospeed(&newtio, B921600);
            break;
        default:
            cfsetispeed(&newtio, B9600);
            cfsetospeed(&newtio, B9600);
            break;
    }
    
    if (nStop == 1)
        newtio.c_cflag &= ~CSTOPB;
    else if (nStop == 2)
        newtio.c_cflag |= CSTOPB;
    
    newtio.c_cc[VTIME] = 0;
    newtio.c_cc[VMIN] = 0;
    tcflush(fd, TCIFLUSH);
    
    if ((tcsetattr(fd, TCSANOW, &newtio)) != 0) {
        perror("com set error");
        return -1;
    }
    return 0;
}

// 统一的消息处理入口
int deal_with_message(unsigned char buffer)
{
    if (current_device == DEVICE_M2) {
        return deal_with_m2(buffer);
    } else if (current_device == DEVICE_M2N) {
        return m2n_process_byte(buffer);
    } else if (current_device == DEVICE_M07) {
        return deal_with_m07(buffer);
    }
    return -1;
}

int m07_device_init(const char* port, int baudrate)
{
    return m07_init(port, baudrate);
}



