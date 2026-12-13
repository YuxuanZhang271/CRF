#!/usr/bin/env python3
"""Publish each new hand sample in the delivery frame; trigger starts a session."""  # 说明当前模块或方法的用途

import math  # 导入距离、角度和有限数值检查所需的数学函数

import rclpy  # 导入 ROS 2 Python 通信及节点管理接口
from geometry_msgs.msg import PoseStamped  # 导入带采集时间和坐标系的位姿消息
from rclpy.node import Node  # 导入 ROS 2 节点基类，用于管理参数、订阅和服务
from rclpy.qos import qos_profile_sensor_data  # 导入适合相机图像的传感器 QoS 配置
from sn_control_interfaces.msg import PlacingCommand  # 导入一次性启动递送会话的命令消息
from std_srvs.srv import Trigger  # 导入无额外参数的启动、停止与夹爪释放服务类型
from std_msgs.msg import Bool  # 导入手部有效性及检测使能使用的布尔消息
from tf2_ros import Buffer, TransformException, TransformListener  # 导入 TF 缓存、查询异常与变换监听器
import tf_transformations  # 导入四元数到旋转矩阵的转换函数


class HandPoseSendNode(Node):  # 定义持续转换手腕坐标并提供启动服务的 ROS 节点
    def __init__(self):  # 初始化对象所需的缓存、参数和通信接口
        super().__init__('hand_pose_send_node')  # 初始化对象所需的缓存、参数和通信接口
        self.declare_parameter('delivery_frame', 'world')  # 递送公共坐标系，须与手部发送节点和 MoveIt 位姿参考系一致
        self.declare_parameter('hand_pose_timeout_sec', 0.5)  # 设置手部样本最大允许年龄（秒）
        self.delivery_frame = self.get_parameter('delivery_frame').value  # 读取与控制节点一致的递送公共坐标系，默认 world
        self.pose_timeout = float(self.get_parameter('hand_pose_timeout_sec').value)  # 读取手部测量在接收和启动时的有效期限（秒）
        if not math.isfinite(self.pose_timeout) or self.pose_timeout <= 0.0:  # 拒绝非有限或不大于零的样本有效期配置
            raise ValueError('hand_pose_timeout_sec must be finite and positive')  # 拒绝当前非法参数或退化数据，交由调用方处理失败
        self.tf_buffer_ = Buffer()  # 创建历史 TF 缓存，转换图像采集时刻的手腕位置
        self.tf_listener = TransformListener(self.tf_buffer_, self)  # 订阅 TF 流并填入发送节点的变换缓存
        self.latest_hand_pose = None  # 清除可用于启动递送的旧手腕位姿
        self.last_input_stamp = None  # 初始化输入时间边界，用于拒绝重复和倒序样本
        self.pending_poses = []  # 创建等待图像采集时刻 TF 的有限样本队列
        self.transform_timer = self.create_timer(0.02, self.publish_pending_pose)  # 每二十毫秒重试待转换测量，允许 TF 略晚于图像到达
        self.world_pose_publisher = self.create_publisher(  # 创建连续 world 手腕位姿发布器，与一次性启动命令分离
            PoseStamped, '/delivery/hand_pose', 1)  # 使用位姿消息和单条队列，优先让控制器获得最新位置
        self.placing_command_publisher_ = self.create_publisher(  # 保留原有递送命令话题，用于启动一次跟踪会话
            PlacingCommand, '/placing_command', 1)  # 启动命令最多缓存一条，不把所有检测帧都作为新任务
        self.hand_posestamped_subscriber_ = self.create_subscription(  # 持续订阅工具相机检测器发布的右手手掌三维测量
            PoseStamped, '/hand_pose/right', self.hand_posestamped_callback,  # 每条右手位姿都经过时效检查并尝试转换坐标
            qos_profile_sensor_data)  # 完成图像订阅，使用与相机发布端兼容的传感器 QoS
        self.visibility_sub = self.create_subscription(  # 订阅右手有效性，无手时立即清空启动和转换缓存
            Bool, '/hand_pose/right_visible', self.visibility_callback, 1)  # 只保留最新的手部有效性通知
        self.trigger_service = self.create_service(  # 沿用原有启动递送的 Trigger 服务入口
            Trigger, 'trigger_placing_command', self.trigger_placing_command_callback)  # 把启动检查结果写入 Trigger 服务响应
        self.get_logger().info('Publishing live world hand poses; trigger starts tracking delivery.')  # 输出流程状态日志

    def visibility_callback(self, msg):  # 在手部不可用时清除旧目标或暂停跟踪
        if not msg.data:  # 收到当前手部无效的通知时，清除该阶段的目标缓存或确认计时
            self.pending_poses.clear()  # 丢手时清空待转换样本，避免迟到 TF 恢复旧目标
            self.latest_hand_pose = None  # 清除可用于启动递送的旧手腕位姿

    def hand_posestamped_callback(self, msg):  # 接收新鲜手腕测量并加入待转换队列
        stamp = rclpy.time.Time.from_msg(msg.header.stamp)  # 读取图像或位姿消息的原始采集时刻
        age = (self.get_clock().now() - stamp).nanoseconds / 1e9  # 用当前 ROS 时间计算采集年龄，并由纳秒换算为秒
        if not 0.0 <= age <= self.pose_timeout or not msg.header.frame_id:  # 拒绝未来、过期或缺少来源坐标系的手腕消息
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        if self.last_input_stamp is not None and stamp.nanoseconds <= self.last_input_stamp:  # 忽略重复和倒序位姿，避免从缓存回退到旧手部位置
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.last_input_stamp = stamp.nanoseconds  # 记录本次输入时间戳，后续只接收更新的测量
        position = msg.pose.position  # 取出相机坐标中的手腕位置，姿态不参与位置变换
        if not all(math.isfinite(v) for v in (position.x, position.y, position.z)):  # 三个位移分量必须都为有限数，才能变换为运动参考位置
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.pending_poses.append(msg)  # 将新的有效测量加入待转换队列
        self.pending_poses = self.pending_poses[-10:]  # 只保留最近十个待转换样本，限制缓存造成的延迟
        self.publish_pending_pose()  # 尝试发布最新可按采集时刻转换的手部样本

    def publish_pending_pose(self):  # 尝试转换最新可用样本，并丢弃更老的缓存
        # TF can arrive shortly after the corresponding RGB image. Retain a
        # bounded set of samples and publish the newest transformable one.
        now = self.get_clock().now()  # 使用 ROS 时间判断图像采集时效，与单调超时计时分开
        self.pending_poses = [msg for msg in self.pending_poses if 0.0 <= (  # 保留采集时间仍在有效范围内的待转换样本
            now - rclpy.time.Time.from_msg(msg.header.stamp)).nanoseconds / 1e9 <= self.pose_timeout]  # 删除过期或未来样本，防止 TF 迟到时发布旧位置
        for msg in reversed(self.pending_poses):  # 从最新样本向前寻找已有对应历史 TF 的测量
            stamp = rclpy.time.Time.from_msg(msg.header.stamp)  # 读取图像或位姿消息的原始采集时刻
            try:  # 保护当前转换或异步操作，异常时由后续分支处理
                transform = self.tf_buffer_.lookup_transform(  # 查找图像采集瞬间的相机到公共坐标系变换
                    self.delivery_frame, msg.header.frame_id, stamp)  # 按真实采集时间查询，避免机械臂自身运动形成定位误差
            except TransformException:  # 本次转换、推理或异步请求异常时进入失败处理
                continue  # 跳过当前不可用样本，继续尝试其他候选数据
            self.publish_transformed_pose(msg, transform)  # 把该采集时刻的相机测量转换并发布到递送公共坐标系
            self.pending_poses = [pending for pending in self.pending_poses if  # 发布成功后，只保留比已发布样本更新的缓存
                                  rclpy.time.Time.from_msg(pending.header.stamp).nanoseconds  # 读取待保留样本的采集时间
                                  > stamp.nanoseconds]  # 丢弃已发布及更旧样本，避免后续倒序回放目标
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期

    def publish_transformed_pose(self, msg, transform):  # 应用坐标旋转和平移，发布公共坐标系中的手腕位置
        position = msg.pose.position  # 取出相机坐标中的手腕位置，姿态不参与位置变换
        rotation = transform.transform.rotation  # 取出相机到递送公共坐标系的旋转四元数
        matrix = tf_transformations.quaternion_matrix(  # 将该四元数转换为齐次旋转矩阵
            [rotation.x, rotation.y, rotation.z, rotation.w])  # 四元数顺序为 x、y、z、w，保持与 ROS 消息一致
        translation = transform.transform.translation  # 取出相机原点在公共坐标系中的平移量
        transformed = matrix[:3, :3] @ [position.x, position.y, position.z]  # 先用相机到递送坐标系的旋转矩阵旋转手腕位置
        result = PoseStamped()  # 创建带坐标系和时间戳的新位姿消息
        result.header.frame_id = self.delivery_frame  # 明确输出位姿使用递送公共坐标系，默认 world
        result.header.stamp = msg.header.stamp  # 转换坐标后仍保留原始图像时间，避免把旧测量伪装成新样本
        result.pose.position.x = float(transformed[0] + translation.x)  # 叠加坐标系平移，得到世界坐标 X
        result.pose.position.y = float(transformed[1] + translation.y)  # 叠加坐标系平移，得到世界坐标 Y
        result.pose.position.z = float(transformed[2] + translation.z)  # 叠加坐标系平移，得到世界坐标 Z
        q = msg.pose.orientation  # 掌面姿态必须和位置使用同一历史 TF，不能再写死机械臂目标姿态
        measured = (q.x, q.y, q.z, q.w)  # 四元数顺序与 ROS 一致
        length = math.sqrt(sum(v * v for v in measured))  # 全零表示检测器未能估计掌面方向
        if all(math.isfinite(v) for v in measured) and length > 1e-9:  # 仅转换有效视觉朝向
            transformed_q = tf_transformations.quaternion_multiply(  # 先应用相机到 world 的旋转，再应用掌面局部旋转
                [rotation.x, rotation.y, rotation.z, rotation.w], [v / length for v in measured])  # 绝不对全零姿态做归一化
            result.pose.orientation.x, result.pose.orientation.y, result.pose.orientation.z, result.pose.orientation.w = (float(v) for v in transformed_q)  # 输出 world 中的掌面方向
        else:  # 位置可靠但掌面法线未知时保留显式零哨兵
            result.pose.orientation.x = result.pose.orientation.y = result.pose.orientation.z = result.pose.orientation.w = 0.0  # 下游只按手心视线柔性旋转
        self.latest_hand_pose = result  # 缓存最近成功转换的测量，供触发服务检查是否可启动
        self.world_pose_publisher.publish(result)  # 发布本次有效的公共坐标系手腕测量

    def trigger_placing_command_callback(self, request, response):  # 把递送启动结果写入服务响应
        del request  # 丢弃本回调不使用的请求参数
        response.success, response.message = self.trigger_placing_command()  # 返回启动命令是否成功发布，以及失败或异步启动说明
        return response  # 返回 ROS 服务响应

    def trigger_placing_command(self):  # 发布异步递送请求，没有新鲜手部时由主控制器限时等待
        self.publish_pending_pose()  # 尝试发布最新可按采集时刻转换的手部样本
        fresh = False  # 缺失或过期样本仅表示需要等待，不能转换成零坐标目标
        if self.latest_hand_pose is not None:  # 只有已有缓存时才计算源时间年龄
            age = (self.get_clock().now() - rclpy.time.Time.from_msg(self.latest_hand_pose.header.stamp)).nanoseconds / 1e9  # 仍检查真实采集时刻
            fresh = 0.0 <= age <= self.pose_timeout  # 未来帧和过期帧都不作为启动位置
        command = PlacingCommand()  # 构造一次递送会话的启动消息
        command.target_pose = self.latest_hand_pose if fresh else PoseStamped()  # 空坐标系明确表示等待首帧，绝不填入 world 原点假目标
        command.trigger = True  # 标记为启动一次跟踪任务，而非直接执行单帧递送
        self.placing_command_publisher_.publish(command)  # 只发布一次启动命令，后续位置由实时位姿话题持续更新
        message = 'Tracking delivery start published' if fresh else 'Delivery request published; controller will wait for a fresh hand pose'  # 服务立即返回，避免阻塞相机回调和原三秒客户端期限
        return True, message + ' (inspect /delivery/state; completion is asynchronous)'  # 后续等待、跟踪及超时由同一主状态机负责


def main(args=None):  # 初始化 ROS 并运行节点，退出时清理资源
    rclpy.init(args=args)  # 初始化 ROS 上下文，并允许命令行覆盖节点参数
    node = HandPoseSendNode()  # 保存主 ROS 节点，通过HandPoseSendNode得到当前值
    try:  # 保护当前转换或异步操作，异常时由后续分支处理
        rclpy.spin(node)  # 持续处理图像、话题、服务和定时器回调
    finally:  # 无论正常退出还是出现异常，都执行资源清理
        node.destroy_node()  # 退出时销毁节点并释放它持有的资源
        rclpy.shutdown()  # 关闭 ROS 上下文


if __name__ == '__main__':  # 当__name__等于'__main__'时执行下方分支
    main()  # 作为脚本直接运行时启动节点入口
