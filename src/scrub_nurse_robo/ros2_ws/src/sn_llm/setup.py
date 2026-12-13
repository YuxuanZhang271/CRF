from setuptools import find_packages, setup

package_name = 'sn_llm'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools',"ollama","pydantic"],
    zip_safe=True,
    maintainer='coco',
    maintainer_email='1368781241@qq.com',
    description='TODO: Package description',
    license='TODO: License declaration',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={
        'console_scripts': [
            "ollama_command_node=sn_llm.ollama_command_node:main"
        ],
    },
)
