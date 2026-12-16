#!/usr/bin/env python3

import time
import json
from rclpy.qos import DurabilityPolicy, QoSProfile
from threading import Lock

import serial

import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import Trigger


class ArduinoCommand(Node):
    COMMANDS = {
        "RESET": (b"0", "RESET_STARTED", "RESET_DONE", 4.0),
        "GRASP": (b"1", "GRASP_STARTED", "GRASP_DONE", 8.0),
        "RELEASE": (b"2", "RELEASE_STARTED", "RELEASE_DONE", 4.0),
        "MAGNET": (b"3", "MAG_STARTED", "MAG_DONE", 8.0),
        "GRIPPER_SERVO": (
            b"4",
            "GRIPPER_SERVO_STARTED",
            "GRIPPER_SERVO_DONE",
            8.0,
        ),
    }
    COMMAND_ALIASES = {
        "0": "RESET",
        "1": "GRASP",
        "2": "RELEASE",
        "3": "MAGNET",
        "4": "GRIPPER_SERVO",
    }

    def __init__(self):
        super().__init__("arduino_command")

        self.declare_parameter("serial_port", "/dev/ttyUSB0")
        self.declare_parameter("baud_rate", 115200)
        self.declare_parameter("startup_delay", 2.0)
        self.declare_parameter("serial_poll_interval", 0.1)

        serial_port = self.get_parameter("serial_port").value
        baud_rate = self.get_parameter("baud_rate").value
        startup_delay = self.get_parameter("startup_delay").value
        poll_interval = self.get_parameter("serial_poll_interval").value

        if startup_delay < 0:
            raise ValueError("startup_delay must be non-negative")
        if poll_interval <= 0:
            raise ValueError("serial_poll_interval must be positive")

        self.arduino_data = serial.Serial(
            port=serial_port,
            baudrate=baud_rate,
            timeout=poll_interval,
            write_timeout=1,
        )

        # 打开串口后 Arduino 通常会自动重启。
        time.sleep(startup_delay)

        self.arduino_data.reset_input_buffer()
        self.arduino_data.reset_output_buffer()

        # Callbacks may run concurrently, while the lock guarantees that only
        # one physical Arduino operation is active at a time.
        self.command_lock = Lock()
        self.callback_group = ReentrantCallbackGroup()

        self.subscription = self.create_subscription(
            String,
            "/arduino_command",
            self.arduino_command_callback,
            10,
            callback_group=self.callback_group,
        )
        self.state_pub = self.create_publisher(
            String, '/gripper/state', QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        # init the gripper to reset state

        success, message = self.execute_named_command("RESET")
        if not success:
            self.get_logger().warning(
                f"Initial gripper reset failed: {message}"
            )

        self.grasp_service = self.create_service(
            Trigger,
            "/gripper/grasp",
            self.grasp_callback,
            callback_group=self.callback_group,
        )

        self.release_service = self.create_service(
            Trigger,
            "/gripper/release",
            self.release_callback,
            callback_group=self.callback_group,
        )

        self.reset_service = self.create_service(
            Trigger,
            "/gripper/reset",
            self.reset_callback,
            callback_group=self.callback_group,
        )

        self.magnet_service = self.create_service(
            Trigger,
            "/gripper/magnet",
            self.magnet_callback,
            callback_group=self.callback_group,
        )

        self.gripper_servo_service = self.create_service(
            Trigger,
            "/gripper/gripper_servo",
            self.gripper_servo_callback,
            callback_group=self.callback_group,
        )

        self.get_logger().info(
            f"Arduino connected: {serial_port}, "
            f"baud rate: {baud_rate}"
        )

        self.get_logger().info(
            "Commands: RESET, GRASP, RELEASE, MAGNET, GRIPPER_SERVO"
        )

    def execute_named_command(self, command_name):
        command_byte, started_response, done_response, timeout_sec = (
            self.COMMANDS[command_name]
        )
        if not self.command_lock.acquire(blocking=False):
            return False, "Gripper is busy"
        try:
            self.report(command_name, "EXECUTING")
            ok, message = self.execute_gripper_command(
                command_byte, started_response, done_response, timeout_sec)
            self.report(command_name, "ACTUATOR_ACK" if ok else "FAILED", message if ok else None)
            return ok, message
        finally:
            self.command_lock.release()

    def report(self, command, state, ack=None):
        t = self.get_clock().now().to_msg()
        self.state_pub.publish(String(data=json.dumps(dict(
            command=command, state=state, ack=ack, stamp=dict(sec=t.sec, nanosec=t.nanosec)))))

    def execute_gripper_command(
        self,
        command_byte,
        started_response,
        expected_response,
        timeout_sec,
    ):
        try:
            if not self.arduino_data.is_open:
                return False, "Arduino serial port is closed"

            self.arduino_data.reset_input_buffer()
            bytes_written = self.arduino_data.write(command_byte)
            if bytes_written != len(command_byte):
                return False, "Incomplete serial command write"
            self.arduino_data.flush()

            self.get_logger().info(
                f"Sent command {command_byte.decode()} "
                f"to Arduino"
            )

            deadline = time.monotonic() + timeout_sec

            while time.monotonic() < deadline:
                try:
                    response = (
                        self.arduino_data.readline()
                        .decode("utf-8", errors="replace")
                        .strip()
                    )
                except serial.SerialException as error:
                    return False, f"Serial read failed: {error}"

                if not response:
                    continue

                self.get_logger().info(
                    f'Arduino response: "{response}"'
                )

                if response == started_response:
                    continue

                if response == expected_response:
                    return True, response

                if (
                    response.startswith("ERROR")
                    or response.startswith("UNKNOWN_COMMAND")
                ):
                    return False, response

                if response.endswith("_DONE"):
                    return False, (
                        f"Unexpected completion response: {response}; "
                        f"expected {expected_response}"
                    )

            return False, (
                f"Timeout waiting for {expected_response}"
            )

        except serial.SerialException as error:
            return False, (
                f"Serial communication failed: {error}"
            )

    def grasp_callback(self, request, response):
        success, message = self.execute_named_command("GRASP")

        response.success = success
        response.message = message
        return response

    def release_callback(self, request, response):
        success, message = self.execute_named_command("RELEASE")

        response.success = success
        response.message = message
        return response

    def reset_callback(self, request, response):
        success, message = self.execute_named_command("RESET")

        response.success = success
        response.message = message
        return response

    def magnet_callback(self, request, response):
        success, message = self.execute_named_command("MAGNET")

        response.success = success
        response.message = message
        return response

    def gripper_servo_callback(self, request, response):
        success, message = self.execute_named_command("GRIPPER_SERVO")

        response.success = success
        response.message = message
        return response

    def arduino_command_callback(self, msg):
        command = msg.data.strip().upper()
        command = self.COMMAND_ALIASES.get(command, command)

        if command not in self.COMMANDS:
            self.get_logger().warning(
                f'Unknown command: "{msg.data}". '
                "Use RESET, GRASP, RELEASE, MAGNET, GRIPPER_SERVO, "
                "or a number from 0 to 4."
            )
            return

        success, response = self.execute_named_command(command)
        if not success:
            self.get_logger().error(
                f'Command "{command}" failed: {response}'
            )

    def destroy_node(self):
        if (
            hasattr(self, "arduino_data")
            and self.arduino_data.is_open
        ):
            self.arduino_data.close()

        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = None
    executor = None

    try:
        node = ArduinoCommand()
        executor = MultiThreadedExecutor(num_threads=2)
        executor.add_node(node)
        executor.spin()
    except KeyboardInterrupt:
        pass
    except serial.SerialException as error:
        print(f"Arduino serial error: {error}")
    finally:
        if executor is not None:
            executor.shutdown()

        if node is not None:
            node.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
