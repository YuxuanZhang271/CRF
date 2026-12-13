"""眼在手外自动采集入口；只有显式 auto_start 才触发运动。"""
from sn_calibration.auto_capture_node import main as auto_capture_main


def main(args=None):
    return auto_capture_main(
        args=args,
        default_calibration_mode='eye_to_hand',
        default_service_namespace='/sn_calibration_eye_to_hand',
    )
