from glob import glob
from setuptools import find_packages, setup

setup(
    name='sn_calibration', version='0.1.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/sn_calibration']),
        ('share/sn_calibration', ['package.xml', 'README.md', 'AUTOMATIC_CALIBRATION.md']),
        ('share/sn_calibration/config', glob('config/*.yaml')),
        ('share/sn_calibration/launch', glob('launch/*.launch.py')),
        ('share/sn_calibration/matlab', glob('matlab/*.m')),
        ('share/sn_calibration/matlab/private', glob('matlab/private/*.m')),
    ],
    install_requires=['setuptools'], zip_safe=True,
    maintainer='nanjun', maintainer_email='nanjun@example.com',
    description='UR5e RealSense calibration core and eye-in-hand workflow', license='Apache-2.0',
    entry_points={'console_scripts': [
        'capture = sn_calibration.capture_node:main',
        'auto_capture = sn_calibration.auto_capture_node:main',
        'dataset = sn_calibration.cli:main',
        'publish_result = sn_calibration.publish_result:main',
    ]},
)
