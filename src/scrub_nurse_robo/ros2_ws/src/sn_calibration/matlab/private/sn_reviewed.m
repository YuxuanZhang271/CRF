function [session, records, observations] = sn_reviewed(root, groups)
% 自动获取完整棋盘格角点；已有人工审核结果时尊重其接受/排除和角点方向。
% 不弹窗、不要求逐图确认；原始图片及 record.json 保持不变。
[session, allRecords] = sn_load_dataset(root);
empty = struct('sample_id',{},'image_sha256',{},'board_size',{}, ...
    'points',{},'accepted',{},'reason',{},'flip180',{});
manual = empty;
file = fullfile(root,'review','review_points.mat');
if isfile(file)
    prior = load(file,'observations'); manual = prior.observations;
end
folder = fullfile(root,'detection'); if ~isfolder(folder), mkdir(folder); end
cacheFile = fullfile(folder,'auto_points.mat');
automatic = empty;
if isfile(cacheFile)
    prior = load(cacheFile,'observations'); automatic = prior.observations;
end
records = {}; observations = empty; log = struct('sample_id',{},'accepted',{},'reason',{});
expected = double([session.board.rows session.board.cols]);
canonical = [];
for i = 1:numel(allRecords)
    r = allRecords{i};
    if ~any(strcmp(r.group,groups)) || ~r.valid, continue; end
    index = find(strcmp({manual.sample_id},r.sample_id));
    cached = find(strcmp({automatic.sample_id},r.sample_id));
    if ~isempty(index)
        assert(isscalar(index),'Duplicate review for %s',r.sample_id);
        o = manual(index);
        assert(strcmp(o.image_sha256,r.image_sha256),'Review belongs to another image');
    elseif ~isempty(cached) && strcmp(automatic(cached).image_sha256,r.image_sha256)
        o = automatic(cached);
    else
        I = imread(r.absolute_image);
        [points,dims] = detectCheckerboardPoints(I,PartialDetections=false);
        complete = ~isempty(points) && isequal(sort(double(dims)),sort(expected)) ...
            && size(points,1)==prod(expected-1);
        reason = '';
        if ~complete, reason = 'Complete configured checkerboard not detected'; end
        if ~isequal([size(I,1) size(I,2)], ...
                [session.factory_color_camera_info.height session.factory_color_camera_info.width])
            complete = false; reason = 'Image resolution differs from the frozen profile';
        end
        o = struct('sample_id',r.sample_id,'image_sha256',r.image_sha256, ...
            'board_size',double(dims),'points',points,'accepted',complete,'reason',reason,'flip180',false);
        if isempty(cached), automatic(end+1)=o; else, automatic(cached)=o; end %#ok<AGROW>
    end
    if o.accepted
        if isempty(canonical), canonical=o.board_size; end
        if ~isequal(canonical,o.board_size)
            o.accepted=false; o.reason='Checkerboard axes differ from other accepted samples';
        end
    end
    log(end+1)=struct('sample_id',r.sample_id,'accepted',o.accepted,'reason',o.reason); %#ok<AGROW>
    if o.accepted
        records{end+1,1}=r; observations(end+1,1)=o; %#ok<AGROW>
    else
        fprintf('Skipped %s: %s\n',r.sample_id,o.reason);
    end
end
cache=struct('observations',automatic);
save(cacheFile,'-struct','cache');
if ~isempty(log), writetable(struct2table(log),fullfile(folder,'detection.csv')); end
fprintf('Automatic corner detection: %d/%d selected samples usable.\n',numel(records),numel(log));
end
