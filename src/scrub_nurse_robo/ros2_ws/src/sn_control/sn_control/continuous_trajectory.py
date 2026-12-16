"""连续位置执行的五次轨迹：继承起始速度/加速度，末端停稳并解析检查限幅。"""

import math  # 同步时间与采样点数量

import numpy as np  # 六轴多项式及其解析极值


def _vector(value, name):
    result = np.asarray(value, dtype=float)  # 保持当前 ROS 六轴关节顺序
    if result.shape != (6,) or not np.isfinite(result).all():
        raise ValueError(name + ' must contain six finite values')
    return result.copy()


def _limits(value, name):
    result = np.asarray(value, dtype=float)  # 标量限值同时用于六轴，也支持逐轴限值
    if result.shape == ():
        result = np.full(6, float(result))
    if result.shape != (6,) or not np.isfinite(result).all() or np.any(result <= 0):
        raise ValueError(name + ' must be positive and finite')
    return result


def _critical_points(polynomial):
    roots = np.polynomial.polynomial.polyroots(polynomial)  # 使用归一化时间，避免长轨迹求根病态
    return [0., 1.] + [float(root.real) for root in roots
                      if abs(root.imag) < 1e-8 and 0. < root.real < 1.]


class QuinticTrajectory:
    """六轴五次多项式，系数采用 u=t/duration，位置单位弧度。"""

    def __init__(self, q0, v0, a0, q_goal, duration):
        self.q0, self.v0, self.a0 = (_vector(value, name) for value, name in
                                   ((q0, 'q0'), (v0, 'v0'), (a0, 'a0')))
        self.q_goal = _vector(q_goal, 'q_goal')
        self.duration = float(duration)
        if not math.isfinite(self.duration) or self.duration <= 0:
            raise ValueError('duration must be positive and finite')
        with np.errstate(over='raise', invalid='raise'):
            try:
                delta = self.q_goal - self.q0
                vt, at2 = self.v0*self.duration, self.a0*self.duration**2
                self.coefficients = np.column_stack((
                    self.q0, vt, .5*at2,
                    10*delta - 6*vt - 1.5*at2,
                    -15*delta + 8*vt + 1.5*at2,
                    6*delta - 3*vt - .5*at2,
                ))  # 解六个端点条件：起始 q/v/a，终点 q_goal/0/0
            except (FloatingPointError, OverflowError) as error:
                raise ValueError('Quintic coefficients overflow') from error
        self.coefficients.setflags(write=False)
        self.velocity_coefficients = np.polynomial.polynomial.polyder(self.coefficients, axis=1)/self.duration
        self.acceleration_coefficients = np.polynomial.polynomial.polyder(self.velocity_coefficients, axis=1)/self.duration

    def sample(self, times):
        """标量输入返回三个六维向量；一维时间数组返回三个 N×6 数组。"""
        times = np.asarray(times, dtype=float)
        if times.ndim > 1 or not np.isfinite(times).all():
            raise ValueError('sample times must be a finite scalar or one-dimensional array')
        u = np.clip(times/self.duration, 0., 1.)  # 轨迹前保持起点，结束后保持最终静止目标
        q = np.polynomial.polynomial.polyval(u, self.coefficients.T).T
        v = np.polynomial.polynomial.polyval(u, self.velocity_coefficients.T).T
        a = np.polynomial.polynomial.polyval(u, self.acceleration_coefficients.T).T
        if times.ndim == 0:
            if times <= 0:
                return self.q0.copy(), self.v0.copy(), self.a0.copy()
            if times >= self.duration:
                return self.q_goal.copy(), np.zeros(6), np.zeros(6)
        else:
            q[times <= 0], v[times <= 0], a[times <= 0] = self.q0, self.v0, self.a0
            q[times >= self.duration], v[times >= self.duration], a[times >= self.duration] = self.q_goal, 0., 0.
        return q, v, a

    def peak_derivatives(self):
        """解析求整段最大绝对速度、加速度，不依赖轨迹采样点是否碰巧命中极值。"""
        velocity, acceleration = np.zeros(6), np.zeros(6)
        for axis in range(6):
            v_coeff = self.velocity_coefficients[axis]
            a_coeff = self.acceleration_coefficients[axis]
            jerk = np.polynomial.polynomial.polyder(a_coeff)
            velocity[axis] = np.max(np.abs(np.polynomial.polynomial.polyval(_critical_points(a_coeff), v_coeff)))
            acceleration[axis] = np.max(np.abs(np.polynomial.polynomial.polyval(_critical_points(jerk), a_coeff)))
        return velocity, acceleration

    def arrays(self, sample_rate):
        """包含真实起止端点的采样，任意相邻点时间间隔不超过 1/sample_rate。"""
        rate = float(sample_rate)
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError('sample_rate must be positive and finite')
        count = math.ceil(self.duration*rate) + 1
        if count > 1_000_000:
            raise ValueError('Trajectory sampling would exceed one million points')
        times = np.linspace(0., self.duration, max(2, count))
        q, v, a = self.sample(times)
        return times, q, v, a


