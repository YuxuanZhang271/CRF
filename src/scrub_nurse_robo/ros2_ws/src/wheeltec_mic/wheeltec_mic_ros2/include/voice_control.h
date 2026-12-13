#ifndef __VOICE_CONTROL_H_
#define __VOICE_CONTROL_H_

#include <mutex>
#include <cstdint>
#include <cstdio>
#include <iostream>
#include <unistd.h>
#include <sys/stat.h>
#include <play_path.h>
#include <samplerate.h>
#include <record_param.h>
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <std_msgs/msg/int8.hpp>
#include <std_msgs/msg/u_int32.hpp>
#include "user_interface.h"
#include "wheeltec_mic_msg/srv/get_offline_result.hpp"
#include "wheeltec_mic_msg/msg/voice_origin_words.hpp"
using namespace std;
#define RET_SUCCESS 0

extern UserData asr_data;
extern int whether_finised;
extern char *whole_result;
unsigned char* record_data;

class  SpeechProcess : public rclcpp::Node{
public:
	SpeechProcess(const std::string &node_name);
	~SpeechProcess();
	void run();

private:
	std::uint32_t latest_voice_angle_{0};
	bool voice_angle_valid_{false};
	std::mutex voice_angle_mutex_;

	int confidence;
	float time_per_order;
	std::thread timeout_thread_;
	bool record_thread_running_;
	std::string record_device_name;
	std::string device_type;
	std::atomic<bool> stop_timeout_check_{false};
	
	rclcpp::Time start_time_;
	rclcpp::Publisher<std_msgs::msg::String>::SharedPtr voice_words_pub;
	rclcpp::Service<wheeltec_mic_msg::srv::GetOfflineResult>::SharedPtr get_offline_result_srv_;
	
	rclcpp::Publisher<wheeltec_mic_msg::msg::VoiceOriginWords>::SharedPtr voice_origin_words_pub_;
	rclcpp::Subscription<std_msgs::msg::UInt32>::SharedPtr awake_angle_sub_;
	void awake_angle_callback(const std_msgs::msg::UInt32::SharedPtr msg);

	void timeoutCheckLoop();
	std::string s2s(const std::string &str);
	Effective_Result show_result(char* str);

	int filesize(const char *fname);
	int finish_record_sound();
	int init_asr_params();
	int get_record_sound(const char *file);
	int business_data_t(unsigned char* record);
	int record_params_init(record_handle_t* pcm_handle,record_params_t* params,const char* device_name);
	static snd_pcm_format_t get_formattype_from_params(record_params_t* params);
    int resample_audio(const short *input, int input_samples, 
                   short **output, int *output_samples, 
                   int channels, double ratio);
	
	bool Get_Offline_Recognise_Result(const std::shared_ptr<wheeltec_mic_msg::srv::GetOfflineResult::Request>& request,
										std::shared_ptr<wheeltec_mic_msg::srv::GetOfflineResult::Response>& response);
};

#endif