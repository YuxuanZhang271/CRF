/************************************************************************************************/
/* Copyright (c) 2023 WHEELTEC Technology, Inc   												*/
/* function:Command controller, command word recognition results into the corresponding action	*/
/* 功能：命令控制器，命令词识别结果转化为对应的执行动作													*/
/************************************************************************************************/
#include "command_recognition.h"
using namespace std;
using std::placeholders::_1;

/**************************************************************************
函数功能：语音播放函数（带播报完成标志）
**************************************************************************/
void Command::play_audio_feedback_with_flag(const std::string& audio_file) {
    // 先重置状态，确保之前的完成标志被清除
    g_play_state::reset();
    
    // 发布开始消息
    g_play_state::start();

    // 执行播放
    std::string full_path = audio_path + audio_file;
    std::string command = "aplay " + full_path;
    int ret = system(command.c_str());

    // 发布完成消息
    g_play_state::finish();
    
    if (ret != 0) {
        RCLCPP_ERROR(this->get_logger(), "播放音频失败: %s, 返回值: %d", 
                     full_path.c_str(), ret);
    }
}

/**************************************************************************
函数功能：语音播放函数
**************************************************************************/
void Command::play_audio_feedback(const std::string& audio_file) {
    if (device_type_ == "M07") {
        play_audio_feedback_with_flag(audio_file);
    } else {
        std::string command = "aplay " + audio_path + audio_file;
        system(command.c_str());
    }
}


/**************************************************************************
函数功能：寻找语音开启成功标志位sub回调函数
入口参数：voice_flag_msg  voice_control.cpp
返回  值：无
**************************************************************************/
void Command::voice_flag_Callback(std_msgs::msg::Int8::SharedPtr msg){
	voice_flag = msg->data;
    if (voice_flag){
        play_audio_feedback("/voice_control.wav");
        cout<<"语音打开成功"<<endl;
    }
}

/**************************************************************************
函数功能：离线命令词识别结果sub回调函数
入口参数：命令词字符串
返回  值：无
**************************************************************************/
void Command::voice_words_Callback(wheeltec_mic_msg::msg::VoiceOriginWords::SharedPtr msg){
	std::uint32_t voice_angle=msg->voice_origin_angle;
	/***语音指令***/
	string str1 = msg->voice_words;    //取传入数据

	string str2 = "复位";
	string str3 = "抓取"; 
	string str4 = "递送";
	string str5 = "小车右转";
	string str6 = "小车停";
	string str7 = "小车休眠";
	string str8 = "小车过来";
	string str9 = "小车去I点";
	string str10 = "小车去J点";
	string str11 = "小车去K点";
	string str12 = "失败3次-休眠";
	string str13 = "失败10次";
	string str14 = "遇到障碍物";
	string str15 = "小车唤醒";
	string str16 = "小车雷达跟随";
	string str17 = "关闭雷达跟随";
/***********************************
指令：小车前进
动作：底盘运动控制器使能，发布速度指令
***********************************/
	wheeltec_mic_msg::msg::VoiceOriginWords command;
	command.stamp=this->now();
	command.voice_origin_angle = voice_angle;
	if (str1 == str2){
		// play_audio_feedback("/car_front.wav");
		cout<<"好的：执行复位"<<endl;

		//remeber to change the type of voice_words into json
		command.voice_words = "move_to_startup_pose";
		cout<<command.stamp.sec<<endl;
		cout<<command.voice_words<<endl;
		cout<<command.voice_origin_angle<<endl;
		arm_command_pub->publish(command);
	}	
/***********************************
指令：小车后退
动作：底盘运动控制器使能，发布速度指令
***********************************/
	else if (str1 == str3){
		// play_audio_feedback("/car_back.wav");
		cout<<"好的：执行抓取"<<endl;
		
		//remeber to change the type of voice_words into json and add the target element
		command.voice_words = "executing_grasping";
		arm_command_pub->publish(command);
	}
/***********************************
指令：小车左转
动作：底盘运动控制器使能，发布速度指令
***********************************/
	else if (str1 == str4){
		cout<<"好的：执行递送"<<endl;
		
		//remeber to change the type of voice_words into json
		command.voice_words = "executing_delivery";
		arm_command_pub->publish(command);
	}
/***********************************
指令：小车右转
动作：底盘运动控制器使能，发布速度指令
***********************************/
	else if (str1 == str5){
		play_audio_feedback("/turn_right.wav");
		cout<<"好的：小车右转"<<endl;
	}
/***********************************
指令：小车停
动作：底盘运动控制器失能，发布速度空指令
***********************************/
	else if (str1 == str6){
		play_audio_feedback("/stop.wav");
		cout<<"好的：小车停"<<endl;
	}
/***********************************************
指令：小车休眠
动作：底盘运动控制器失能，发布速度空指令，唤醒标志位置零
***********************************************/
	else if (str1 == str7){
		// std_msgs::msg::Int8 awake_flag_msg;
		// awake_flag_msg.data = 0;
		// awake_flag_pub->publish(awake_flag_msg);

		play_audio_feedback("/sleep.wav");
		cout<<"小车休眠，等待下一次唤醒"<<endl;
	}
/***********************************
指令：小车过来
动作：寻找声源标志位置位
***********************************/
	else if (str1 == str8){
		play_audio_feedback("/search_voice.wav");
		cout<<"好的：小车寻找声源"<<endl;
	}
/***********************************
指令：小车去I点
动作：底盘运动控制器失能(导航控制)，发布目标点
***********************************/
	else if (str1 == str9){
       	play_audio_feedback("/OK.wav");
		cout<<"好的：小车自主导航至I点"<<endl;
	}
/***********************************
指令：小车去J点
动作：底盘运动控制器失能(导航控制)，发布目标点
***********************************/
	else if (str1 == str10){
		play_audio_feedback("/OK.wav");
		cout<<"好的：小车自主导航至J点"<<endl;
	}
/***********************************
指令：小车去K点
动作：底盘运动控制器失能(导航控制)，发布目标点
***********************************/
	else if (str1 == str11){
        play_audio_feedback("/OK.wav");
		cout<<"好的：小车自主导航至K点"<<endl;
	}
	else if (str1 == str12){
		cout<<"您已经连续【输入空指令or识别失败】3次，进入休眠，输入有效指令后计数清零"<<endl;
	}
	else if (str1 == str13){
		cout<<"您已经连续【输入空指令or识别失败】10次，累计达15次自动进入休眠，输入有效指令后计数清零"<<endl;
	}
/***********************************
辅助指令：遇到障碍物
动作：用户界面打印提醒
***********************************/
	else if (str1 == str14){
		play_audio_feedback("/Tracker.wav");
		cout<<"小车遇到障碍物，已停止运动"<<endl;
	}
/***********************************
辅助指令：小车唤醒
动作：用户界面打印提醒
***********************************/
	else if (str1 == str15){
		// play_audio_feedback("/awake.wav");
		usleep(100000);
		cout<<"小车已被唤醒，请说语音指令"<<endl;
	}
/***********************************
辅助指令：小车雷达跟随
动作：用户界面打印提醒并开启节点
***********************************/
	else if (str1 == str16){
		play_audio_feedback("/OK.wav");
		cout<<"好的：小车雷达跟随"<<endl;
	}
/***********************************
辅助指令：关闭雷达跟随
动作：用户界面打印提醒并关闭节点
***********************************/
	else if (str1 == str17 ){
		play_audio_feedback("/OK.wav");
		cout<<"好的：关闭雷达跟随"<<endl;
	}
}

