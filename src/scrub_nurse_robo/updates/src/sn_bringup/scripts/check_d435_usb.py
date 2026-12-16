#!/usr/bin/env python3
"""Sample the two camera1 streams directly, without ROS, reset or image storage."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import time


def summarize(samples, start, end):
    frames = [(t, n) for t, n in samples if start <= t <= end]
    times = [start, *(t for t, _ in frames), end]
    gap = max(t1 - t0 for t0, t1 in zip(times, times[1:]))
    skipped = sum(max(0, b - a - 1) for (_, a), (_, b) in zip(frames, frames[1:]))
    return len(frames) / (end - start), gap * 1000, skipped


def measure(serial, seconds):
    import pyrealsense2 as rs

    devices = [p for p in Path('/sys/bus/usb/devices').glob('*')
               if (p / 'idVendor').exists() and (p / 'idVendor').read_text().strip() == '8086'
               and (p / 'idProduct').read_text().strip() == '0b07']
    if not devices:
        raise RuntimeError('Linux 未枚举到 D435 (8086:0b07)，请检查线材和 USB 接口')
    for port in devices:
        print(f"USB {port.name}  {(port / 'speed').read_text().strip()} Mbps")
    nodes = [str(Path('/dev') / v.name) for p in devices for v in p.glob('*/video4linux/video*')]
    if not nodes:
        raise RuntimeError('UVC 视频设备还未就绪')
    users = subprocess.run(['fuser', *nodes], capture_output=True, text=True)
    if users.returncode != 1 or users.stderr:
        raise RuntimeError('D435 已被占用或无法确认空闲，请先退出相机节点')
    ctx = rs.context()
    device = next((d for d in ctx.query_devices()
                   if d.get_info(rs.camera_info.serial_number) == serial), None)
    if device is None:
        raise RuntimeError(f'找不到指定的 camera1 序列号 {serial}')
    version = device.get_info(rs.camera_info.usb_type_descriptor)
    print(f'camera1 {serial}  USB {version}')
    if not version.startswith('3'):
        raise RuntimeError('当前连接未协商到 USB 3，无法使用工程的 720p 30 FPS 配置')
    streams = [(rs.stream.depth, rs.format.z16, 640, 480),
               (rs.stream.color, rs.format.rgb8, 1280, 720)]
    samples = {}
    with ExitStack() as stack:
        for stream, fmt, width, height in streams:
            pair = next(((s, p) for s in device.query_sensors() for p in s.get_stream_profiles()
                         if p.stream_type() == stream and p.format() == fmt and p.fps() == 30
                         and p.as_video_stream_profile().width() == width
                         and p.as_video_stream_profile().height() == height), None)
            if not pair:
                raise RuntimeError(f'无法提供 {stream} {width}x{height} 30 FPS')
            sensor, profile = pair
            samples[stream] = rows = []
            sensor.open(profile)
            stack.callback(sensor.close)
            sensor.start(lambda frame, data=rows: data.append((time.monotonic(), frame.get_frame_number())))
            stack.callback(sensor.stop)
        start = time.monotonic() + 1
        time.sleep(seconds + 1)
    ok = True
    for stream, rows in samples.items():
        rate, gap, skipped = summarize(rows, start, start + seconds)
        print(f'{stream}  {rate:.2f} FPS  最长间隔 {gap:.1f} ms  帧号跳过 {skipped}')
        ok &= rate >= 29 and gap < 200
    return 0 if ok else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', default='254622071983')
    parser.add_argument('--seconds', default=30, type=int)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300:
        parser.error('--seconds must be in 1..300')
    try:
        sys.exit(measure(args.serial, args.seconds))
    except (OSError, RuntimeError, ImportError) as error:
        sys.exit(f'D435 检查失败  {error}')
