"""Local simulator. No broker, ROS, command interface, camera or robot."""
import argparse
import math
import threading
import time

from .publisher import Publisher
from .wire import JOINTS


def simulate(pub):
    import cv2
    import numpy as np
    y, x = np.indices((360, 640))
    start = time.monotonic()
    tick = 0
    while not pub.done.is_set():
        t = tick / 50
        ns = time.time_ns()
        stamp = dict(sec=ns // 10**9, nanosec=ns % 10**9)
        pose = dict(positionM=[.3 + .04 * math.sin(t), .12, .45], orientationXyzw=[0, 0, 0, 1])
        pub.sample('robot.state', dict(status='OK', jointNames=JOINTS,
            positionRad=[.3 * math.sin(t+i) for i in range(6)],
            velocityRadS=[.3 * math.cos(t+i) for i in range(6)], effortNm=[None]*6,
            tcp=dict(pose, frameId='world', stamp=stamp)), ns, '/joint_states', 'base_link')
        if tick % 5 == 0:
            pub.sample('perception.hand', dict(side='right', visible=True, phase='TRACKING', pose=pose),
                       ns, '/delivery/hand_pose', 'world')
            pub.sample('perception.handoff', dict(inRegion=math.sin(t)>0, tracking=True), ns, '/handoff')
        if tick % 25 == 0:
            pub.sample('robot.gripper', dict(command='RESET', state='UNKNOWN'), ns, '/gripper/state')
            pub.sample('robot.status', dict(motion='SIMULATED', ready=None, speedScaling=.8), ns, '/status')
            pub.sample('perception.grasp', dict(target='forceps', pose=pose, depthM=.45), ns, '/target_grasp_pose', 'camera1')
            pub.sample('camera.calibration', dict(intrinsics=[500,0,320,0,500,180,0,0,1], depthScaleM=.001),
                       ns, '/camera/info')
            pub.sample('camera.status', dict(fps=25, syncMs=0, dropped=0), ns, '/camera')
            pub.sample('system.performance', dict(inferenceMs=12), ns, '/diagnostics')
        if tick % 2 == 0:
            rgb = np.full((360,640,3), (42,33,22), np.uint8)
            depth = (400 + x + y).astype(np.uint16)
            center = (320 + int(180*math.sin(t)), 180)
            cv2.circle(rgb, center, 55, (170,220,40), -1)
            cv2.circle(depth, center, 55, 320, -1)
            cv2.rectangle(rgb, (80,90), (160,120), (230,180,40), -1)
            cv2.putText(rgb, 'SIMULATION  %05d' % tick, (25,320), 0, .8, (255,255,255), 2)
            pub.images(rgb, depth, ns, ns)
            pub.sample('perception.instrument', dict(status='OK', counts={'forceps': 1}, objects=[
                dict(target='forceps', confidence=.94, obbPx=[[80,90],[160,90],[160,120],[80,120]],
                     keypoints=None)]), ns, '/instrument/detections', 'camera1', str(ns))
        tick += 1
        pub.done.wait(max(0, start + tick/50 - time.monotonic()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    pub = Publisher(simulated=True)
    with pub.serve('127.0.0.1', args.port) as server:
        threading.Thread(target=simulate, args=(pub,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pub.done.set()


if __name__ == '__main__':
    main()
