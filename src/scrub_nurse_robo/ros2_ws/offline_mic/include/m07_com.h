/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: M07
@filename: m07_com.h
@brief: M07 串口通信协议头文件(唤醒后串口固定输出:DE 5B E2 77 57 EB 5E)
@version:       date:       author:            comments:
@v1.0           26-5-26                        initial version
*************************************************************************************/

#ifndef M07_COM_H
#define M07_COM_H

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <termios.h>
#include <errno.h>

// M07 协议常量
#define M07_FRAME_HEADER_0     0xDE
#define M07_FRAME_HEADER_1     0x5B

// 函数声明
int m07_init(const char* port, int baudrate);
void m07_deinit(void);
int m07_process_byte(unsigned char byte);
int m07_is_awake(void);
void m07_clear_awake(void);
int m07_get_serial_fd(void);
void m07_set_debug(int enable);

#endif // M07_COM_H