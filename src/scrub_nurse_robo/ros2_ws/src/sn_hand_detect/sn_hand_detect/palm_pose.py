"""用部分实测关键点配准当前帧手模型，保持同一个掌心原点。"""

from itertools import combinations  # 少量关键点的三点一致性检查，不引入新依赖

import numpy as np  # 只计算小矩阵，不生成整幅点云


PALM_CENTER = (0, 5, 9, 17)  # 与原追踪定义一致：腕部、食指根、中指根、小指根的均值
PALM_CORE = (0, 5, 9, 13, 17)  # 掌部骨架优先，避免可弯曲的手指及背景深度压过可靠指根
PALM_SAMPLES = (0, 5, 9, 13, 17, 1, 2, 6, 10, 14, 18)  # 优先掌部，再使用拇指根及四指近端关节


def landmark_in_image(landmark):
    """屏外或非数值关键点不能夹到画面边缘作为有效深度。"""
    return (landmark is not None  # 缺失点不参与采样
            and np.isfinite([landmark.x, landmark.y]).all()  # 排除 NaN 与无穷坐标
            and 0. <= landmark.x < 1. and 0. <= landmark.y < 1.)  # 使用真实图像边界


def palm_rotation(points, position):
    """用统一的腕到中指方向和食指到小指方向定义掌面，退化时仅输出位置。"""
    wrist, index, middle, pinky = points  # 可来自实测，或经合格配准补全
    forward, side = middle-wrist, pinky-index  # 保留原有掌部坐标轴定义
    normal = np.cross(forward, side)  # 第三轴为掌面法线
    if np.linalg.norm(forward) <= .01 or np.linalg.norm(normal) <= 1e-4:
        return None  # 几何退化不能输出可靠朝向
    forward = forward / np.linalg.norm(forward)  # 第一轴单位化
    normal = normal / np.linalg.norm(normal)  # 法线单位化
    if np.dot(normal, -position) < 0.:
        normal = -normal  # 与原逻辑相同，法线选择朝向相机的一侧
    return np.column_stack((forward, np.cross(normal, forward), normal))  # 正交右手系


def _similarity(source, measured):
    """SVD 求 measured = scale * rotation * source + translation。"""
    a, b = source-source.mean(axis=0), measured-measured.mean(axis=0)  # 去除两组点的平移
    if min(np.linalg.svd(a, compute_uv=False)[1], np.linalg.svd(b, compute_uv=False)[1]) / np.sqrt(len(a)) < .002:
        return None  # 至少需要两个方向的毫米级跨度，拒绝重合或近共线点
    u, singular, vh = np.linalg.svd(a.T @ b)  # 配准对应的当前帧模型和实测三维点
    signs = np.array([1., 1., np.linalg.det(vh.T @ u.T)])  # 禁止反射解改变手的几何关系
    rotation = vh.T @ np.diag(signs) @ u.T  # 合法的模型到相机旋转
    scale = np.dot(singular, signs) / np.sum(a*a)  # 实测深度确定尺度，模型米制尺寸允许适度误差
    if not .5 <= scale <= 2.:
        return None  # 严重尺度失配通常说明采到了背景或模型失效
    translation = measured.mean(axis=0) - scale * rotation @ source.mean(axis=0)  # 相机中的平移
    return scale, rotation, translation  # 不缓存旧帧位姿


