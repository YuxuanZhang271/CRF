"""Plan and verify the approach and a vertical lift with simultaneous TCP recovery."""

from functools import partial
import math
from contextlib import nullcontext
import time

import numpy as np
from action_msgs.msg import GoalStatus
from geometry_msgs.msg import Pose
from control_msgs.action import FollowJointTrajectory
from moveit_msgs.srv import GetCartesianPath, GetStateValidity
from rclpy.clock import Clock, ClockType
from rclpy.parameter import parameter_value_to_python
from rclpy.time import Time
from rcl_interfaces.srv import GetParameters
from scipy.spatial.transform import Rotation
from std_srvs.srv import Trigger
from tf2_ros import TransformException
from trajectory_msgs.msg import JointTrajectoryPoint

from sn_control.course_hand_tracking import JOINTS
from sn_control.grasp_trajectory import plan_grasp_trajectory


HALF_TURN = Rotation.from_euler('z', math.pi)
WRIST_LIMIT = math.pi / 2


def nearest_grasp_rotation(current, target):
    """A parallel grasp has two equivalent directions about the local TCP Z axis."""
    reverse = target * HALF_TURN
    direct_angle = (current.inv() * target).magnitude()
    reverse_angle = (current.inv() * reverse).magnitude()
    return reverse if reverse_angle + 1e-9 < direct_angle else target


def blended_waypoints(current, target, clearance, blend):
    """Round the corner above the clearance plane, then descend vertically."""
    start = np.asarray(current, dtype=float).copy()
    target = np.asarray(target, dtype=float)
    corner = target + [0., 0., clearance + blend]
    above = target + [0., 0., clearance]
    points = []
    if start[2] < corner[2]:
        start[2] = corner[2]
        points.append(start.copy())
    delta = corner - start
    distance = np.linalg.norm(delta)
    if distance > 1e-6:
        entry = corner - min(blend / distance, .5) * delta
        points.append(entry)
        for u in (.25, .5, .75):
            points.append((1-u)**2*entry + 2*(1-u)*u*corner + u**2*above)
    points.extend((above, target.copy()))
    return points


