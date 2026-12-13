from setuptools import find_packages, setup
from pathlib import Path

package_name = 'sn_detection'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    package_data={
        'ultralytics': [
            str(path.relative_to('ultralytics'))
            for path in Path('ultralytics').rglob('*')
            if path.is_file()
            and path.suffix not in ('.py', '.pyc')
            and '__pycache__' not in path.parts
        ],
    },
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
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
            "grasp_pose_detect_node = sn_detection.grasp_pose_detect_node:main",
            "grasp_pose_send_node = sn_detection.grasp_pose_send_node:main",
            "grasp_pose_detect_node_multi = sn_detection.grasp_pose_detect_node_multi:main"
        ],
    },
)
