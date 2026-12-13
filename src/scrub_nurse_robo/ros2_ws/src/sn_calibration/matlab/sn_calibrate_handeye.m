function resultDir = sn_calibrate_handeye(root, intrinsicsMat)
% 使用已采集图像和实际位姿求解；独立验证组可选，不要求额外补采。
assert(exist('estimateCameraRobotTransform','file')~=0, ...
    'Install Computer Vision Toolbox / Multi-Sensor Calibration Tools for your MATLAB release');
[session,records,observations] = sn_reviewed(root,{'handeye','validation','intrinsics','intrinsics_check'});
mode = sn_calibration_mode(session);
assert(session.tcp_definition.confirmed,'Active UR TCP must be confirmed');
if strcmp(mode,'eye_to_hand')
    assert(isfield(session.board,'attachment') && strcmp(session.board.attachment,'active_tcp') ...
        && isfield(session.board,'mount_confirmed') && isequal(session.board.mount_confirmed,true), ...
        'Eye-to-hand board attachment to active TCP must be confirmed');
end
ld = load(intrinsicsMat,'intrinsics','session','calibration_id');
assert(isfield(ld,'calibration_id'),'Intrinsics have no calibration version; rerun sn_calibrate_intrinsics');
assert(strcmp(ld.session.session_id,session.session_id),'Intrinsics belong to another session');
hasRobot=cellfun(@(r) ~isempty(r.robot),records);
records=records(hasRobot); observations=observations(hasRobot);
fit = find(cellfun(@(r) strcmp(r.group,'handeye'),records));
if isempty(fit)
    fit=find(cellfun(@(r) ~any(strcmp(r.group,{'validation','intrinsics_check'})),records));
end
validation = find(cellfun(@(r) strcmp(r.group,'validation'),records));
assert(numel(fit)>=3,'At least three usable image/actual-pose pairs are required for hand-eye calibration');
% 只处理本次拟合和可选验证用的机器人样本；内参组可曾移动标定板。
fitCount=numel(fit); selected=[fit(:);validation(:)];
records=records(selected); observations=observations(selected);
fit=(1:fitCount).'; validation=(fitCount+1:numel(records)).';
n = numel(records);
Tct = zeros(4,4,n); Tbg = zeros(4,4,n); reprojection = zeros(n,1);
for i = 1:n
    r = records{i};
    assert(~isempty(r.robot),'Missing actual robot pose for %s',r.sample_id);
    assert(isequal([r.image.height r.image.width],double(ld.intrinsics.ImageSize)), 'Image resolution changed');
    Tbg(:,:,i) = double(r.robot.T_bg);
    assert(norm(Tbg(:,:,i)-sn_pose6(r.robot.actual_tcp_pose_m_rotvec_rad),'fro')<1e-8, ...
        'Robot matrix/rotation-vector mismatch');
    [Tct(:,:,i),reprojection(i)] = sn_board_pose(observations(i),ld.intrinsics,session.board.square_size_m);
end
% 至少两个独立旋转轴；只平移或单轴旋转不具备可靠可观测性。
rotvecs = zeros(numel(fit)-1,3);
for k = 2:numel(fit)
    R = Tbg(1:3,1:3,fit(1)).' * Tbg(1:3,1:3,fit(k));
    rotvecs(k-1,:) = sn_rotvec(R);
end
sv = svd(rotvecs);
assert(numel(sv)>=2 && sv(2)>0.05,'Insufficient rotation about two independent axes');
for k = 1:numel(fit)
    boardToCamera(k,1) = rigidtform3d(Tct(:,:,fit(k))); %#ok<AGROW>
    tcpToBase(k,1) = rigidtform3d(Tbg(:,:,fit(k))); %#ok<AGROW>
end
% 两种安装都输入 board->camera 和 active TCP->base，不反转 gripperPose。
if strcmp(mode,'eye_to_hand')
    cameraToBase = estimateCameraRobotTransform(boardToCamera,tcpToBase,"stationary-camera");
    Tbc = cameraToBase.A; % 彩色光学坐标 -> UR 原生 Base
    consistent = zeros(4,4,n);
    for i = 1:n, consistent(:,:,i) = Tbg(:,:,i) \ (Tbc*Tct(:,:,i)); end
    consistencyLabel = 'Board in active TCP';
else
    cameraToTCP = estimateCameraRobotTransform(boardToCamera,tcpToBase,"moving-camera");
    Tgc = cameraToTCP.A; % 彩色光学坐标 -> 实际 TCP
    consistent = zeros(4,4,n);
    for i = 1:n, consistent(:,:,i) = Tbg(:,:,i)*Tgc*Tct(:,:,i); end
    consistencyLabel = 'Board in Base';
