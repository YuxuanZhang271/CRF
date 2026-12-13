function v = sn_rotvec(R)
% 用 MATLAB 基础数值函数获得最短旋转向量，不需要机器人正运动学模型。
cosTheta = max(-1,min(1,(trace(R)-1)/2));
theta = acos(cosTheta);
if theta < 1e-8
    v = [R(3,2)-R(2,3),R(1,3)-R(3,1),R(2,1)-R(1,2)]/2;
elseif pi-theta < 1e-5
    [V,D] = eig(R); [~,idx] = min(abs(diag(D)-1));
    axis = real(V(:,idx)); axis = axis/norm(axis); v = (theta*axis).';
else
    v = theta/(2*sin(theta))*[R(3,2)-R(2,3),R(1,3)-R(3,1),R(2,1)-R(1,2)];
end
end
