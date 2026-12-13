"""固定相机、末端固定标定板的手动采集入口。"""
from sn_calibration.capture_node import main as capture_main


def main(args=None):
    return capture_main(
        args=args,
        default_calibration_mode='eye_to_hand',
        default_service_namespace='/sn_calibration_eye_to_hand',
    )
