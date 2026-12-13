from glob import glob
from setuptools import find_packages, setup

setup(
    name='sn_calibration_eye_to_hand', version='0.1.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/sn_calibration_eye_to_hand']),
        ('share/sn_calibration_eye_to_hand', ['package.xml', 'README.md', 'AUTOMATIC_CALIBRATION.md']),
        ('share/sn_calibration_eye_to_hand/config', glob('config/*.yaml')),
        ('share/sn_calibration_eye_to_hand/launch', glob('launch/*.launch.py')),
    ],
    install_requires=['setuptools'], zip_safe=True,
    maintainer='nanjun', maintainer_email='nanjun@example.com',
    description='UR5e RealSense eye-to-hand calibration', license='Apache-2.0',
    entry_points={'console_scripts': [
        'capture = sn_calibration_eye_to_hand.capture:main',
        'auto_capture = sn_calibration_eye_to_hand.auto_capture:main',
        'dataset = sn_calibration.cli:main',
        'publish_result = sn_calibration.publish_result:main',
    ]},
)
