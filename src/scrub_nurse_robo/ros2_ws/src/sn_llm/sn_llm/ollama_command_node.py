import threading
import time
from concurrent.futures import ThreadPoolExecutor

import rclpy
from rclpy.node import Node

from wheeltec_mic_msg.msg import VoiceOriginWords

from .command_filter import is_stop_command
from .command_schema import RobotAction
from .ollama_client import OllamaCommandClient
from .tool_catalog import SUPPORTED_TARGETS


class OllamaCommandNode(Node):
    def __init__(self):
        super().__init__(
            "ollama_command_node"
        )

        self.declare_parameter(
            "model",
            "deepseek-r1:7b",
        )
        self.declare_parameter(
            "ollama_host",
            "http://127.0.0.1:11434",
        )
        self.declare_parameter(
            "request_timeout",
            10.0,
        )
        model = self.get_parameter(
            "model"
        ).value
        host = self.get_parameter(
            "ollama_host"
        ).value
        timeout = float(
            self.get_parameter(
                "request_timeout"
            ).value
        )

        self.llm = OllamaCommandClient(
            model=model,
            host=host,
            timeout=timeout,
        )

        self.voice_subscriber = (
            self.create_subscription(
                VoiceOriginWords,
                "voice_origin_words",
                self.voice_callback,
                10,
            )
        )

        self.command_publisher = (
            self.create_publisher(
                VoiceOriginWords,
                "arm_command",
                10,
            )
        )

        self.worker = ThreadPoolExecutor(
            max_workers=1
        )

        self.state_lock = threading.Lock()
        self.processing = False

        self.last_text = ""
        self.last_text_time = 0.0

        self.supported_targets = SUPPORTED_TARGETS

    def voice_callback(self, msg):
        text = msg.voice_words.strip()

        if not text:
            return

        if is_stop_command(text):
            self.handle_local_stop()
            return

        now = time.monotonic()

        if (
            text == self.last_text
            and now - self.last_text_time < 2.0
        ):
            return

        self.last_text = text
        self.last_text_time = now

        with self.state_lock:
            if self.processing:
                self.get_logger().warning(
                    "正在处理上一条指令"
                )
                return

            self.processing = True

        self.worker.submit(
            self.process_text,
            text,
            msg.voice_origin_angle,
        )

    def process_text(
        self,
        text,
        voice_angle,
    ):
        try:
            command = self.llm.classify(text)

            if command.action == RobotAction.NONE:
                self.get_logger().warning(
                    "未识别出可执行命令"
                )
                return

            target_actions = {
                RobotAction.GRASP,
                RobotAction.GRASP_AND_DELIVER,
                }

            if (
                command.action in target_actions
                and command.target not in self.supported_targets
            ):
                self.get_logger().warning(
                    f"不支持目标：{command.target}"
                )
                return

            self.publish_command(
                command,
                voice_angle,
            )

        except Exception as error:
            self.get_logger().error(
                f"Ollama解析失败：{error}"
            )

        finally:
            with self.state_lock:
                self.processing = False

    def publish_command(
        self,
        command,
        voice_angle,
    ):
        output = VoiceOriginWords()
        output.stamp = (
            self.get_clock().now().to_msg()
        )
        output.voice_origin_angle = int(
            voice_angle
        )
        output.voice_words = (
            command.model_dump_json()
        )

        self.command_publisher.publish(output)

        self.get_logger().info(
            f"已发布JSON命令："
            f"{output.voice_words}"
        )

    def handle_local_stop(self):
        self.get_logger().error(
            "收到停止命令。"
            "仍需连接实际机器人停止接口。"
        )

    def destroy_node(self):
        self.worker.shutdown(
            wait=False,
            cancel_futures=True,
        )
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = OllamaCommandNode()

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()
