# Voice for ROS

## 1.Reference Files:

**ROS pdf** :*/home/coco/Nanjun_Li/Voice/语音模块客户资料/语音模块客户资料V6.0_20260617/2.离线命令词识别SDK使用教程(Linux、ROS)/ROS_SDK与使用教程/ROS2_SDK与使用教程*/语音模块ROS2功能使用教程v3.0_20260601.pdf

**语音包SDK（下载自讯飞）:** /home/coco/Nanjun_Li/Voice/ROS_Voice_Test/Linux_aitalk_exp1227_65f5a29a

**BNF Grammar:** /home/coco/Nanjun_Li/Voice/语音模块客户资料/语音模块客户资料V6.0_20260617/2.离线命令词识别SDK使用教程(Linux、ROS)/Linux_SDK与使用教程/Linux_SDK/2.改进版SDK（边录音边识别）/Linux_SDK/offline_mic_vad/doc/*.pdf

**Packages:**

+ **serial_ros2:** /home/coco/Nanjun_Li/Voice/ROS_Voice_Test

+ **wheeltec_mic:** /home/coco/Nanjun_Li/Voice/ROS_Voice_Test

## 2.Usage:

run the list command to check your device:

~~~bash
areaord -l 
~~~

Environment config: reference  **ROS pdf** 

copy the above **packages** to **ros2_ws/src**;

change: **use_mode** to **M2** ; 
change the **source path** in **user_interface.h**

replace the **common.jet**(got in SDK) file to your own

change all the **appid config** to your own (65f5a29a): 

~~~bash
conda deactivate
colcon build --packages-select serial
colcon build --packages-select wheeltec_mic_msg
colcon build --packages-select wheeltec_mic_ros2
source install/setup.bash
~~~

run the list command to rm build files:

~~~bash
rm -f install build log
~~~

change the wake up words:

~~~bash
ros2 service call /set_awake_word wheeltec_mic_msg/srv/SetAwakeWord
'{awake_word: "xiao3 wei1 xiao3 wei1",threshold: "900"}'
~~~



## 3.Reference URLs:

+ 开发指南文档请参考:http://doc.xfyun.cn/msc_windows
+ API接口文档请参考:http://mscdoc.xfyun.cn/windows/api

+ 离线版SDK：集成了离线命令词识别功能，命令词最大长度为16个汉字，需要先构建语法，然后指定使用的语法才可以正确识别出语音对应的文本，满足离线语音识别需求
  https://www.xfyun.cn/service/commandWord

## 4.Demo

/home/coco/Nanjun_Li/Voice/ROS_Voice_Test/Demo/*: 已成功跑通

run:

~~~bash
$source install/setup.bash
$ros2 launch wheeltec_mic_ros2 mic_init.launch.py //开启麦克风阵列初始化节点
$ros2 launch wheeltec_mic_ros2 base.launch.py
//开启小车功能初始化节点
~~~

