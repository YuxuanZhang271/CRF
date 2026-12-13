function sn_review_dataset(root, redo)
% 显示每张图的物理原点和 X/Y 轴，人工核对；不使用 OpenCV 的角点编号。
% k=接受，f=翻转180度后重新看，x=排除并记录原因，q=保存退出。
if nargin < 2, redo = false; end
[session, records] = sn_load_dataset(root);
folder = fullfile(root,'review'); if ~isfolder(folder), mkdir(folder); end
file = fullfile(folder,'review_points.mat');
observations = struct('sample_id',{},'image_sha256',{},'board_size',{}, ...
    'points',{},'accepted',{},'reason',{},'flip180',{});
if isfile(file)
    previous = load(file,'observations'); observations = previous.observations;
end
expected = [session.board.rows session.board.cols];
fig = figure('Name','Check physical origin and board axes');
for i = 1:numel(records)
    r = records{i};
    old = find(strcmp({observations.sample_id},r.sample_id));
    if ~isempty(old) && ~redo, continue; end
    I = imread(r.absolute_image);
    [points,dims] = detectCheckerboardPoints(I,PartialDetections=false);
    o = struct('sample_id',r.sample_id,'image_sha256',r.image_sha256, ...
        'board_size',double(dims),'points',points,'accepted',false,'reason','','flip180',false);
    complete = ~isempty(points) && isequal(sort(double(dims)),sort(double(expected))) ...
        && size(points,1) == prod(expected-1);
    if complete
        accepted = observations([observations.accepted]);
        if ~isempty(accepted) && ~isequal(accepted(1).board_size,double(dims))
            complete = false; o.reason = 'Board axes swapped relative to previous accepted samples';
        end
    else
        o.reason = 'Complete board with configured square counts not detected';
    end
    if complete
        world = generateCheckerboardPoints(dims,session.board.square_size_m);
        ix = find(world(:,1)>0 & world(:,2)==0,1);
        iy = find(world(:,2)>0 & world(:,1)==0,1);
        while true
            figure(fig); imshow(I); hold on;
            plot(o.points(:,1),o.points(:,2),'g.');
            plot(o.points(1,1),o.points(1,2),'ro',MarkerSize=12,LineWidth=2);
            text(o.points(1,1)+8,o.points(1,2),'O',Color='red',FontSize=14);
            plot(o.points([1 ix],1),o.points([1 ix],2),'r-',LineWidth=3);
            plot(o.points([1 iy],1),o.points([1 iy],2),'b-',LineWidth=3);
            text(o.points(ix,1),o.points(ix,2),'X',Color='red',FontSize=16);
            text(o.points(iy,1),o.points(iy,2),'Y',Color='blue',FontSize=16);
            title(sprintf('%s | %s | %d/%d',r.group,r.sample_id,i,numel(records)),Interpreter='none');
            hold off; drawnow;
            command = lower(strtrim(input('k=accept, f=flip180, x=exclude, q=save/quit: ','s')));
            if strcmp(command,'f')
                o.points = flipud(o.points); o.flip180 = ~o.flip180;
            elseif strcmp(command,'k')
                o.accepted = true; break;
            elseif strcmp(command,'x')
                o.reason = input('Exclusion reason: ','s'); break;
            elseif strcmp(command,'q')
                save(file,'observations'); close(fig); return;
            end
        end
        exportgraphics(fig,fullfile(folder,[r.sample_id '.png']));
    else
        fprintf('Excluded %s: %s\n',r.sample_id,o.reason);
    end
    if isempty(old), observations(end+1) = o; else, observations(old) = o; end %#ok<AGROW>
    save(file,'observations');
    summary = rmfield(observations,{'points','board_size'});
    writetable(struct2table(summary),fullfile(folder,'review.csv'));
end
if isgraphics(fig), close(fig); end
fprintf('Review saved in %s\n',folder);
end
