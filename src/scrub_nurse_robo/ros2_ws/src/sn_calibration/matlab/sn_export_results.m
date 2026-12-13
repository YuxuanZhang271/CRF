function exportDir = sn_export_results(root, intrinsicDir, handeyeDir)
% 自动调用现有离线导出器，生成 ROS YAML；不需要启动 ROS 或手动复制结果路径。
% ProcessBuilder 使用参数列表，目录中的空格/引号不会变成 shell 指令。
source = char(java.io.File([mfilename('fullpath') '.m']).getCanonicalPath());
packageRoot = fileparts(fileparts(source));
exportDir = fullfile(handeyeDir,'ros');
code = ['import sys; sys.path.insert(0,sys.argv[1]); ' ...
        'from sn_calibration.cli import export; export(*sys.argv[2:])'];
arguments = {'/usr/bin/python3','-c',code,packageRoot,char(root), ...
    fullfile(intrinsicDir,'intrinsics.json'),fullfile(handeyeDir,'handeye.json'),exportDir};
command = java.util.ArrayList();
for k=1:numel(arguments), command.add(java.lang.String(arguments{k})); end
builder = java.lang.ProcessBuilder(command);
builder.redirectErrorStream(true);
% MATLAB 的动态库搜索路径不应覆盖系统 Python 的运行库。
builder.environment().remove('LD_LIBRARY_PATH');
process = builder.start();
scanner = java.util.Scanner(process.getInputStream()).useDelimiter('\A');
output = '';
if scanner.hasNext(), output = char(scanner.next()); end
status = process.waitFor(); scanner.close();
assert(status==0,'ROS YAML export failed: %s',output);
fprintf('ROS YAML files: %s\n',exportDir);
end
