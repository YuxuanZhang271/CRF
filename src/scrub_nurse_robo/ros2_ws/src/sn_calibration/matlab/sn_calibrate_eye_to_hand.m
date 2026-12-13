function [intrinsicDir,handeyeDir,exportDir] = sn_calibrate_eye_to_hand(root)
% 固定相机、棋盘格刚性安装在活动 TCP 上；采集与原包相同，显式选择眼在手外。
% 不传 root 时仅查找工程 calibration_data_eye_to_hand 下的眼在手外会话。
if nargin<1 || strlength(string(root))==0
    source=char(java.io.File([mfilename('fullpath') '.m']).getCanonicalPath());
    workspace=fileparts(fileparts(fileparts(fileparts(source))));
    files=dir(fullfile(workspace,'calibration_data_eye_to_hand','*','session.json'));
    eligible = false(size(files));
    for i=1:numel(files)
        session=jsondecode(fileread(fullfile(files(i).folder,files(i).name)));
        eligible(i)=strcmp(sn_calibration_mode(session),'eye_to_hand');
    end
    files=files(eligible);
    assert(~isempty(files),'No eye_to_hand dataset; pass a session directory explicitly');
    [~,latest]=max([files.datenum]); root=files(latest).folder;
end
session=jsondecode(fileread(fullfile(root,'session.json')));
assert(strcmp(sn_calibration_mode(session),'eye_to_hand'), ...
    'This entry requires an eye_to_hand session; do not reuse eye-in-hand images/poses');
[intrinsicDir,handeyeDir,exportDir]=sn_calibrate_all(root);
end
