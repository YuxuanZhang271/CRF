# image capture

+ pkg: image_capture

+ config: viewpoints.yaml(capturing point)

+ node: image_capture_node

  

1. **seek for the safe location under radian.**

+ move J

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveJ', movej: {joint1: -180.00, joint2: -60.00, joint3: 60.00, joint4: -90.00, joint5: -90.00, joint6: 0.00}, speed: 0.1}"
(cadaver posture jonit1: -180)
~~~

+ moveL

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveL', movel: {x: 0.10, y: 0.0, z: 0.0}, speed: 0.1}"
~~~

+ moveR

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveR', mover: {joint: 'joint1', value: 10.0}, speed: 0.1}"
~~~



+ get the positions under radian

  ~~~bash
  ros2 topic echo /joint_states --once		
  ~~~

+ set the position in yaml

2. **run node**

+ run full_system

  ~~~bash
  ros2 launch sn_bringup full_system.launch.py
  ~~~

+ run image_capture_node

  ~~~bash
  ros2 run image_capture image_capture_node 
  ros2 run image_capture image_capture_node --ros-args -p save_depth:=false
  ~~~

+ call

  ~~~bash
  ros2 service call /image_capture/start std_srvs/srv/Trigger "{}"
  ~~~

  ~~~
  ros2 service call /image_capture/stop std_srvs/srv/Trigger "{}"
  ~~~


3. process images

+ process images

  ~~~
  cd ~/tool_dataset
  python process_images.py --ratio 0.5 --recursive
  ~~~


4. Voice command

   ~~~bash
   ros2 topic pub --once /voice_origin_words wheeltec_mic_msg/msg/VoiceOriginWords "{voice_origin_angle: 0, voice_words: '递过来'}" 
   ~~~
   



