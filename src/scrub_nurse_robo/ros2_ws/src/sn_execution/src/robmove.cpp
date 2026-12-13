// RobMove.cpp:

// Required to include ROS2 and ROS2 Action Server:
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include <atomic>  // 导入原子变量，实现执行线程与 Action 回调之间的状态同步
#include <chrono>  // 导入取消检查与状态等待所需的时间单位
#include <cmath>  // 导入目标数值的有限性校验函数
#include <thread>  // 导入独立执行线程和短间隔等待工具

// Include the /Robmove ROS2 Action:
#include "sn_data/action/robmove.hpp"

// Include MoveIt!2:
#include <moveit/move_group_interface/move_group_interface_improved.h>
#include <moveit/planning_scene_interface/planning_scene_interface.h>

// Declaration of GLOBAL VARIABLE --> MoveIt!2 Interface:
moveit::planning_interface::MoveGroupInterface move_group_interface_ROB;

// Declaration of GLOBAL VARIABLE --> ROBOT PARAMETER:
std::string param_ROB = "none";

// =============================================================================== //
//  PARAM -> ROBOT:

class ros2_RobotParam : public rclcpp::Node
{
public:
    ros2_RobotParam() : Node("ros2_RobotParam") 
    {
        this->declare_parameter("ROB_PARAM", "none");
        param_ROB = this->get_parameter("ROB_PARAM").get_parameter_value().get<std::string>();
        RCLCPP_INFO(this->get_logger(), "ROB_PARAM received -> %s", param_ROB.c_str());
    }
private:
};

// =============================================================================== //
// ROS2 Action Server to move the ROBOT:

class ActionServer : public rclcpp::Node
{

public:
    using Robmove = sn_data::action::Robmove;
    using GoalHandle = rclcpp_action::ServerGoalHandle<Robmove>;

    explicit ActionServer(const rclcpp::NodeOptions & options = rclcpp::NodeOptions()) : Node("ros2srrc_RobMove", options){

        action_server_ = rclcpp_action::create_server<Robmove>(
            this,
            "/Robmove",
            std::bind(&ActionServer::handle_goal, this, std::placeholders::_1, std::placeholders::_2),
            std::bind(&ActionServer::handle_cancel, this, std::placeholders::_1),
            std::bind(&ActionServer::handle_accepted, this, std::placeholders::_1)
            );

        // A stop received during planning must also stop an execution that was
        // just being submitted. Reissue stop until this goal has terminated.
        cancel_timer_ = create_wall_timer(std::chrono::milliseconds(50), [this]() {  // 每五十毫秒重发停止，覆盖规划结束与执行提交之间的竞态
            if (active_goal_.load() && cancel_requested_.load()) {  // 只在当前仍有目标且已请求取消时周期重发停止
                move_group_interface_ROB.stop();  // 向 MoveIt 请求停止当前运动，实际停止仍由执行反馈确认
            }  // 结束当前条件分支或函数作用域
        });  // 结束取消定时器回调的注册

    }

private:
    rclcpp_action::Server<Robmove>::SharedPtr action_server_;
    rclcpp::TimerBase::SharedPtr cancel_timer_;  // 保存取消期间周期重发停止请求的定时器
    std::atomic<bool> active_goal_{false};  // 标记当前 Robmove 是否已被一个目标占用，禁止重叠执行
    std::atomic<bool> cancel_requested_{false};  // 锁存取消意图，规划期间收到取消也不能丢失

