function mode = sn_calibration_mode(session)
% 老会话缺少模式字段时只按原来的眼在手上解释；不根据 TF/文件名猜测。
mode = 'eye_in_hand';
if isfield(session,'calibration_mode'), mode = char(session.calibration_mode); end
assert(any(strcmp(mode,{'eye_in_hand','eye_to_hand'})), ...
    'Unknown calibration_mode: %s',mode);
end