def estimate_partial_palm(model_landmarks, measured_points, max_error=.015):
    """至少三个非共线深度点估计掌心；失败返回 None，不复用旧目标。"""
    if model_landmarks is None or len(model_landmarks) != 21:
        return None  # 不把二维归一化坐标冒充米制手模型
    model = np.array([[p.x, p.y, p.z] for p in model_landmarks], dtype=float)  # MediaPipe 当前帧的相对三维手形
    if not np.isfinite(model).all() or not np.isfinite(max_error) or max_error <= 0.:
        return None  # 非有限模型或配置不能用于补全
    ids = [i for i in PALM_SAMPLES if measured_points.get(i) is not None]  # 只采用实际有深度的对应点
    if len(ids) < 3:
        return None  # 一两个点无法确定完整三维配准
    core = {i: measured_points[i] for i in PALM_CORE if measured_points.get(i) is not None}  # 同一帧可靠掌部点单独构成候选
    if 3 <= len(core) < len(ids):
        result = estimate_partial_palm(model_landmarks, core, max_error)  # 先验证掌部；点集不再缩小后不会继续递归
        if result is not None:
            return result  # 手指弯曲或其深度异常不能否决一个合格的掌部解
    source, measured = model[ids], np.asarray([measured_points[i] for i in ids], dtype=float)  # 保持关键点编号对应
    if measured.shape != source.shape or not np.isfinite(measured).all():
        return None  # 坐标维数和数值必须合法
    best_mask, best_score = None, (-1, -np.inf)  # 优先选内点多、残差小的解
    seeds = [tuple(range(len(ids)))]  # 常见正常帧只需要一次全点拟合
    seeds.extend(combinations(range(len(ids)), 3))  # 有异常深度时用三点子集寻找一致的手部深度层
    for seed in seeds:
        fit = _similarity(source[list(seed)], measured[list(seed)])  # 拒绝退化三点及异常尺度
        if fit is None:
            continue  # 换一组实际可用点
        scale, rotation, translation = fit  # 当前候选模型到相机变换
        errors = np.linalg.norm(scale * source @ rotation.T + translation-measured, axis=1)  # 与实测深度比较米制残差
        mask = errors <= max_error  # 超差的深度不用于构造目标
        count = int(mask.sum())  # 至少三个一致点
        score = (count, -float(np.mean(errors[mask]))) if count else (0, -np.inf)  # 相同内点数时取残差更小的解
        if count >= max(3, len(ids)//2+1) and score > best_score:
            best_mask, best_score = mask, score  # 保存最一致的手部点集
        if count == len(ids):
            break  # 所有点一致时无需遍历三点组合
    if best_mask is None:
        return None  # 没有可验证的部分手部观测
    for _ in range(len(ids)):  # 最小二乘后边界点可能超差，只删除这些点，不能扩大误差门限
        fit = _similarity(source[best_mask], measured[best_mask])  # 用全部内点重新求解
        if fit is None:
            return None  # 最终内点必须保持非退化几何
        scale, rotation, translation = fit
        errors = np.linalg.norm(scale * source @ rotation.T + translation-measured, axis=1)
        kept = best_mask & (errors <= max_error)  # 不把其他深度层补进内点集合
        if np.array_equal(kept, best_mask):
            break  # 拟合与内点集合已经一致
        if kept.sum() < max(3, len(ids)//2+1):
            return None  # 删除边界点后仍必须满足一致性点数
        best_mask = kept  # 在剩余有效点上重算，避免一个边界点否决整帧
    scale, rotation, translation = fit  # 缺失点由当前帧模型与实测配准补全
    errors = np.linalg.norm(scale * source[best_mask] @ rotation.T + translation-measured[best_mask], axis=1)  # 检查最终解而非仅检查三点种子
    if np.max(errors) > max_error:
        return None  # 重新拟合后不再满足残差要求则拒绝本帧
    palm = scale * model[list(PALM_CENTER)] @ rotation.T + translation  # 始终重建同样四个掌部参考点
    position = palm.mean(axis=0)  # 不能改为“本帧看见哪些点就平均哪些点”
    if not .18 < position[2] < 3. or np.linalg.norm(position-measured[best_mask].mean(axis=0)) > .25:
        return None  # 拒绝位于测距范围外或远离可见手部的外推掌心
    return position, palm_rotation(palm, position), int(best_mask.sum())  # 朝向可缺失，位置仍可用于现有 PBVS


def translate_palm_reference(position, previous_points, current_points, max_error=.015):
    """短时位置回退：用本帧至少三个掌部深度验证一致位移，不声称恢复朝向。"""
    ids = [i for i in PALM_CORE if previous_points.get(i) is not None and current_points.get(i) is not None]  # 只比较相同编号的掌部实测点
    if len(ids) < 3:
        return None  # 不能只用模型或单点刷新测量
    previous = np.asarray([previous_points[i] for i in ids], dtype=float)  # 来自最近一次可信定位
    current = np.asarray([current_points[i] for i in ids], dtype=float)  # 每一帧都必须有新鲜深度
    if previous.shape != (len(ids), 3) or current.shape != previous.shape or not np.isfinite([previous, current]).all():
        return None  # 非有限或畸形观测不能回退
    deltas = current-previous  # 相机坐标中的实测位移，包含相机自身的相对移动
    displacement = np.median(deltas, axis=0)  # 抑制单个掌部深度异常
    good = np.linalg.norm(deltas-displacement, axis=1) <= max_error  # 大幅转手或遮挡导致的非一致变化不能视为平移
    if good.sum() < max(3, len(ids)//2+1) or np.linalg.norm(displacement) > .1:
        return None  # 一致点不足或短时位移过大则拒绝，不靠放宽米制阈值追手
    if np.max(np.linalg.norm(previous[good]-previous[good].mean(axis=0), axis=1)) < .01:
        return None  # 支持点不能都挤在同一位置
    result = np.asarray(position) + np.mean(deltas[good], axis=0)  # 平移固定的掌心原点，避免平均可见点导致切换原点
    if not np.isfinite(result).all() or not .18 < result[2] < 3.:
        return None  # 仍须在相机有效测距范围内
    return result, None, int(good.sum())  # 无朝向的显式语义，下游继续使用位置与既有夹爪姿态选项


def estimate_rtmpose_palm(landmarks, measured, sampler, allow_partial, sample, *,
                          min_points, tolerance_m):
    """Estimate Z from visible joints. Keep the original palm target, even as support changes."""
    if all(measured[i] is not None for i in PALM_CENTER):
        palm = np.asarray([measured[i] for i in PALM_CENTER])
        # Reject implausible hand spans before averaging across a depth discontinuity.
        span = np.max(np.linalg.norm(palm[:, None] - palm, axis=2))
        if .01 <= span <= .16 and np.all((palm[:, 2] > .18) & (palm[:, 2] < 3.)):
            center = palm.mean(axis=0)
            return center, palm_rotation(palm, center), False
    if not allow_partial:
        return None

    # Only the 2D center defines the target ray. Never read depth at an inferred pixel.
    xy = np.mean([(landmarks[i].x, landmarks[i].y) for i in PALM_CENTER], axis=0)
    ray = sampler.color_ray(xy * sampler.color_size)
    if ray is None or not np.isfinite(ray).all():
        return None

    for indices in (PALM_CORE, PALM_SAMPLES, range(21)):
        for i in indices:
            if i not in measured:
                measured[i] = sample(i)
        points = np.asarray([measured[i] for i in indices if measured[i] is not None])
        if len(points) < min_points:
            continue
        points = points[np.isfinite(points).all(axis=1) & (points[:, 2] > .18) & (points[:, 2] < 3.)]
        if len(points) < min_points:
            continue
        z = points[:, 2]
        inliers = points[np.abs(z - np.median(z)) <= tolerance_m]
        if len(inliers) < max(min_points, len(points) // 2 + 1):
            continue
        if len(np.unique(inliers[:, :2].round(3), axis=0)) < min_points:
            continue
        center = ray * np.median(inliers[:, 2])
        # Require spatial support near the palm, not three copies of one pixel.
        if (np.max(np.linalg.norm(inliers - center, axis=1)) <= .16
                and np.max(np.linalg.norm(inliers - inliers.mean(axis=0), axis=1)) >= .01):
            return center, None, True
    return None