Command::Command(const std::string &node_name,
	const rclcpp::NodeOptions &options)
: rclcpp::Node(node_name,options){
	RCLCPP_INFO(this->get_logger(),"%s node init!\n",node_name.c_str());
	/***声明参数并获取***/
	this->declare_parameter<string>("audio_path","");
	this->declare_parameter<std::string>("device_type", "default");
	this->get_parameter("audio_path",audio_path);
	this->get_parameter("device_type", device_type_);

	/***唤醒标志位话题发布者创建***/
	awake_flag_pub = this->create_publisher<std_msgs::msg::Int8>("awake_flag",10); 
	/***离线命令词识别结果话题订阅者创建***/
	voice_words_sub = this->create_subscription<wheeltec_mic_msg::msg::VoiceOriginWords>(
		"voice_origin_words",10,std::bind(&Command::voice_words_Callback,this,_1));
	/***寻找语音开启标志位话题订阅者创建***/
	voice_flag_sub = this->create_subscription<std_msgs::msg::Int8>(
		"voice_flag",10,std::bind(&Command::voice_flag_Callback,this,_1));
	
	
	arm_command_pub = this->create_publisher<wheeltec_mic_msg::msg::VoiceOriginWords>("arm_command", 10);

	g_play_state::init();

	sleep(4);
	cout<<"您可以语音控制啦!"<<endl;
	// cout<<"小车前进———————————>向前"<<endl;
	// cout<<"小车后退———————————>后退"<<endl;
	// cout<<"小车左转———————————>左转"<<endl;
	// cout<<"小车右转———————————>右转"<<endl;
	// cout<<"小车停———————————>停止"<<endl;
	// cout<<"小车休眠———————————>休眠，等待下一次唤醒"<<endl;
	// cout<<"小车过来———————————>寻找声源"<<endl;
	// cout<<"小车去I点———————————>小车自主导航至I点"<<endl;
	// cout<<"小车去J点———————————>小车自主导航至J点"<<endl;
	// cout<<"小车去K点———————————>小车自主导航至K点"<<endl;
	// cout<<"小车雷达跟随———————————>小车打开雷达跟随"<<endl;
	// cout<<"关闭雷达跟随———————————>小车关闭雷达跟随"<<endl;
}

void Command::run(){
	rclcpp::spin(shared_from_this());
}

Command::~Command(){
	RCLCPP_INFO(this->get_logger(),"command_recognition_node over!\n");
}

int main(int argc, char *argv[])
{
	rclcpp::init(argc,argv);
	auto node = std::make_shared<Command>("command_recognition",rclcpp::NodeOptions());
	rclcpp::spin(node);  
	rclcpp::shutdown();
	return 0;
}