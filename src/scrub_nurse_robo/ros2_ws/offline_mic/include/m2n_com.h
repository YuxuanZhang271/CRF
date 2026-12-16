/*************************************************************************************
@company: WHEELTEC (Dongguan) Co., Ltd
@product: NEW M2
@filename: m2n_com.h
@brief: M2N 串口通信协议头文件（新版，支持双串口）
@version:       date:       author:            comments:
@v1.0           26-5-15                         initial version
*************************************************************************************/

#ifndef __M2N_COM_H__
#define __M2N_COM_H__

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>
#include <pthread.h>
#include <cjson/cJSON.h>
#include <termios.h>

#ifdef __cplusplus
extern "C" {
#endif

// M2N配置结构体
typedef struct {
    const char* control_port;       // 控制串口路径，默认 "/dev/wheeltec_mic"
    const char* audio_port;         // 音频串口路径，默认 "/dev/wheeltec_mic_virtual"
    speed_t baudrate;               // 波特率，默认 B115200
    int enable_audio_port;          // 是否启用音频串口，默认 0（关闭）
    int audio_port_save_file;       // 是否将音频保存到文件，默认 0
    const char* audio_save_path;    // 音频保存路径，默认 "../audio/"
} m2n_config_t;

/**
 * @brief 初始化M2N协议
 * @param config 配置参数（可为NULL，使用默认配置）
 * @return 0成功, -1失败
 */
int m2n_init(const m2n_config_t* config);

/**
 * @brief 处理控制串口接收到的字节
 * @param byte 接收到的字节
 * @return 0成功, -1失败
 */
int m2n_process_byte(unsigned char byte);

/**
 * @brief 处理音频串口接收到的音频数据
 * @param data 音频数据
 * @param len 数据长度
 * @return 0成功, -1失败
 */
int m2n_process_audio_data(const unsigned char* data, int len);

/**
 * @brief 发送音频数据到虚拟串口
 * @param data 音频数据
 * @param len 数据长度
 * @return 0成功, -1失败
 */
int m2n_send_audio(const unsigned char* data, int len);

/**
 * @brief 获取唤醒状态
 * @return 1已唤醒, 0未唤醒
 */
int m2n_awake(void);

/**
 * @brief 获取角度值
 * @return 角度值
 */
int m2n_get_angle(void);

/**
 * @brief 清除唤醒状态
 */
void m2n_clear_awake(void);

/**
 * @brief 检查握手是否完成
 * @return 1完成, 0未完成
 */
int m2n_handshake_done(void);

/**
 * @brief 发送消息
 * @param msg_type 消息类型
 * @param data 消息数据
 * @param data_len 数据长度
 * @return 0成功, -1失败
 */
int m2n_send_message(uint8_t msg_type, const unsigned char* data, uint16_t data_len);

/**
 * @brief 发送确认消息
 * @param msg_id 消息ID
 * @param code 返回码
 * @param content 返回内容
 * @return 0成功, -1失败
 */
int m2n_send_ack(uint16_t msg_id, int code, const char* content);

/**
 * @brief 设置音频串口开关状态
 * @param enable 1开启, 0关闭
 * @return 0成功, -1失败
 */
int m2n_set_audio_port_enable(int enable);

/**
 * @brief 获取音频串口开关状态
 * @return 1开启, 0关闭
 */
int m2n_get_audio_port_enable(void);

/**
 * @brief 反初始化M2N协议
 */
void m2n_deinit(void);
/**
 * @brief 发送消息（指定消息ID）
 */
int m2n_send_message_with_id(uint16_t msg_id, uint8_t msg_type, const unsigned char* data, uint16_t data_len);

int m2n_get_control_fd(void);
int m2n_get_audio_fd(void);

#ifdef __cplusplus
}
#endif

#endif