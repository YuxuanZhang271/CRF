"""Receive commands independently of blocking MoveIt, detector and gripper calls."""

from collections import deque
from threading import Event, Lock, Thread
from time import monotonic

from action_msgs.msg import GoalStatus, GoalStatusArray
from action_msgs.srv import CancelGoal
from rclpy.executors import SingleThreadedExecutor, ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile
from sn_control_interfaces.msg import ArmCommand
from std_msgs.msg import String
from std_srvs.srv import Trigger


class StopWindow:
    """Require successive, fresh, post-cancellation measurements, not a timer alone."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.first = self.last = self.since = None
        self.peak = self.duration = 0.

    def sample(self, tracker, now):
        if not tracker.actual_stopped(now):
            self.reset()
            return False
        stamp = tracker.joint_stamp
        if (self.last is None or stamp < self.last or
                (stamp - self.last) / 1e9 > tracker.cfg['feedback_timeout_sec']):
            self.reset()
            self.first, self.since = stamp, now
        self.last = stamp
        self.peak = max(self.peak, max(abs(float(x)) for x in tracker.joint_velocities))
        self.duration = min((stamp - self.first) / 1e9, now - self.since)
        return self.duration >= tracker.cfg['stop_settle_sec']


class StopRelease:
    """Share one asynchronous release across overlapping STOP requests."""

    def __init__(self, request_id, existing=None):
        self.request_id = request_id
        self.future = existing
        self.started = None
        self.retry_at = 0.
        self.error = None
        self.stamp = None
        self.timed_out = False

    def poll(self, robot, now):
        tracker = robot.delivery_tracker
        if self.timed_out and self.future is not None and self.future.done():
            # A late service response can resolve an unknown result without
            # sending a second physical command.
            self.timed_out = False
            self.error = None
        if self.stamp is not None or self.error:
            return
        if self.started is None:
            self.started = now
        expired = now - self.started >= tracker.cfg['release_service_timeout_sec']
        try:
            if self.future is not None and self.future.done():
                response = self.future.result()
                if response.success and response.message == 'RELEASE_DONE':
                    robot.held_tool = None
                    robot.held_world_rotation = None
                    self.stamp = robot.get_clock().now().nanoseconds
                    return
                # The Arduino bridge rejects busy requests before writing to
                # the serial port. Never repeat a possibly executed command.
                if not response.success and response.message == 'Gripper is busy':
                    self.future = None
                    self.retry_at = now + .1
                else:
                    self.error = response.message or 'Missing RELEASE_DONE'
                    return
            if expired:
                self.timed_out = True
                self.error = 'Gripper release timed out'
            elif self.future is None and now >= self.retry_at and tracker.release_client.service_is_ready():
                self.future = tracker.release_client.call_async(Trigger.Request())
        except Exception as exc:
            self.error = f'Gripper release failed: {exc}'


class CommandIngress(Node):
    """Only the robot executor changes workflow state. This thread can always cancel."""

    def __init__(self, robot):
        super().__init__('sn_command_ingress', use_global_arguments=False)
        self.robot = robot
        self.blocked = Event()
        self.lock = Lock()
        self.commands = deque()
        self.pending = {}
        self.release = None
        self.window = StopWindow()
        self.terminal = deque(maxlen=256)
        self.active_goals = set()
        path = '/scaled_joint_trajectory_controller/follow_joint_trajectory/_action/'
        self.cancel = self.create_client(CancelGoal, path + 'cancel_goal')
        self.create_subscription(GoalStatusArray, path + 'status', self.goal_status,
                                 QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.halt = self.create_publisher(String, '/trajectory_execution_event', 10)
        self.guard = robot.create_guard_condition(self.dispatch)
        self.create_subscription(ArmCommand, 'arm_task/command', self.receive,
                                 QoSProfile(history=HistoryPolicy.KEEP_ALL))
        self.worker = SingleThreadedExecutor()
        self.worker.add_node(self)
        self.thread = Thread(target=self.run, daemon=True)

    def run(self):
        try:
            self.worker.spin()
        except ExternalShutdownException:
            pass

    def close(self):
        self.worker.shutdown()
        self.thread.join()
        self.destroy_node()

    def goal_status(self, msg):
        with self.lock:
            for status in msg.status_list:
                key = bytes(status.goal_info.goal_id.uuid)
                if status.status in (GoalStatus.STATUS_SUCCEEDED, GoalStatus.STATUS_CANCELED,
                                     GoalStatus.STATUS_ABORTED):
                    self.active_goals.discard(key)
                    if key not in self.terminal:
                        self.terminal.append(key)
                elif key not in self.terminal:
                    self.active_goals.add(key)

    def observe_motion(self):
        # A moving sample between two polling ticks breaks the settling interval.
        with self.lock:
            self.window.reset()

    def receive(self, request):
        if request.action != 'stop':
            with self.lock:
                self.commands.append((request, self.blocked.is_set()))
            self.guard.trigger()
            return
        with self.lock:
            self.blocked.set()
            self.commands = deque((item, True) for item, _ in self.commands)
            self.window.reset()
            self.halt.publish(String(data='stop'))
            try:
                future = self.cancel.call_async(CancelGoal.Request())
            except Exception as exc:
                self.get_logger().error(f'Trajectory cancellation unavailable: {exc}')
                future = None
            now = monotonic()
            if self.release is None or self.release.started is None or self.release.error:
                self.pending = {key: row for key, row in self.pending.items() if now-row[2] < 4.}
            self.pending[request.request_id] = (request, future, now)
            self.request_stamp = self.robot.get_clock().now().nanoseconds
            if self.release is None or self.release.error:
                if self.release and self.release.timed_out and self.release.future is not None:
                    self.release.future.cancel()
                self.release = StopRelease(request.request_id, self.robot.delivery_tracker.release_future)
        self.robot.publish_arm_task_event(request, 'RUNNING', 'OK', '正在取消运动并核对关节反馈')
        self.guard.trigger()

    def dispatch(self):
        if self.blocked.is_set():
            self.robot.interrupt_workflow()
        while True:
            with self.lock:
                if not self.commands:
                    return
                command, canceled = self.commands.popleft()
            if canceled or self.blocked.is_set():
                self.robot.publish_arm_task_event(command, 'CANCELED', 'STOP', '停止时丢弃待执行任务')
            else:
                self.robot.arm_task_callback(command)

    def poll(self):
        robot = self.robot
        if not self.blocked.is_set():
            return
        robot.interrupt_workflow()
        tracker = robot.delivery_tracker
        now = monotonic()
        with self.lock:
            ready = not (robot.grasp_motion.active or tracker.active or robot.EXECUTING
                         or robot.motion_uncertain or self.active_goals
                         or (tracker.joint_stamp or 0) <= self.request_stamp)
            canceled_ids = set()
            for _, future, _ in self.pending.values():
                if future is None or not future.done() or future.exception() is not None:
                    ready = False
                elif future.result().return_code != CancelGoal.Response.ERROR_NONE:
                    ready = False
                else:
                    canceled_ids.update(bytes(item.goal_id.uuid) for item in future.result().goals_canceling)
            if not ready or not canceled_ids.issubset(self.terminal):
                self.window.reset()
                return
            if not self.window.sample(tracker, now):
                return
            result = dict(stopped=True, motion_state='STOPPED', feedbackStampNs=tracker.joint_stamp,
                          maxVelocityRadS=self.window.peak, settledMs=round(1000*self.window.duration),
                          canceledRequestId=robot.interrupted_id,
                          canceledGoalIds=sorted(item.hex() for item in canceled_ids))
            release = self.release
            previous_error = release.error
            if release.started is None:
                for request, _, _ in self.pending.values():
                    robot.publish_arm_task_event(request, 'RUNNING', 'RELEASING', '已确认停稳，正在松开夹爪',
                                                 dict(result, gripperReleased=None))
            release.poll(robot, now)
            if release.error:
                if previous_error:
                    return
                for request, _, _ in self.pending.values():
                    robot.publish_arm_task_event(request, 'UNKNOWN', 'RELEASE_UNCONFIRMED',
                                                 '未确认松爪：' + release.error, dict(result, gripperReleased=None))
                return
            if release.stamp is None:
                return
            result.update(gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=release.stamp,
                          releaseRequestId=release.request_id)
            for request, _, _ in self.pending.values():
                robot.publish_arm_task_event(request, 'SUCCEEDED', 'OK', '已确认停稳并松开夹爪', result)
            self.pending.clear()
            self.release = None
            robot.interrupted_id = None
            self.blocked.clear()
