function [Tct, rmsPixels] = sn_board_pose(observation, intrinsics, squareSize)
% 使用原始图像的检测角点，只去畸变角点一次；不裁剪图像，不改变主点。
world = generateCheckerboardPoints(observation.board_size,squareSize);
points = undistortPoints(observation.points,intrinsics);
pinhole = cameraIntrinsics(intrinsics.FocalLength,intrinsics.PrincipalPoint,intrinsics.ImageSize);
pose = estimateExtrinsics(points,world,pinhole); % 标定板 → 相机，列向量约定
Tct = pose.A;
cameraPoints = Tct(1:3,1:3) * [world zeros(size(world,1),1)].' + Tct(1:3,4);
assert(all(cameraPoints(3,:) > 0),'Board pose is behind the camera');
projected = (cameraPoints(1:2,:) ./ cameraPoints(3,:)).' .* intrinsics.FocalLength + intrinsics.PrincipalPoint;
rmsPixels = sqrt(mean(sum((projected-points).^2,2))); % 去畸变像素域误差
end
