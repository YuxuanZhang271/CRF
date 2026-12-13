function [intrinsicDir,handeyeDir,exportDir] = sn_calibrate_all(root)
% 拍完直接运行：自动角点检测 → 内参 → 手眼 → ROS YAML。
% 只有 handeye 组也可直接求解，复用其图像估计内参；独立验证可选。
% 已有人工审核结果时沿用，否则全程无逐图确认和额外采集要求。
% 不传 root 时使用 calibration_data 下最近的眼在手上会话。
% 眼在手外使用 sn_calibrate_eye_to_hand，或显式传入带模式的会话目录。
if nargin<1 || strlength(string(root))==0
    source=char(java.io.File([mfilename('fullpath') '.m']).getCanonicalPath());
    workspace=fileparts(fileparts(fileparts(fileparts(source))));
    files=dir(fullfile(workspace,'calibration_data','*','session.json'));
    eligible=false(size(files));
    for i=1:numel(files)
        session=jsondecode(fileread(fullfile(files(i).folder,files(i).name)));
        eligible(i)=strcmp(sn_calibration_mode(session),'eye_in_hand');
    end
    files=files(eligible);
    assert(~isempty(files),'No dataset in calibration_data; pass its directory to sn_calibrate_all(root)');
    [~,latest]=max([files.datenum]); root=files(latest).folder;
end
fprintf('Dataset: %s\n',char(root));
intrinsicDir = sn_calibrate_intrinsics(root);
handeyeDir = sn_calibrate_handeye(root,fullfile(intrinsicDir,'cameraParams.mat'));
exportDir = sn_export_results(root,intrinsicDir,handeyeDir);
fprintf('Intrinsic JSON: %s\n',fullfile(intrinsicDir,'intrinsics.json'));
fprintf('Hand-eye JSON: %s\n',fullfile(handeyeDir,'handeye.json'));
fprintf('Calibration complete.\n');
end
