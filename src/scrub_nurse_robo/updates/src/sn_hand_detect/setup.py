import os
from glob import glob
from setuptools import find_packages, setup

package_name = 'sn_hand_detect'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'models'), glob('models/*.task') + glob('models/*.onnx')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='coco',
    maintainer_email='timyitianxian@gmail.com',
    description='TODO: Package description',
    license='TODO: License declaration',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={  # 使用字典配置参与当前参数或条件的计算
        'console_scripts': [  # 使用'console_scripts'参与当前参数或条件的计算
            "hand_pose_detect_node = sn_hand_detect.hand_pose_detect_node:main",  # 使用'hand_pose_detect_node = sn_hand_detect.hand_pose_detect_node:main'参与当前参数或条件的计算
            "hand_pose_send_node = sn_hand_detect.hand_pose_send_node:main",  # 使用'hand_pose_send_node = sn_hand_detect.hand_pose_send_node:main'参与当前参数或条件的计算
            "release_hand_detect_node = sn_hand_detect.release_hand_detect_node:main",  # 使用'release_hand_detect_node = sn_hand_detect.release_hand_detect_node:main'参与当前参数或条件的计算
        ],  # 结束参数填写，完成setup
    },  # 结束参数填写，完成setup
)
