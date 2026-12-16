"""离线验证推理耗时与测量年龄统计，不连接相机、模型或 ROS。"""

import ast  # 从实际日志解析字段，不复制生产统计公式
from collections import Counter  # 模拟生产计数容器
from types import SimpleNamespace as NS  # 构造可控时钟与日志接口
import threading  # 使用生产代码相同的短临界区
from unittest.mock import patch  # 限定测试时钟替换作用域

import pytest

import test_hand_camera_resolution as resolution  # 复用只加载生产回调的离线依赖替身


@pytest.fixture
def stats_rig():  # 不初始化节点，直接执行生产统计方法
    module = resolution.load_detector()
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)
    node._condition, node._stats = threading.Condition(), Counter()
    node._last_right_stamp_ns = node._last_right_publish_monotonic = None
    clock, logs = NS(ros_ns=100_000_000_000, monotonic=10.), []
    node.get_clock = lambda: NS(now=lambda: NS(nanoseconds=clock.ros_ns))
    node.get_logger = lambda: NS(debug=logs.append)
    with patch.object(module, 'time', NS(monotonic=lambda: clock.monotonic)):
        yield NS(module=module, node=node, clock=clock, logs=logs)


def report(rig):  # 返回真实 report_stats 生成的字段，包含旧字段兼容检查
    rig.node.report_stats()
    text = rig.logs[-1].split('Hand RGB-D/2s: ', 1)[1]
    fields, process = text.rsplit(' process_ms=', 1)
    return ast.literal_eval(fields), process


def test_inference_average_counts_model_calls_instead_of_processed_images(stats_rig):
    rig = stats_rig
    rig.node.record_inference(40.)
    rig.node.record_inference(60.)
    rig.node._stats.update(processed=5, total_ms=150., max_ms=80.)  # 三帧在推理前拒绝，不能稀释模型均值
    values, process = report(rig)
    assert values['inferred'] == 2
    assert values['inference_ms'] == values['inference_total_ms'] == 100  # 原累计字段保留
    assert values['inference_avg_ms'] == 50.
    assert values['inference_max_ms'] == 60.
    assert process == '30.0/80.0'  # 处理耗时继续独立按全部处理图像计算
    assert not rig.node._stats  # 统计窗口正常清空


def test_measurement_ages_use_capture_time_and_gaps_survive_report_windows(stats_rig):
    rig = stats_rig
    rig.node.record_right_measurement(NS(nanoseconds=99_900_000_000))  # 发布时已采集一百毫秒
    rig.clock.ros_ns, rig.clock.monotonic = 100_500_000_000, 10.5
    rig.node.record_right_measurement(NS(nanoseconds=100_200_000_000))  # 下一测量采集年龄三百毫秒
    values, unused = report(rig)
    assert values['right_measurements'] == 2
    assert values['right_age_avg_ms'] == 200.
    assert values['right_age_max_ms'] == values['right_age_current_ms'] == 300.
    assert values['right_gap_max_ms'] == 500.
    assert values['right_gap_current_ms'] == 0.

    rig.clock.ros_ns, rig.clock.monotonic = 100_750_000_000, 10.75  # 没有新测量，旧数据年龄必须继续增长
    empty, unused = report(rig)
    assert empty['right_measurements'] == 0
    assert empty['right_age_current_ms'] == 550.
    assert empty['right_gap_current_ms'] == 250.
    rig.clock.ros_ns, rig.clock.monotonic = 101_000_000_000, 11.
    rig.node.record_right_measurement(NS(nanoseconds=100_900_000_000))
    resumed, unused = report(rig)
    assert resumed['right_gap_max_ms'] == 500.  # 两次报告不能切断跨窗口输出间隔
    assert resumed['right_age_current_ms'] == 100.


def test_empty_first_window_does_not_claim_a_fresh_measurement(stats_rig):
    values, process = report(stats_rig)
    assert values['processed'] == values['inferred'] == values['right_measurements'] == 0
    assert values['inference_avg_ms'] == values['inference_max_ms'] == 0
    assert values['right_age_current_ms'] is None
    assert values['right_gap_current_ms'] is None
    assert process == '0.0/0.0'


@pytest.mark.parametrize('inference_seconds', [.04, .6])
def test_production_color_callback_reports_inference_without_reviving_stale_result(inference_seconds):
    case = resolution.HandCameraResolutionTest()  # 复用已校准的合成 RGB-D 场景，不继承其测试用例
    case.setUp()
    case.node.camera_info_callback(case.info(1280, 720))
    case.prepare_images(1280, 720)
    start_ns = case.now.nanoseconds
    def infer(image, timestamp):
        case.now = resolution.FakeTime(start_ns + round(inference_seconds*1e9))  # 不实际等待，用可控采集年龄模拟慢推理
        return case.detection
    case.node.landmarker.detect_for_video = infer
    clock = iter((10., 10.+inference_seconds, 10.+inference_seconds))
    with patch.object(resolution.detector, 'time', NS(monotonic=lambda: next(clock))):
        case.node.color_callback(case.message())  # 执行真实图像检查、推理统计和时效拒绝
    values = case.node._stats
    assert values['inferred'] == 1
    assert values['inference_ms'] == round(inference_seconds*1000)
    assert values['inference_max_ms'] == pytest.approx(inference_seconds*1000)
    if inference_seconds > .5:
        assert values['inference_stale'] == 1
        assert values['right_measurements'] == 0
        assert case.poses == []  # 慢推理被丢弃，统计不能使过期结果重新发布
    else:
        assert values['right_measurements'] == 1
        assert values['right_age_ms'] == pytest.approx(inference_seconds*1000)
        assert case.poses[-1][-1].nanoseconds == start_ns  # 有效结果保留原采集时间
