from setuptools import find_packages, setup
from glob import glob  # 导入通配符查找工具，用于安装递送 YAML 配置

package_name = 'sn_control'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[  # 使用'share/ament_index/resource_index/packages'、'resource/'加package_name、'share/'加package_name、'package.xml'、等条件
        ('share/ament_index/resource_index/packages',  # 使用'share/ament_index/resource_index/packages'参与当前参数或条件的计算
            ['resource/' + package_name]),  # 使用'resource/'加package_name参与当前参数或条件的计算
        ('share/' + package_name, ['package.xml']),  # 使用'share/'加package_name、'package.xml'参与当前参数或条件的计算
        ('share/' + package_name + '/config', glob('config/*.yaml')),  # 使用'share/'加package_name加'/config'、glob参与当前参数或条件的计算
    ],  # 结束参数填写，完成setup
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='coco',
    maintainer_email='coco@todo.todo',
    description='TODO: Package description',
    license='TODO: License declaration',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={
        'console_scripts': [
            "sn_control_node = sn_control.sn_control_node:main",
            "sn_control_node_mag = sn_control.sn_control_node_mag:main"
        ],
    },
)