def plan_quintic(q0, v0, a0, q_goal, velocity_limit, acceleration_limit, min_duration):
    """增长同步时长直至全程满足 v/a 限值；不可行时明确拒绝，不裁剪起始状态。"""
    q0, v0, a0, goal = (_vector(value, name) for value, name in
                        ((q0, 'q0'), (v0, 'v0'), (a0, 'a0'), (q_goal, 'q_goal')))
    v_limit, a_limit = _limits(velocity_limit, 'velocity_limit'), _limits(acceleration_limit, 'acceleration_limit')
    duration = float(min_duration)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('min_duration must be positive and finite')
    if np.any(np.abs(v0) > v_limit) or np.any(np.abs(a0) > a_limit):
        raise ValueError('Starting velocity or acceleration exceeds its limit')
    with np.errstate(over='raise', invalid='raise', divide='raise'):
        try:
            distance = np.abs(goal-q0)
            scale = max(duration, float(np.max(distance/v_limit)),
                        float(np.max(np.sqrt(distance/a_limit))), float(np.max(np.abs(v0)/a_limit)))
        except FloatingPointError as error:
            raise ValueError('Quintic time scale is not finite') from error
    maximum_duration = 64*scale  # 有限的数值搜索范围，避免不可行边界条件导致无限迭代
    for _ in range(128):
        curve = QuinticTrajectory(q0, v0, a0, goal, duration)
        peak_v, peak_a = curve.peak_derivatives()
        if np.all(peak_v <= v_limit*(1.+1e-10)) and np.all(peak_a <= a_limit*(1.+1e-10)):
            return curve
        duration *= 1.15  # 起始导数固定时峰值并非简单按时间比例缩放，逐步检查实际解析极值
        if duration > maximum_duration or not math.isfinite(duration):
            break
    raise ValueError('No bounded quintic trajectory satisfies the requested endpoint derivatives and limits')


def plan_braking(q0, v0, a0, goal, remaining, velocity_limit, acceleration_limit, min_duration):
    """Shorten a running segment without reversing a joint or exceeding its remaining travel.

    Integrate the cubic Hermite velocity from (v0, a0) to (0, 0). Its
    displacement fixes the endpoint of the controller's quintic. If the
    current finite segment is already the better stop, keep it unchanged.
    """
    q0, v0, a0, goal = (_vector(x, name) for name, x in
                        (('q0', q0), ('v0', v0), ('a0', a0), ('goal', goal)))
    v_max = _limits(velocity_limit, 'velocity_limit')
    a_max = _limits(acceleration_limit, 'acceleration_limit')
    if not math.isfinite(remaining) or not math.isfinite(min_duration) or min_duration <= 0:
        raise ValueError('Invalid braking duration')
    duration = float(min_duration)
    for _ in range(24):
        if duration >= remaining:
            break
        # v(u) = (1-u)^2 [v0 + (2*v0 + a0*T)*u]. Check both ends
        # of the linear factor, so the velocity cannot change sign.
        displacement = .5*v0*duration + a0*duration**2/12.
        if (np.any(v0*(3*v0 + a0*duration) < -1e-12)
                or np.any(displacement*(goal-q0) < -1e-12)
                or np.any(np.abs(displacement) > np.abs(goal-q0) + 1e-9)):
            break
        curve = QuinticTrajectory(q0, v0, a0, q0+displacement, duration)
        peak_v, peak_a = curve.peak_derivatives()
        if np.all(peak_v <= v_max*(1+1e-10)) and np.all(peak_a <= a_max*(1+1e-10)):
            return curve
        duration *= 1.15
    return None


def quintic_trajectory(q0, v0, a0, q_goal, velocity_limit, acceleration_limit,
                       min_duration, sample_rate):
    """兼容普通数组调用：返回 times、positions、velocities、accelerations。"""
    return plan_quintic(q0, v0, a0, q_goal, velocity_limit, acceleration_limit, min_duration).arrays(sample_rate)
