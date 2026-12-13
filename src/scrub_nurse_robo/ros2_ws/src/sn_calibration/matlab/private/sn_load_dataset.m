function [session, records] = sn_load_dataset(root)
% 按唯一 sample_id 读取配对数据，并检查图像校验和；不按图片排序配对位姿。
root = char(root);
session = jsondecode(fileread(fullfile(root,'session.json')));
assert(session.schema_version == 1 && strcmp(session.units,'m'), 'Unsupported schema or length unit');
files = dir(fullfile(root,'samples','*','record.json'));
records = {};
ids = strings(0,1);
for i = 1:numel(files)
    [~,folderID] = fileparts(files(i).folder);
    if startsWith(folderID,'.'), continue; end
    r = jsondecode(fileread(fullfile(files(i).folder,files(i).name)));
    assert(strcmp(r.sample_id,folderID) && strcmp(r.session_id,session.session_id), 'Sample/session mismatch');
    assert(strcmp(r.image_file,'image.png'), 'Unexpected image filename');
    r.absolute_image = fullfile(files(i).folder,r.image_file);
    fid = fopen(r.absolute_image,'rb');
    assert(fid >= 0, 'Missing image: %s',r.absolute_image);
    bytes = fread(fid,Inf,'*uint8'); fclose(fid);
    md = java.security.MessageDigest.getInstance('SHA-256');
    md.update(typecast(bytes,'int8'));
    digest = typecast(md.digest(),'uint8');
    hash = lower(reshape(dec2hex(digest,2).',1,[]));
    assert(strcmpi(hash,r.image_sha256), 'Image checksum mismatch: %s',r.sample_id);
    ids(end+1,1) = string(r.sample_id); %#ok<AGROW>
    records{end+1,1} = r; %#ok<AGROW>
end
assert(numel(unique(ids)) == numel(ids), 'Duplicate sample_id');
end
