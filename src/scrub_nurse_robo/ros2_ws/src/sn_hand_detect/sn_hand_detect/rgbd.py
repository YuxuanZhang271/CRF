"""彩色关键点的深度采样：支持已对齐深度及带标定的原始深度。"""

import cv2  # 批量投影与畸变校正
import numpy as np  # 仅对关键点附近的候选像素计算三维坐标


def camera_model(info):  # 校验并保存 ROS CameraInfo 的针孔模型
    k = np.asarray(info.k, dtype=float).reshape(3, 3)  # 使用对应图像的原始内参
    d = np.asarray(info.d, dtype=float)  # OpenCV 支持 plumb_bob 和 rational_polynomial
    if (info.distortion_model not in ('', 'plumb_bob', 'rational_polynomial')
            or info.width <= 0 or info.height <= 0 or k[0, 0] <= 0 or k[1, 1] <= 0
            or not np.isfinite(k).all() or not np.isfinite(d).all()
            or len(d) not in (0, 4, 5, 8, 12, 14)):
        raise ValueError('Invalid or unsupported RGB-D calibration')  # 禁止把未知畸变静默当作零畸变
    return k, d  # 后续每帧复用标定参数


class DepthSampler:  # 一个采集图像对的不可变采样上下文，禁止混用新旧深度
    def __init__(self, depth, scale, color_info, depth_info=None, extrinsics=None):
        self.depth, self.scale = depth, scale  # 深度数组由本次图像对持有
        self.color_k, self.color_d = camera_model(color_info)  # 输出始终在彩色光学坐标系
        self.color_size = (color_info.width, color_info.height)  # 检查彩色关键点是否越界
        self.raw = depth_info is not None  # 无原始深度内参时使用已对齐分支
        expected = depth_info if self.raw else color_info  # 原始深度可与彩色图尺寸不同
        if depth.shape != (expected.height, expected.width) or not np.isfinite(scale) or scale <= 0:
            raise ValueError('Depth size does not match calibration')  # 分辨率切换时等待新标定
        if self.raw:
            self.depth_k, self.depth_d = camera_model(depth_info)  # 使用深度相机自身内参
            self.reprojection_scale = np.maximum([color_info.width / 1280., color_info.height / 720.], 1.)  # 以原一千二百八十乘七百二十分辨率为误差尺度；低分辨率不收紧原有容差
            if extrinsics is None:
                raise ValueError('Missing depth-to-color extrinsics')  # 不使用像素等比例缩放替代标定
            self.rotation = np.asarray(extrinsics.rotation, dtype=float).reshape(3, 3, order='F')  # RealSense 外参按列存储
            self.translation = np.asarray(extrinsics.translation, dtype=float)  # 外参平移单位为米
            if (self.translation.shape != (3,) or not np.isfinite(self.translation).all()
                    or not np.isfinite(self.rotation).all()
                    or not np.allclose(self.rotation.T @ self.rotation, np.eye(3), atol=1e-4)
                    or not np.isclose(np.linalg.det(self.rotation), 1., atol=1e-4)):
                raise ValueError('Invalid depth-to-color extrinsics')  # 拒绝退化或反射变换

    def color_ray(self, pixel):  # 彩色像素对应的去畸变射线，Z 分量为 1
        uv = np.asarray(pixel, dtype=float)  # 关键点允许亚像素坐标
        width, height = self.color_size  # 彩色图边界
        if (uv.shape != (2,) or not np.isfinite(uv).all()
                or not (0 <= uv[0] < width and 0 <= uv[1] < height)):
            return None  # 越界点不夹到边缘，避免伪造目标
        return np.r_[cv2.undistortPoints(uv.reshape(1, 1, 2), self.color_k, self.color_d).ravel(), 1.]

    def point(self, pixel, radius=2):
        uv = np.asarray(pixel, dtype=float)
        ray = self.color_ray(uv)
        if ray is None:
            return None
        width, height = self.color_size
        if not self.raw:
            x, y = np.rint(uv).astype(int)  # 已对齐深度直接按彩色像素查询
            r = max(1, int(radius))  # 中值窗口至少覆盖邻域
            values = self.depth[max(0, y-r):min(height, y+r+1), max(0, x-r):min(width, x+r+1)] * self.scale  # 转为米
            values = values[np.isfinite(values) & (values > .18) & (values < 3.)]  # 去掉盲区、孔洞与过远值
            return ray * np.median(values) if values.size >= 3 else None  # 三个有效像素才接受深度

        # 只搜索彩色射线在深度图上的极线；不生成整幅对齐图或点云。
        endpoints = ((np.array([.18, 3.])[:, None] * ray - self.translation) @ self.rotation)  # 彩色射线转到深度坐标
        if np.any(endpoints[:, 2] <= 0):
            return None  # 搜索线段必须位于深度相机前方
        projected = cv2.projectPoints(endpoints, np.zeros(3), np.zeros(3), self.depth_k, self.depth_d)[0].reshape(-1, 2)  # 极线端点
        h, w = self.depth.shape  # 原始深度图尺寸
        inside, a, b = cv2.clipLine((0, 0, w, h), tuple(np.rint(projected[0]).astype(int)), tuple(np.rint(projected[1]).astype(int)))  # 限定搜索范围
        if not inside:
            return None  # 两相机无重叠视野时没有可靠对应点
        count = int(np.max(np.abs(np.subtract(b, a)))) + 1  # 每个极线像素至多采样一次
        line = np.rint(np.linspace(a, b, count)).astype(int)  # 极线上所有候选像素
        offsets = np.array([(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1)])  # 邻域容忍像素取整和轻微极线弯曲
        pixels = np.unique((line[:, None, :] + offsets).reshape(-1, 2), axis=0)  # 去掉重复候选
        pixels = pixels[(pixels[:, 0] >= 0) & (pixels[:, 0] < w) & (pixels[:, 1] >= 0) & (pixels[:, 1] < h)]  # 去掉边界外候选
        z = self.depth[pixels[:, 1], pixels[:, 0]].astype(float) * self.scale  # 读取实际测得的深度
        valid = np.isfinite(z) & (z > .18) & (z < 3.)  # 深度不可用的候选不参与匹配
        pixels, z = pixels[valid], z[valid]  # 保留有效对应点
        if len(z) < 3:
            return None  # 没有足够实测深度
        rays = cv2.undistortPoints(pixels.astype(float).reshape(-1, 1, 2), self.depth_k, self.depth_d).reshape(-1, 2)  # 深度相机射线
        points = np.column_stack((rays, np.ones(len(z)))) * z[:, None]  # 深度相机三维坐标
        points = points @ self.rotation.T + self.translation  # 转到彩色相机坐标
        points = points[points[:, 2] > .18]  # 只保留彩色相机前方候选
        if len(points) < 3:
            return None  # 退化变换不可输出目标
        reprojection = cv2.projectPoints(points, np.zeros(3), np.zeros(3), self.color_k, self.color_d)[0].reshape(-1, 2)  # 回投到彩色图验证对应关系
        error = np.linalg.norm((reprojection - uv) / self.reprojection_scale, axis=1)  # 高分辨率回投误差换回参考像素，避免同一空间点因彩色放大被拒绝
        best = np.argmin(error)  # 选重投影误差最小的深度层
        good = (error <= 2.5) & (np.abs(points[:, 2] - points[best, 2]) <= .03)  # 防止手部与背景深度混合
        return ray * np.median(points[good, 2]) if np.count_nonzero(good) >= 3 else None  # 对匹配层取中值，保持彩色射线几何
