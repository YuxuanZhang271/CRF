# Initial Position

+ move J

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveJ', movej: {joint1: -180.00, joint2: -60.00, joint3: 60.00, joint4: -90.00, joint5: -90.00, joint6: 0.00}, speed: 0.1}"
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveJ', movej: {joint1: -180.00, joint2: -81.5, joint3: 82.00, joint4: -90.00, joint5: -90.00, joint6: 0.00}, speed: 0.1}"
~~~

+ moveL

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveL', movel: {x: 0.0, y: 0.0, z: 0.1}, speed: 0.1}"
~~~

+ moveR

~~~bash
ros2 action send_goal -f /Move sn_data/action/Move "{action: 'MoveR', mover: {joint: 'joint1', value: 10.0}, speed: 0.1}"
~~~

+ voice command

~~~bash
ros2 topic pub --once /voice_origin_words wheeltec_mic_msg/msg/VoiceOriginWords "{voice_origin_angle: 0, voice_words: 'go back'}" 
~~~

+ call the gripper

~~~bash
ros2 service call /gripper/grasp&release&reset std_srvs/srv/Trigger "{}"
~~~

+ get current angle degrees

~~~bash
ros2 topic echo /joint_states --once | awk '/^name:/{section="name"; next} /^position:/{section="position"; next} /^[^ -]/{section=""; next} /^[[:space:]]*-[[:space:]]/{if(section=="name"){name[++n]=$2}else if(section=="position"){angle[++p]=$2}} END{for(i=1;i<=n && i<=p;i++) printf "%s: %.2f°\n", name[i], angle[i]*180/atan2(0,-1)}'
~~~

+ get current z based on world frame

~~~bash
ros2 run tf2_ros tf2_echo world tcp		
~~~

+ mqtt

~~~bash
python3 mqtt_broker/broker.py --bind 192.168.31.216 --port 1883

python3 mqtt_broker/console.py

ros2 launch sn_bringup full_system.launch.py \
  robot_ip:=169.254.81.250 \
  mqtt_host:=100.103.198.69 mqtt_port:=1883 \
  start_mic:=false operation_mode:=test/release
~~~

