function folder = sn_result_dir(root, kind)
% 每次运行单独保存，避免覆盖已有标定结果。
[~,uid] = fileparts(tempname);
folder = fullfile(root,'results',kind,[char(datetime('now','Format','yyyyMMdd_HHmmss')) '_' uid]);
mkdir(folder);
end
