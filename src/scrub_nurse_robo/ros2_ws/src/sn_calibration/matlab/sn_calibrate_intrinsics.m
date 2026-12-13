function resultDir = sn_calibrate_intrinsics(root)
% 优先使用内参组；只有手眼组时复用其图像。独立检查组可选。
[session,records,observations] = sn_reviewed(root,{'intrinsics','intrinsics_check','handeye','validation'});
fit = find(cellfun(@(r) strcmp(r.group,'intrinsics'),records));
check = find(cellfun(@(r) strcmp(r.group,'intrinsics_check'),records));
if isempty(fit)
    fit=find(cellfun(@(r) ~any(strcmp(r.group,{'intrinsics_check','validation'})),records));
    fprintf('No separate intrinsics group: reusing %d collected images for intrinsic calibration.\n',numel(fit));
end
assert(numel(fit)>=3,'At least three usable checkerboard views are required for intrinsic calibration');
boardSize = observations(fit(1)).board_size;
world = generateCheckerboardPoints(boardSize,session.board.square_size_m);
imagePoints = cat(3,observations(fit).points);
imageSize = [session.factory_color_camera_info.height session.factory_color_camera_info.width];
[cameraParams,used,estimationErrors] = estimateCameraParameters(imagePoints,world, ...
    ImageSize=imageSize,WorldUnits='m',EstimateSkew=false, ...
    EstimateTangentialDistortion=true,NumRadialDistortionCoefficients=3);
used = logical(used(:));
assert(nnz(used)>=3,'Fewer than three valid intrinsic views survived estimation');
intrinsics = cameraParams.Intrinsics;
resultDir = sn_result_dir(root,'intrinsics');
[~,calibration_id] = fileparts(resultDir);
fit_ids = string(cellfun(@(r) r.sample_id,records(fit),'UniformOutput',false));
check_ids = string(cellfun(@(r) r.sample_id,records(check),'UniformOutput',false));
fit_rms = NaN(numel(fit),1);
acceptedFit = find(used);
for k = 1:numel(acceptedFit)
    local = acceptedFit(k);
    residual = cameraParams.ReprojectedPoints(:,:,k)-imagePoints(:,:,local);
    fit_rms(local) = sqrt(mean(sum(residual.^2,2)));
end
check_rms = zeros(numel(check),1);
for k = 1:numel(check)
    [~,check_rms(k)] = sn_board_pose(observations(check(k)),intrinsics,session.board.square_size_m);
end
report = table([fit_ids;check_ids], ...
    string(cellfun(@(r) r.group,records([fit(:);check(:)]),'UniformOutput',false)), ...
    [used;false(numel(check),1)],[fit_rms;check_rms], ...
    VariableNames={'sample_id','group','used_for_fit','rms_pixels'});
writetable(report,fullfile(resultDir,'reprojection.csv'));
save(fullfile(resultDir,'cameraParams.mat'),'cameraParams','intrinsics','estimationErrors', ...
    'report','session','boardSize','calibration_id');
checkSummary=[];
if ~isempty(check), checkSummary=sqrt(mean(check_rms.^2)); end
export = struct('calibration_id',calibration_id,'session_id',session.session_id,'units','m', ...
    'optical_frame',session.frames.optical,'pixel_coordinates','matlab_1_based', ...
    'image_size',double(intrinsics.ImageSize),'focal_length',double(intrinsics.FocalLength), ...
    'principal_point',double(intrinsics.PrincipalPoint), ...
    'radial_distortion',double(intrinsics.RadialDistortion), ...
    'tangential_distortion',double(intrinsics.TangentialDistortion), ...
    'skew',0,'fit_sample_ids',{cellstr(fit_ids(used))}, ...
    'check_sample_ids',{cellstr(check_ids)}, ...
    'fit_rms_pixels',sqrt(mean(fit_rms(used).^2)), ...
    'check_rms_undistorted_pixels',checkSummary);
sn_write_json(fullfile(resultDir,'intrinsics.json'),export);
fig=figure('Visible','off'); showReprojectionErrors(cameraParams);
exportgraphics(fig,fullfile(resultDir,'reprojection.png')); close(fig);
factory = reshape(session.factory_color_camera_info.K,3,3).';
fprintf('New fx/fy: %.3f %.3f | factory ROS fx/fy: %.3f %.3f\n',intrinsics.FocalLength,factory(1,1),factory(2,2));
fprintf('New ROS cx/cy (MATLAB - 1): %.3f %.3f | factory: %.3f %.3f\n', ...
    intrinsics.PrincipalPoint-1,factory(1,3),factory(2,3));
fprintf('Results: %s\n',resultDir);
end
