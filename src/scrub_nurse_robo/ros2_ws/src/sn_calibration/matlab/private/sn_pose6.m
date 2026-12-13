function T = sn_pose6(pose)
% UR [x y z rx ry rz]，旋转向量使用 Rodrigues 公式，平移为米。
p = double(pose(:)); assert(numel(p)==6 && all(isfinite(p)));
v = p(4:6); theta = norm(v);
K = [0 -v(3) v(2); v(3) 0 -v(1); -v(2) v(1) 0];
if theta < 1e-8
    R = eye(3)+K+0.5*K*K;
else
    R = eye(3)+sin(theta)/theta*K+(1-cos(theta))/theta^2*K*K;
end
T = [R p(1:3);0 0 0 1];
end