    rclcpp_action::GoalResponse handle_goal(const rclcpp_action::GoalUUID & uuid, std::shared_ptr<const Robmove::Goal> goal)
    {
        (void)uuid;  // 明确本回调不使用目标 UUID，避免未使用参数告警
        if (!std::isfinite(goal->speed) || goal->speed <= 0.0 || goal->speed > 1.0 ||  // 检查速度、位置和四元数分量均为有限数，拒绝非法目标
            !std::isfinite(goal->x) || !std::isfinite(goal->y) || !std::isfinite(goal->z) ||  // 检查速度、位置和四元数分量均为有限数，拒绝非法目标
            !std::isfinite(goal->qx) || !std::isfinite(goal->qy) ||  // 检查速度、位置和四元数分量均为有限数，拒绝非法目标
            !std::isfinite(goal->qz) || !std::isfinite(goal->qw) ||  // 检查速度、位置和四元数分量均为有限数，拒绝非法目标
            goal->qx * goal->qx + goal->qy * goal->qy +  // 检查目标四元数不是近零向量，避免无效旋转输入
            goal->qz * goal->qz + goal->qw * goal->qw < 1e-12) {  // 检查目标四元数不是近零向量，避免无效旋转输入
            return rclcpp_action::GoalResponse::REJECT;  // 拒绝非法目标或与现有运动重叠的请求
        }  // 结束当前条件分支或函数作用域
        bool expected = false;  // 仅允许从空闲状态原子地取得目标占用
        if (!active_goal_.compare_exchange_strong(expected, true)) {  // 原子地检查并取得占用；已被其他目标占用则拒绝
            RCLCPP_WARN(get_logger(), "Rejecting overlapping /Robmove goal.");  // 输出目标接受、取消或执行结果，便于定位当前流程阶段
            return rclcpp_action::GoalResponse::REJECT;  // 拒绝非法目标或与现有运动重叠的请求
        }  // 结束当前条件分支或函数作用域
        cancel_requested_.store(false);  // 新目标接受时清除上一次目标的取消标记
        RCLCPP_INFO(get_logger(), "RobMove (/Robmove) -> RECEIVED A ROBOT MOVEMENT REQUEST:");
        RCLCPP_INFO(get_logger(), "Movement TYPE -> %s", goal->type.c_str());
        RCLCPP_INFO(get_logger(), "Movement SPEED -> %.2f", goal->speed);
        RCLCPP_INFO(get_logger(), "Desired POSITION -> (x: %.3f, y: %.3f, z: %.3f)", goal->x, goal->y, goal->z);
        RCLCPP_INFO(get_logger(), "DESIRED ORIENTATION -> (qx: %.3f, qy: %.3f, qz: %.3f, qw: %.3f)", goal->qx, goal->qy, goal->qz, goal->qw);
        return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
    }

    void handle_accepted(const std::shared_ptr<GoalHandle> goal_handle)  // 服务端接受目标后启动独立执行线程
    {  // 开始当前回调或条件分支的作用域
        std::thread(  // 为当前目标创建异步执行线程，主回调线程保持可响应
            [this, goal_handle]() {  // 把服务端对象和当前目标句柄传入执行线程
                try {  // 保护规划和执行流程，异常时仍给客户端明确结果
                    execute(goal_handle);  // 执行当前目标的规划、运动和结果返回流程
                } catch (const std::exception & error) {  // 捕获规划或执行线程异常，停止运动并返回失败结果
                    move_group_interface_ROB.stop();  // 向 MoveIt 请求停止当前运动，实际停止仍由执行反馈确认
                    auto result = std::make_shared<Robmove::Result>();  // 创建本目标的业务结果对象
                    result->success = false;  // 取消或异常不能作为运动成功返回
                    result->message = std::string("RobMove exception: ") + error.what();  // 把执行异常内容写入失败结果，返回给上层状态机
                    if (!finish_cancellation(goal_handle, result)) {  // 若异常不是由取消导致，则按普通执行失败返回
                        active_goal_.store(false);  // 本段操作已结束，释放 Robmove 服务端的目标占用
                        goal_handle->abort(result);  // 以异常失败终态返回，避免客户端无限等待
                    }  // 结束当前条件分支或函数作用域
                }  // 结束当前条件分支或函数作用域
            }).detach();  // 让运动在线程中独立执行，主线程继续接收取消请求
    }  // 结束当前条件分支或函数作用域

    rclcpp_action::CancelResponse handle_cancel(const std::shared_ptr<GoalHandle> goal_handle)  // 处理客户端取消请求，锁存意图并调用 MoveIt 停止
    {  // 开始当前回调或条件分支的作用域
        RCLCPP_INFO(this->get_logger(), "Received a cancel request.");  // 输出目标接受、取消或执行结果，便于定位当前流程阶段
        cancel_requested_.store(true);  // 锁存当前目标的取消请求，供执行线程在各阶段检查
        move_group_interface_ROB.stop();  // 向 MoveIt 请求停止当前运动，实际停止仍由执行反馈确认
        (void)goal_handle;  // 当前取消回调只锁存意图，句柄终态交给执行线程处理
        return rclcpp_action::CancelResponse::ACCEPT;  // 接受取消请求，终态将在执行线程中统一返回
    }  // 结束当前条件分支或函数作用域

