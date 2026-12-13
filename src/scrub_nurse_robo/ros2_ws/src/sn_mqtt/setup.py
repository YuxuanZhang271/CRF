from setuptools import find_packages, setup

setup(
    name='sn_mqtt',
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/sn_mqtt']),
        ('share/sn_mqtt', ['package.xml', 'README.md']),
    ],
    install_requires=['setuptools', 'paho-mqtt>=1.5.1,<3'],
    entry_points={'console_scripts': ['mqtt_bridge = sn_mqtt.mqtt_bridge:main']},
)
