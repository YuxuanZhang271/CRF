function sn_selftest(root, singleGroup, mode)
% 离线合成数据回归：不采相机，不连接机器人，不代表实际标定精度。
% 用已知内参和 T_gc 生成角点/配对位姿，再跑实际拟合、手眼和验证脚本。
if nargin<2, singleGroup=false; end
if nargin<3, mode='eye_in_hand'; end
assert(any(strcmp(mode,{'eye_in_hand','eye_to_hand'})),'Invalid calibration mode');
assert(~isfolder(root),'Choose a new temporary output directory');
mkdir(root); mkdir(fullfile(root,'samples')); mkdir(fullfile(root,'review'));
rng(42);
session = struct('schema_version',1,'session_id','SYNTHETIC_ONLY','units','m', ...
    'calibration_mode',mode, ...
    'frames',struct('base','base','tcp','ur_active_tcp','optical','camera1_color_optical_frame','camera_link','camera1_link'), ...
    'board',struct('id','synthetic','rows',7,'cols',10,'square_size_m',0.025), ...
    'tcp_definition',struct('confirmed',true,'config_id','synthetic', ...
        'tool0_to_tcp_m_rotvec_rad',[0 0 .16 0 0 0]), ...
    'device',struct('serial_number','SYNTHETIC_ONLY'), ...
    'factory_color_camera_info',struct('height',480,'width',640,'K',[650 0 320 0 660 240 0 0 1]), ...
    'capture_parameters',struct('tf_prefix',''), ...
    'T_camera_link_color_optical',sn_pose6([0 0 0 -.5 .5 -.5]));
if strcmp(mode,'eye_to_hand')
    session.board.attachment='active_tcp';
    session.board.mount_confirmed=true;
end
sn_write_json(fullfile(root,'session.json'),session);
boardSize = [7 10]; world = generateCheckerboardPoints(boardSize,.025);
world3 = [world zeros(size(world,1),1)];
truth = cameraIntrinsics([650 660],[321 241],[480 640], ...
    RadialDistortion=[-.1 .02 -.003],TangentialDistortion=[.001 -.0005]);
TgcTruth = sn_pose6([.02 .04 .08 .1 -.15 .2]);
TbtTruth = sn_pose6([.5 .1 .3 .2 .1 .3]);
TbcTruth = sn_pose6([.45 -.2 .3 .3 -.15 .2]);
TgtTruth = sn_pose6([.02 .03 .16 -.15 .1 .25]);
groups = [repmat("intrinsics",1,20),repmat("intrinsics_check",1,4), ...
          repmat("handeye",1,15),repmat("validation",1,5)];
if singleGroup, groups=repmat("handeye",1,26); end
observations = struct('sample_id',{},'image_sha256',{},'board_size',{}, ...
    'points',{},'accepted',{},'reason',{},'flip180',{});
for i = 1:numel(groups)
    Tct = sn_pose6([-.1+.05*(rand-.5),-.06+.05*(rand-.5),.45+.3*rand, ...
                    .8*(rand-.5),.8*(rand-.5),.8*(rand-.5)]);
    camera = Tct(1:3,1:3)*world3.'+Tct(1:3,4);
    x = camera(1,:)./camera(3,:); y = camera(2,:)./camera(3,:); r2=x.^2+y.^2;
    rad = 1-.1*r2+.02*r2.^2-.003*r2.^3;
    xd = x.*rad+2*.001*x.*y-.0005*(r2+2*x.^2);
    yd = y.*rad+.001*(r2+2*y.^2)-2*.0005*x.*y;
    points = [650*xd+321;660*yd+241].';
    assert(all(points(:,1)>1 & points(:,1)<640 & points(:,2)>1 & points(:,2)<480));
    id = sprintf('synthetic_%03d',i); folder=fullfile(root,'samples',id); mkdir(folder);
    % 这里只验证求解和数据契约；角点直接由已知模型生成，不假装完成了人工审核。
    image = uint8(ones(480,640,3)*180);
    image = insertMarker(image,points,'+',Color='black',Size=3);
    file = fullfile(folder,'image.png'); imwrite(image,file);
    fid=fopen(file,'rb'); bytes=fread(fid,Inf,'*uint8'); fclose(fid);
    md=java.security.MessageDigest.getInstance('SHA-256'); md.update(typecast(bytes,'int8'));
    hash=lower(reshape(dec2hex(typecast(md.digest(),'uint8'),2).',1,[]));
    robot=[];
    if any(groups(i)==["handeye","validation"])
        if strcmp(mode,'eye_to_hand')
            % T_bc*T_ct = T_bg*T_gt；标定板刚性安装于实际 TCP。
            Tbg = TbcTruth*Tct / TgtTruth;
        else
            Tbg = TbtTruth / (TgcTruth*Tct);
        end
        pose = [Tbg(1:3,4).' sn_rotvec(Tbg(1:3,1:3))];
        robot=struct('T_bg',Tbg,'actual_tcp_pose_m_rotvec_rad',pose);
    end
    record=struct('sample_id',id,'session_id',session.session_id,'group',groups(i), ...
        'image_file','image.png','image_sha256',hash,'valid',true,'robot',robot, ...
        'image',struct('height',480,'width',640));
    sn_write_json(fullfile(folder,'record.json'),record);
    observations(i)=struct('sample_id',id,'image_sha256',hash,'board_size',boardSize, ...
        'points',points,'accepted',true,'reason','synthetic known correspondences','flip180',false);
end
save(fullfile(root,'review','review_points.mat'),'observations');
previous = get(groot,'DefaultFigureVisible'); set(groot,'DefaultFigureVisible','off');
cleanup=onCleanup(@() set(groot,'DefaultFigureVisible',previous)); %#ok<NASGU>
intrinsicDir=sn_calibrate_intrinsics(root);
handeyeDir=sn_calibrate_handeye(root,fullfile(intrinsicDir,'cameraParams.mat'));
ld=load(fullfile(intrinsicDir,'cameraParams.mat'),'intrinsics');
assert(max(abs(ld.intrinsics.FocalLength-truth.FocalLength))<.1,'Synthetic intrinsics regression');
if strcmp(mode,'eye_to_hand')
    he=load(fullfile(handeyeDir,'handeye.mat'),'Tbc','Tgt');
    assert(norm(he.Tbc-TbcTruth,'fro')<1e-3,'Synthetic eye-to-hand camera->base regression');
    assert(norm(he.Tgt-TgtTruth,'fro')<1e-3,'Synthetic eye-to-hand board->TCP regression');
else
    he=load(fullfile(handeyeDir,'handeye.mat'),'Tgc');
    assert(norm(he.Tgc-TgcTruth,'fro')<1e-3,'Synthetic hand-eye direction/solver regression');
end
output=jsondecode(fileread(fullfile(handeyeDir,'handeye.json')));
assert(strcmp(output.calibration_mode,mode),'Result must preserve acquisition mode');
assert(output.fit_consistency.translation_rms_m<1e-4,'Synthetic fit consistency regression');
if ~singleGroup
    assert(output.validation.available && output.validation.sample_count==5, ...
        'Expected held-out validation samples');
    assert(output.validation.translation_rms_m<1e-4,'Synthetic validation regression');
end
if singleGroup
    assert(~output.validation.available && output.validation.sample_count==0, ...
        'Missing independent validation must be represented as unavailable');
end
sn_export_results(root,intrinsicDir,handeyeDir);
fprintf('SYNTHETIC MATLAB TEST PASSED (%s): %s\n',mode,root);
close all;
end