class GraspMotion:
    """Own one goal from planning until its terminal result and standstill."""

    group = 'ur5e_arm'
    start_tolerance = .005
    reference_tolerance = .0001
    stop_timeout = 3.
    planning_timeout = 12.
    max_execution_time = 120.
    max_validity_samples = 1000
    # Leave headroom in the default ROS service history (depth 10).
    validation_window = 8

    def __init__(self, node, feedback, on_finished):
        self.node, self.feedback, self.on_finished = node, feedback, on_finished
        self.cfg = {}
        for name, default in [('joint_velocity_rad_s', .5), ('joint_acceleration_rad_s2', 1.),
                              ('cartesian_step_m', .005), ('blend_m', .01), ('lift_m', .065),
                              ('arrival_position_m', .005), ('arrival_rotation_rad', .05)]:
            node.declare_parameter('grasp_' + name, default)
            value = float(node.get_parameter('grasp_' + name).value)
            if not math.isfinite(value) or value <= 0.:
                raise ValueError('grasp_' + name + ' must be positive and finite')
            self.cfg[name] = value
        if self.cfg['lift_m'] <= self.cfg['arrival_position_m']:
            raise ValueError('grasp_lift_m must exceed the TCP position tolerance')
        self.restore_tolerance = min(self.cfg['arrival_rotation_rad'],
                                     feedback.cfg.get('rotation_tolerance_rad', math.radians(.5)))
        self.cartesian = node.create_client(GetCartesianPath, '/compute_cartesian_path')
        self.validity = node.create_client(GetStateValidity, '/check_state_validity')
        # Same controller and feedback as the delivery tracker. The RBT workflow
        # owns the controller exclusively across both operations.
        self.motion = feedback.motion
        self.controller_parameters = feedback.controller_parameters
        self.state = 'IDLE'
        self.pending = set()
        self.send_future = self.handle = self.result_future = None
        self.unknown_motion = False
        self.motion_sent = False
        self.timer = node.create_timer(.02, self.tick, clock=Clock(clock_type=ClockType.STEADY_TIME))
        self.stop_service = node.create_service(Trigger, '/grasp/stop', self.stop_callback)

    @property
    def active(self):
        return self.state != 'IDLE'

    def set_state(self, state):
        self.state = state
        self.node.get_logger().info('Grasp motion: ' + state)

    def start(self, pose, clearance, prepare):
        if self.active or self.feedback.active:
            return False
        p, q = pose.pose.position, pose.pose.orientation
        xyz = np.array([p.x, p.y, p.z])
        quaternion = np.array([q.x, q.y, q.z, q.w])
        if (pose.header.frame_id != 'world' or not np.isfinite(np.r_[xyz, quaternion]).all()
                or abs(np.linalg.norm(quaternion)-1.) > .01 or not math.isfinite(clearance) or clearance <= 0.):
            self.node.get_logger().error('Grasp requires a finite world pose with a unit quaternion and positive clearance')
            return False
        self.target = xyz
        self.target_rotation = Rotation.from_quat(quaternion)
        self.clearance = clearance
        self.prepare = prepare
        self.begin_phase('approach')
        return True

    def begin_phase(self, phase):
        self.phase = phase
        self.motion_sent = False
        self.phase_stamp = self.node.get_clock().now().nanoseconds
        self.deadline = time.monotonic() + self.planning_timeout
        self.node.get_logger().info('Grasp phase: ' + phase)
        self.set_state('WAITING_INPUTS')

    def start_lift(self):
        """Called only after the gripper has acknowledged the grasp."""
        if self.active or self.feedback.active or self.phase != 'approach':
            return False
        self.begin_phase('lift')
        return True

    def stop_callback(self, request, response):
        if self.active:
            self.stop('Stop requested')
        response.success = self.state != 'FAULT'
        response.message = 'Grasp motion state: ' + self.state
        return response

    def inputs_ready(self, now):
        fb = self.feedback
        return (fb.fresh_joints(now) and fb.fresh_reference(now) and fb.fresh_scaling(now)
                and fb.scaling > 0. and fb.actual_stopped(now)
                and np.max(np.abs(fb.reference[1])) <= .0001
                and np.max(np.abs(fb.reference[2])) <= .001
                and np.max(np.abs(fb.reference[0]-fb.joints)) <= self.start_tolerance)

    def current_pose(self, min_stamp=0):
        fb = self.feedback
        stamped = fb.tf_buffer.lookup_transform('world', fb.cfg['tcp_frame'], Time())
        stamp = fb.stamp_ns(stamped.header.stamp)
        if stamp < min_stamp or not fb.source_fresh(stamp, fb.cfg['feedback_timeout_sec']):
            raise TransformException('Grasp TCP transform is stale')
        p, q = stamped.transform.translation, stamped.transform.rotation
        xyz = np.array([p.x, p.y, p.z])
        if not np.isfinite(xyz).all():
            raise ValueError('Non-finite grasp TCP position')
        return xyz, Rotation.from_quat([q.x, q.y, q.z, q.w])

    def call(self, client, request, callback):
        future = client.call_async(request)
        self.pending.add(future)
        future.add_done_callback(partial(self.service_done, callback))

    def service_done(self, callback, future):
        if future not in self.pending:
            return
        self.pending.remove(future)
        try:
            callback(future.result())
        except Exception as error:
            self.stop(str(error))

    def request_configuration(self):
        request = GetParameters.Request()
        request.names = ['open_loop_control', 'interpolation_method',
                         'set_last_command_interface_value_as_state_on_activation']
        self.set_state('CHECKING_CONTROLLER')
        self.call(self.controller_parameters, request, self.configuration_done)

    def configuration_done(self, response):
        values = [parameter_value_to_python(value) for value in response.values]
        if len(values) != 3 or values[0] is not True or values[1] != 'splines' or values[2] is not False:
            raise ValueError('Grasp needs the same open-loop spline controller configuration as delivery')
        self.set_state('READY_TO_PLAN')

    def request_path(self, current):
        position, orientation = current
        self.start_joints = self.feedback.reference[0].copy()
        self.path_start = current
        if self.phase == 'approach':
            # Sample world -> tcp after startup, before changing any joint for this pick.
            self.startup_rotation = orientation
            self.target_rotation = nearest_grasp_rotation(orientation, self.target_rotation)
            self.alternate_rotation = self.target_rotation * HALF_TURN
        else:
            if (np.linalg.norm(position - self.target) > self.cfg['arrival_position_m']
                    or (orientation.inv() * self.target_rotation).magnitude() > self.cfg['arrival_rotation_rad']):
                raise ValueError('TCP moved between grasp phases')
            self.target = position.copy()
            self.target[2] += self.cfg['lift_m']
            self.target_rotation = self.startup_rotation
        self.plan_cartesian()

    def waypoints(self):
        position, orientation = self.path_start
        if self.phase == 'lift':
            # Share one path parameter for vertical travel and shortest-arc rotation.
            # The joint retimer eases both together at the ends of this single goal.
            vector = (orientation.inv() * self.target_rotation).as_rotvec()
            count = max(2, math.ceil(np.linalg.norm(vector) / .1))
            for step in range(1, count + 1):
                u = step / count
                yield position + u * (self.target - position), orientation * Rotation.from_rotvec(u * vector)
        else:
            blend = self.cfg['blend_m']
            raises = position[2] < self.target[2] + self.clearance + blend
            for i, xyz in enumerate(blended_waypoints(position, self.target, self.clearance, blend)):
                yield xyz, orientation if i == 0 and raises else self.target_rotation

    def plan_cartesian(self):
        request = GetCartesianPath.Request()
        request.header.frame_id = 'world'
        request.group_name = self.group
        request.link_name = self.feedback.cfg['tcp_frame']
        request.start_state.is_diff = True
        request.start_state.joint_state.name = list(JOINTS)
        request.start_state.joint_state.position = self.start_joints.tolist()
        request.max_step = self.cfg['cartesian_step_m']
        request.avoid_collisions = True
        request.revolute_jump_threshold = .25
        request.max_velocity_scaling_factor = .2
        request.max_acceleration_scaling_factor = .2
        for xyz, rotation in self.waypoints():
            pose = Pose()
            pose.position.x, pose.position.y, pose.position.z = map(float, xyz)
            pose.orientation.x, pose.orientation.y, pose.orientation.z, pose.orientation.w = map(float, rotation.as_quat())
            request.waypoints.append(pose)
        self.set_state('PLANNING')
        self.call(self.cartesian, request, self.path_done)

    def path_done(self, response):
        if response.error_code.val != 1 or not math.isclose(response.fraction, 1., abs_tol=1e-6):
            raise ValueError(f'Incomplete grasp Cartesian path ({response.fraction:.1%})')
        trajectory = response.solution.joint_trajectory
        indices = [trajectory.joint_names.index(name) for name in JOINTS]
        positions = np.array([[point.positions[i] for i in indices] for point in trajectory.points])
        if len(positions) < 2 or not np.allclose(positions[0], self.start_joints, atol=1e-5, rtol=0.):
            raise ValueError('Grasp path does not start at the checked controller reference')
        if np.max(np.abs(np.diff(positions, axis=0))) > .25:
            raise ValueError('Grasp path contains a joint branch jump')
        # Base/shoulder motion can make the nearest TCP orientation the longer wrist path.
        if self.phase == 'approach':
            wrist = positions[:, -1] - self.start_joints[-1]
            if np.max(np.abs(wrist)) > WRIST_LIMIT + 1e-6:
                if self.alternate_rotation is None:
                    raise ValueError('Neither grasp direction keeps wrist_3 within 90 deg of start')
                self.target_rotation, self.alternate_rotation = self.alternate_rotation, None
                self.node.get_logger().info('Grasp wrist travel exceeds 90 deg; checking opposite direction')
                self.plan_cartesian()
                return
            self.node.get_logger().info(f'Grasp wrist_3 change: {math.degrees(wrist[-1]):+.1f} deg')
        self.plan = plan_grasp_trajectory(
            positions, .8*self.cfg['joint_velocity_rad_s'], .8*self.cfg['joint_acceleration_rad_s2'],
            local_retiming=self.phase == 'approach')
        self.node.get_logger().info(
            f'Grasp {self.phase} plan: {len(self.plan.times)} points, {self.plan.duration:.2f} s')
        if self.plan.duration > self.max_execution_time - 3.:
            raise ValueError('Grasp trajectory exceeds execution budget')
        samples = self.plan.validation_positions(max_joint_step=.02)
        if len(samples) > self.max_validity_samples:
            raise ValueError('Grasp path exceeds collision sampling budget')
        self.check_positions = samples
        self.check_sent = self.check_passed = 0
        self.validation_started = time.monotonic()
        self.set_state('VALIDATING')
        self.fill_validation_window()

    def fill_validation_window(self):
        while self.check_sent < len(self.check_positions) and len(self.pending) < self.validation_window:
            if time.monotonic() > self.deadline or getattr(self.node, 'stopping', lambda: False)():
                return
            index = self.check_sent
            request = GetStateValidity.Request()
            request.group_name = self.group
            request.robot_state.is_diff = True
            request.robot_state.joint_state.name = list(JOINTS)
            request.robot_state.joint_state.position = self.check_positions[index].tolist()
            self.check_sent += 1
            self.call(self.validity, request, partial(self.validity_done, index))

    def validity_done(self, index, response):
        if not response.valid:
            raise ValueError(f'Grasp spline failed MoveIt state validity check '
                             f'at sample {index + 1}/{len(self.check_positions)}')
        self.check_passed += 1
        self.fill_validation_window()

    def check_start(self):
        # The first waypoint is at t=0, so an altered reference cannot be
        # interpolated into this already checked trajectory by the controller.
        if np.max(np.abs(self.feedback.reference[0]-self.start_joints)) > self.reference_tolerance:
            raise ValueError('Robot reference changed while planning the grasp')

    def prepare_gripper(self):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("Stop requested")
            return
        self.check_start()
        result = self.prepare()
        if not result['Success']:
            self.stop('Gripper preparation failed: ' + result['Message'])
            return
        # The device response can span multiple feedback periods.
        self.deadline = time.monotonic() + self.planning_timeout
        self.set_state('READY_TO_EXECUTE')

    def send_goal(self, now):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("Stop requested")
            return
        if not self.motion.server_is_ready():
            raise ValueError('Grasp trajectory action is unavailable')
        self.check_start()
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = list(JOINTS)
        for t, q, v, a in zip(self.plan.times, self.plan.positions, self.plan.velocities, self.plan.accelerations):
            point = JointTrajectoryPoint()
            point.positions, point.velocities, point.accelerations = q.tolist(), v.tolist(), a.tolist()
            point.time_from_start.sec, point.time_from_start.nanosec = divmod(round(t*1e9), 1_000_000_000)
            goal.trajectory.points.append(point)
        self.sent = self.last_tick = now
        self.progress = 0.
        self.motion_sent = True
        self.set_state('EXECUTING')
        try:
            ingress = getattr(self.node, 'ingress', None)
            with ingress.lock if ingress else nullcontext():
                if ingress and ingress.blocked.is_set():
                    self.motion_sent = False
                    self.stop('Stop requested')
                    return
                self.send_future = self.motion.send_goal_async(goal)
            self.send_future.add_done_callback(self.goal_response)
        except Exception:
            self.unknown_motion = True
            raise

    def goal_response(self, future):
        self.send_future = None
        try:
            handle = future.result()
            if not handle.accepted:
                self.stop('Grasp trajectory rejected')
                return
            self.handle = handle
            self.result_future = handle.get_result_async()
            self.result_future.add_done_callback(self.motion_result)
            if self.state in ('STOPPING', 'FAULT'):
                self.cancel_goal()
        except Exception as error:
            self.unknown_motion = True
            self.stop('Grasp trajectory acceptance was not confirmed: ' + str(error))

    def motion_result(self, future):
        self.result_future = self.handle = None
        try:
            outcome = future.result()
        except Exception as error:
            self.unknown_motion = True
            self.stop('Grasp trajectory terminal result unavailable: ' + str(error))
            return
        if self.state in ('STOPPING', 'FAULT'):
            return
        if outcome.status != GoalStatus.STATUS_SUCCEEDED or outcome.result.error_code != 0:
            self.stop('Grasp trajectory failed: ' + outcome.result.error_string)
            return
        self.done_stamp = self.node.get_clock().now().nanoseconds
        self.deadline = time.monotonic() + 3.
        self.set_state('CONFIRMING_ARRIVAL')

    def cancel_goal(self):
        if self.handle is not None:
            try:
                self.handle.cancel_goal_async()
            except Exception as error:
                self.node.get_logger().error('Grasp cancel request failed: ' + str(error))

    def stop(self, reason):
        if not self.active or self.state in ('STOPPING', 'FAULT'):
            return
        self.reason = reason
        pending, self.pending = self.pending, set()
        for future in pending:
            future.cancel()
        self.deadline = time.monotonic() + self.stop_timeout
        self.set_state('STOPPING')
        self.cancel_goal()

    def finish(self, success, reason):
        self.set_state('IDLE')
        self.on_finished(success, reason)

    def tick(self):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("Stop requested")
        if not self.active:
            return
        now, fb = time.monotonic(), self.feedback
        try:
            if self.state in ('STOPPING', 'FAULT'):
                if (not self.unknown_motion and self.send_future is None and self.handle is None
                        and self.result_future is None and (not self.motion_sent or fb.actual_stopped(now))):
                    self.finish(False, self.reason)
                elif now > self.deadline and self.state == 'STOPPING':
                    self.set_state('FAULT')
                    self.node.get_logger().error('Grasp stop unconfirmed: ' + self.reason)
                return
            if self.state == 'EXECUTING':
                if not (fb.fresh_joints(now) and fb.fresh_reference(now) and fb.fresh_scaling(now)):
                    self.stop('Grasp feedback expired')
                    return
                self.progress += (now-self.last_tick)*fb.scaling
                self.last_tick = now
                if self.send_future is not None and now-self.sent > fb.cfg['response_timeout_sec']:
                    self.stop('Grasp goal acceptance timeout')
                elif self.progress > self.plan.duration+3. or now-self.sent > self.max_execution_time:
                    self.stop('Grasp trajectory execution timeout')
                return
            if now > self.deadline:
                reason = 'Grasp timed out in ' + self.state
                if self.state == 'VALIDATING':
                    reason += (f' (passed={self.check_passed}/{len(self.check_positions)}, '
                               f'sent={self.check_sent}, pending={len(self.pending)}, '
                               f'elapsed={now - self.validation_started:.2f}s)')
                self.stop(reason)
                return
            if self.state == 'WAITING_INPUTS':
                if (self.inputs_ready(now) and self.motion.server_is_ready()
                        and all(client.service_is_ready() for client in
                                (self.cartesian, self.validity, self.controller_parameters))):
                    self.request_configuration()
            elif self.state == 'READY_TO_PLAN' and self.inputs_ready(now):
                self.request_path(self.current_pose(min_stamp=self.phase_stamp))
            elif self.state == 'VALIDATING':
                if self.check_passed == len(self.check_positions) and not self.pending:
                    self.set_state('READY_TO_PREPARE' if self.phase == 'approach' else 'READY_TO_EXECUTE')
            elif self.state == 'READY_TO_PREPARE' and self.inputs_ready(now):
                self.prepare_gripper()
            elif self.state == 'READY_TO_EXECUTE' and self.inputs_ready(now):
                self.send_goal(now)
            elif self.state == 'CONFIRMING_ARRIVAL' and fb.actual_stopped(now) and fb.joint_stamp >= self.done_stamp:
                xyz, rotation = self.current_pose(min_stamp=self.done_stamp)
                position_error = np.linalg.norm(xyz-self.target)
                rotation_error = (self.target_rotation * rotation.inv()).magnitude()
                angle_limit = self.restore_tolerance if self.phase == 'lift' else self.cfg['arrival_rotation_rad']
                if (position_error <= self.cfg['arrival_position_m']
                        and rotation_error <= angle_limit
                        and np.max(np.abs(fb.joints-self.plan.positions[-1])) <= .02):
                    if self.phase == 'lift':
                        self.finish(True, 'TCP lifted and restored to startup orientation')
                    else:
                        self.finish(True, 'TCP reached the grasp pose and stopped')
        except TransformException:
            # Wait for the next fresh TF, bounded by the current phase deadline.
            return
        except Exception as error:
            self.stop(str(error))