    bool finish_cancellation(const std::shared_ptr<GoalHandle> & goal_handle,  // 统一检查并处理当前运动的取消终态
                             const std::shared_ptr<Robmove::Result> & result)  // 共享结果对象由规划、执行和取消路径统一填充
    {  // 开始当前回调或条件分支的作用域
        if (!cancel_requested_.load() && !goal_handle->is_canceling()) {  // 取消锁存和 ROS 取消状态均未触发时，继续正常流程
            return false;  // 当前没有取消请求，允许继续处理正常规划或执行
        }  // 结束当前条件分支或函数作用域
        move_group_interface_ROB.stop();  // 向 MoveIt 请求停止当前运动，实际停止仍由执行反馈确认
        // handle_cancel sets the latch before ROS changes the goal state.
        while (rclcpp::ok() && !goal_handle->is_canceling()) {  // 等取消回调返回并完成 Action 状态转换，避免非法调用 canceled
            std::this_thread::sleep_for(std::chrono::milliseconds(5));  // 等待 ROS 将目标状态切换为 canceling 后再返回取消终态
        }  // 结束当前条件分支或函数作用域
        result->success = false;  // 取消或异常不能作为运动成功返回
        result->message = "RobMove: CANCELED";  // 提供明确的取消结果说明
        active_goal_.store(false);  // 本段操作已结束，释放 Robmove 服务端的目标占用
        if (goal_handle->is_canceling()) {  // 只有 ROS 确认处于取消中时才返回 canceled 终态
            goal_handle->canceled(result);  // 返回取消终态，让客户端确认该目标已结束
        }  // 结束当前条件分支或函数作用域
        return true;  // 当前目标已按取消流程处理，调用方不再继续执行
    }  // 结束当前条件分支或函数作用域

    void execute(const std::shared_ptr<GoalHandle> goal_handle)
    {

        // 0. INFORMATION -> Current Robot Pose:
        auto CP_INFO = move_group_interface_ROB.getCurrentPose();
        RCLCPP_INFO(get_logger(), "INFORMATION -> Current Robot Pose:");
        RCLCPP_INFO(get_logger(), "POSITION -> (x: %.3f, y: %.3f, z: %.3f)", CP_INFO.pose.position.x, CP_INFO.pose.position.y, CP_INFO.pose.position.z);
        RCLCPP_INFO(get_logger(), "ORIENTATION -> (qx: %.3f, qy: %.3f, qz: %.3f, qw: %.3f)", CP_INFO.pose.orientation.x, CP_INFO.pose.orientation.y, CP_INFO.pose.orientation.z, CP_INFO.pose.orientation.w);
        
        // 1. OBTAIN INPUT PARAMETERS:
        const auto GOAL = goal_handle->get_goal();

        // 2. DECLARE RESULT:
        auto RESULT = std::make_shared<Robmove::Result>();
        if (finish_cancellation(goal_handle, RESULT)) {  // 在规划或执行边界检查取消，已取消则不再执行后续旧目标
            return;  // 结束本目标的处理，防止取消后继续提交旧轨迹
        }

        // 3. Robot Movement -> EXECUTION:

        moveit::planning_interface::MoveGroupInterface::Plan MyPlan;
        
        geometry_msgs::msg::Pose TARGET_POSE;
        TARGET_POSE.position.x = GOAL->x;
        TARGET_POSE.position.y = GOAL->y;
        TARGET_POSE.position.z = GOAL->z;
        TARGET_POSE.orientation.x = GOAL->qx;
        TARGET_POSE.orientation.y = GOAL->qy;
        TARGET_POSE.orientation.z = GOAL->qz;
        TARGET_POSE.orientation.w = GOAL->qw;

        move_group_interface_ROB.setPoseTarget(TARGET_POSE);  // 写入本段末端位置和姿态目标

        move_group_interface_ROB.setPlannerId(GOAL->type);  // 按请求选择规划器，跟踪递送使用 LIN
        move_group_interface_ROB.setMaxVelocityScalingFactor(GOAL->speed);  // 按请求设置关节速度缩放比例，而非米每秒
        move_group_interface_ROB.setMaxAccelerationScalingFactor(GOAL->speed);  // 同时限制加速度缩放，避免低速跟踪却使用满加速度
        move_group_interface_ROB.setStartStateToCurrentState();  // 每段均从机械臂当前状态重新规划，避免延用旧起点

        const bool planned = (move_group_interface_ROB.plan(MyPlan) ==  // 将本次规划是否成功保存在局部变量，避免共享全局结果
            moveit::planning_interface::MoveItErrorCode::SUCCESS);  // 将 MoveIt 返回码与成功常量比较，区分规划或执行失败
        // In particular, do not execute a plan that finished after hand loss.
        if (finish_cancellation(goal_handle, RESULT)) {  // 在规划或执行边界检查取消，已取消则不再执行后续旧目标
            return;  // 结束本目标的处理，防止取消后继续提交旧轨迹
        }  // 结束当前条件分支或函数作用域

        if (planned){  // 只有本次局部规划结果成功才提交轨迹执行

            bool ExecSUCCESS = (move_group_interface_ROB.execute(MyPlan) == moveit::planning_interface::MoveItErrorCode::SUCCESS);  // 将 MoveIt 返回码与成功常量比较，区分规划或执行失败

            if (finish_cancellation(goal_handle, RESULT)) {  // 在规划或执行边界检查取消，已取消则不再执行后续旧目标
                return;  // 结束本目标的处理，防止取消后继续提交旧轨迹
            }  // 结束当前条件分支或函数作用域
            
            if (ExecSUCCESS){  // 根据 MoveIt 实际执行返回值区分成功和失败
                RCLCPP_INFO(this->get_logger(), "ROBOT MOVEMENT (%s) successfully executed.", GOAL->type.c_str());  // 输出目标接受、取消或执行结果，便于定位当前流程阶段
                RESULT->success = true;  // 标记当前轨迹已成功执行
                RESULT->message = "RobMove: SUCCESS";  // 提供轨迹正常执行完成的信息
                active_goal_.store(false);  // 本段操作已结束，释放 Robmove 服务端的目标占用
                goal_handle->succeed(RESULT);  // 只在轨迹执行成功时返回 Action 成功终态
            } else {  // 前面阶段未成功，转入失败结果处理
                RCLCPP_INFO(this->get_logger(), "ROBOT MOVEMENT (%s) failed. Reason -> EXECUTION failure.", GOAL->type.c_str());  // 输出目标接受、取消或执行结果，便于定位当前流程阶段
                RESULT->success = false;  // 标记当前规划或执行未成功
                RESULT->message = "RobMove: EXECUTION FAILED";  // 区分执行失败与规划失败
                active_goal_.store(false);  // 本段操作已结束，释放 Robmove 服务端的目标占用
                goal_handle->abort(RESULT);  // 以规划或执行失败终态返回当前目标
            }  // 结束当前条件分支或函数作用域

        } else {  // 前面阶段未成功，转入失败结果处理
            RCLCPP_INFO(this->get_logger(), "ROBOT MOVEMENT (%s) failed. Reason -> PLANNING failure.", GOAL->type.c_str());  // 输出目标接受、取消或执行结果，便于定位当前流程阶段
            RESULT->success = false;  // 标记当前规划或执行未成功
            RESULT->message = "RobMove: PLANNING FAILED";  // 说明本次目标无法成功规划轨迹
            active_goal_.store(false);  // 本段操作已结束，释放 Robmove 服务端的目标占用
            goal_handle->abort(RESULT);  // 以规划或执行失败终态返回当前目标
        }  // 结束当前条件分支或函数作用域

    }

};

