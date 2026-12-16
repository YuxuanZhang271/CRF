/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: 4/6mic
@filename: m2_com.h
@brief: M2 串口通信协议头文件
@version:       date:       author:            comments:
@v1.0           22-4-16      choi              com
@v2.0           26-5-18      hj                
*************************************************************************************/

#ifndef __M2_COM_H__
#define __M2_COM_H__

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <termios.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <cjson/cJSON.h>
#include <pthread.h>

// 设备类型
typedef enum {
    DEVICE_M2 = 0,
    DEVICE_M2N = 1,
    DEVICE_M07 = 2
} device_type_t;

// 全局变量
extern device_type_t current_device;
extern int angle_int;
extern int if_awake;
extern int record_finish;
extern unsigned char Receive_Data[1024];

#ifdef __cplusplus
extern "C" {
#endif

// 函数声明
int set_opt(int fd, int nSpeed, int nBits, unsigned char nEvent, int nStop);
int open_port(char* uartname);
int deal_with_m2(unsigned char buffer);
int deal_with_message(unsigned char buffer);
short data_trans(unsigned char data_high, unsigned char data_low);
unsigned char check_sum(int count_num);
int get_serial_fd(void);
void set_device_type(device_type_t type);
int m07_device_init(const char* port, int baudrate);

#ifdef __cplusplus
}
#endif

#endif