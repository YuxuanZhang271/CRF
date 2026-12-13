"""复用 image_capture 的关节视点格式，不自动猜测新的实机姿态。"""
from pathlib import Path

import numpy as np
import yaml

from .dataset import GROUPS
from .geometry import JOINTS


def load_viewpoints(path, prefix='', default_group='handeye'):
    if default_group not in GROUPS:
        raise ValueError('capture_group must be one of ' + ', '.join(GROUPS))
    text = Path(path).expanduser().read_text(encoding='utf-8')
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError('Invalid viewpoint YAML: ' + str(error)) from error
    expected = [prefix + name for name in JOINTS]
    names = data.get('joint_names', []) if isinstance(data, dict) else []
    if len(names) != 6 or set(names) != set(expected):
        raise ValueError('viewpoints joint_names must contain the six UR joints exactly once')
    indices = [names.index(name) for name in expected]
    views, used = [], set()
    for raw in data.get('viewpoints', []):
        if not isinstance(raw, dict):
            raise ValueError('Each viewpoint must be a mapping')
        name = raw.get('name', '')
        if not isinstance(name, str) or not name or name in used:
            raise ValueError('Each viewpoint needs a unique nonempty name')
        q = np.asarray(raw.get('joints'), dtype=float)
        move, dwell = float(raw.get('move_seconds', 5.)), float(raw.get('dwell_seconds', 1.))
        group = raw.get('group', default_group)
        if (q.shape != (6,) or not np.isfinite(q).all() or not np.isfinite([move, dwell]).all()
                or move <= 0 or dwell < 0 or group not in GROUPS):
            raise ValueError('Invalid joints/timing/group for ' + name)
        views.append(dict(name=name, joints=q[indices].tolist(), move_seconds=move,
                          dwell_seconds=dwell, group=group))
        used.add(name)
    if not views:
        raise ValueError('No viewpoints in ' + str(path))
    return expected, views


def motion_duration(q0, goal, minimum, velocity, acceleration):
    """静止到静止五次插值的解析峰值：v=1.875*d/T，a=(10/sqrt(3))*d/T²。"""
    q0, goal = np.asarray(q0, dtype=float), np.asarray(goal, dtype=float)
    if q0.shape != (6,) or goal.shape != (6,) or not np.isfinite([q0, goal]).all():
        raise ValueError('Need six finite joint angles')
    if not np.isfinite([minimum, velocity, acceleration]).all() or min(minimum, velocity, acceleration) <= 0:
        raise ValueError('Motion timing and limits must be positive and finite')
    distance = float(np.max(np.abs(goal-q0)))
    # 保留 20% 预算；控制器实际还会应用 UR 速度缩放。
    return max(float(minimum), 1.875*distance/(.8*velocity),
               np.sqrt((10./np.sqrt(3.))*distance/(.8*acceleration)))