// ===================================================================================== //
// ======================================= MAIN ======================================== //
// ===================================================================================== //

int main(int argc, char **argv)
{

    // Initialise MAIN NODE:
    rclcpp::init(argc, argv);
    
    auto node_LOGGER = std::make_shared<rclcpp::Node>("MOVE_INTERFACE_log");

    // Obtain ROBOT parameter:
    auto node_PARAM_ROB = std::make_shared<ros2_RobotParam>();
    rclcpp::spin_some(node_PARAM_ROB);

    // Launch and spin (EXECUTOR) MoveIt!2 Interface node:
    auto name = "sn_RobMove";
    auto const MoveIt2_NODE = std::make_shared<rclcpp::Node>(name, rclcpp::NodeOptions().automatically_declare_parameters_from_overrides(true));
    rclcpp::executors::SingleThreadedExecutor executor; 
    executor.add_node(MoveIt2_NODE);
    std::thread([&executor]() { executor.spin(); }).detach();

    // MoveGroupInterface_ROB:
    using moveit::planning_interface::MoveGroupInterface;
    auto ROBname = param_ROB + "_arm";
    move_group_interface_ROB = MoveGroupInterface(MoveIt2_NODE, ROBname);
    move_group_interface_ROB.setPlanningPipelineId("move_group");

    move_group_interface_ROB.setMaxVelocityScalingFactor(1.0);
    move_group_interface_ROB.setMaxAccelerationScalingFactor(1.0);
    
    RCLCPP_INFO(node_LOGGER->get_logger(), "MoveGroupInterface object created for ROBOT: %s", param_ROB.c_str());

    // CREATE -> PlanningSceneInterface:
    using moveit::planning_interface::PlanningSceneInterface;
    auto planning_scene_interface = PlanningSceneInterface();

    // Declare and spin ACTION SERVER:
    auto action_server = std::make_shared<ActionServer>();
    rclcpp::spin(action_server);

    rclcpp::shutdown();
    return 0;

}
