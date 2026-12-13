#ifndef __CALL_COMMAND_RECOGNITION_H_
#define __CALL_COMMAND_RECOGNITION_H_

#include <iostream>
#include <vector>
#include <unistd.h>
#include <inttypes.h>
#include <play_path.h>
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <std_msgs/msg/int8.hpp>
#include <std_msgs/msg/int32.hpp>
#include <wheeltec_mic_msg/msg/voice_origin_words.hpp>
using namespace std;
using std::placeholders::_1;
using std::placeholders::_2;
class Command : public rclcpp::Node{
public:
	Command(const std::string &node_name,
         const rclcpp::NodeOptions &options);
	~Command();
	void run();

private:
	int voice_flag = 0;
    rclcpp::Publisher<wheeltec_mic_msg::msg::VoiceOriginWords>::SharedPtr arm_command_pub;

	rclcpp::Publisher<std_msgs::msg::Int8>::SharedPtr awake_flag_pub;
    rclcpp::Subscription<std_msgs::msg::Int8>::SharedPtr voice_flag_sub;
    rclcpp::Subscription<wheeltec_mic_msg::msg::VoiceOriginWords>::SharedPtr voice_words_sub;
    
    void voice_flag_Callback(const std_msgs::msg::Int8::SharedPtr msg);
    void voice_words_Callback(const wheeltec_mic_msg::msg::VoiceOriginWords::SharedPtr msg);
    void play_audio_feedback(const std::string& audio_file);
    void play_audio_feedback_with_flag(const std::string& audio_file);
	
};

#endif