end
% 仅用拟合组建立参考：眼在手上为 T_bt，眼在手外为固定安装的 T_gt。
% validation 绝不参与参考位姿平均，避免验证数据泄漏。
reference = eye(4);
reference(1:3,4) = mean(consistent(1:3,4,fit),3);
[U,~,V] = svd(sum(consistent(1:3,1:3,fit),3));
reference(1:3,1:3) = U*diag([1 1 det(U*V.')])*V.';
translation = zeros(n,1); rotationDeg = zeros(n,1);
for i = 1:n
    translation(i) = norm(consistent(1:3,4,i)-reference(1:3,4));
    angle = norm(sn_rotvec(reference(1:3,1:3).'*consistent(1:3,1:3,i)));
    rotationDeg(i) = rad2deg(angle);
end
ids = string(cellfun(@(r) r.sample_id,records,'UniformOutput',false));
groups = string(cellfun(@(r) r.group,records,'UniformOutput',false));
usedForFit=false(n,1); usedForFit(fit)=true;
report = table(ids,groups,usedForFit,translation,rotationDeg,reprojection, ...
    VariableNames={'sample_id','group','used_for_fit','translation_error_m','rotation_error_deg','reprojection_undistorted_rms_px'});
resultDir = sn_result_dir(root,'handeye');
writetable(report,fullfile(resultDir,'consistency.csv'));
writetable(report(validation,:),fullfile(resultDir,'validation.csv'));
if strcmp(mode,'eye_to_hand')
    Tgt = reference;
    save(fullfile(resultDir,'handeye.mat'),'cameraToBase','Tbc','Tgt','Tbg','Tct', ...
        'consistent','reference','report','session','mode');
else
    Tbt = consistent; % 保持现有 MAT 接口兼容。
    save(fullfile(resultDir,'handeye.mat'),'cameraToTCP','Tgc','Tbg','Tct','Tbt', ...
        'reference','report','session','mode');
end
fitSummary = struct('sample_count',numel(fit), ...
    'translation_rms_m',sqrt(mean(translation(fit).^2)), ...
    'translation_max_m',max(translation(fit)), ...
    'rotation_rms_deg',sqrt(mean(rotationDeg(fit).^2)), ...
    'rotation_max_deg',max(rotationDeg(fit)));
summary=struct('available',false,'sample_count',0);
if ~isempty(validation)
    summary=struct('available',true,'sample_count',numel(validation), ...
        'translation_rms_m',sqrt(mean(translation(validation).^2)), ...
        'translation_max_m',max(translation(validation)), ...
        'rotation_rms_deg',sqrt(mean(rotationDeg(validation).^2)), ...
        'rotation_max_deg',max(rotationDeg(validation)));
end
result = struct('intrinsics_calibration_id',ld.calibration_id,'session_id',session.session_id,'units','m', ...
    'calibration_mode',mode,'child_frame',session.frames.optical, ...
    'fit_sample_ids',{cellstr(ids(fit))}, ...
    'validation_sample_ids',{cellstr(ids(validation))}, ...
    'fit_consistency',fitSummary,'validation',summary);
if strcmp(mode,'eye_to_hand')
    result.direction = 'color_optical_to_base';
    result.parent_frame = session.frames.base;
    result.T_bc = Tbc;
    result.T_gt = reference; % board -> active TCP；无需预先测量此刚性安装外参。
else
    result.direction = 'color_optical_to_active_tcp';
    result.parent_frame = session.frames.tcp;
    result.T_gc = Tgc;
    result.reference_T_bt = reference;
end
sn_write_json(fullfile(resultDir,'handeye.json'),result);
fig=figure('Visible','off'); tiledlayout(2,1); nexttile;
bar(translation*1000); ylabel([consistencyLabel ' / mm']);
nexttile; bar(rotationDeg); ylabel([consistencyLabel ' / deg']); xlabel('Sample index (see CSV)');
exportgraphics(fig,fullfile(resultDir,'consistency.png')); close(fig);
fprintf('%s fit consistency RMS: %.3f mm, %.3f deg.\n',consistencyLabel, ...
    fitSummary.translation_rms_m*1000,fitSummary.rotation_rms_deg);
if summary.available
    fprintf('Independent validation RMS: %.3f mm, %.3f deg.\n', ...
        summary.translation_rms_m*1000,summary.rotation_rms_deg);
else
    fprintf('No independent validation set; reporting fitting consistency only.\n');
end
fprintf('Results: %s\n',resultDir);
end
