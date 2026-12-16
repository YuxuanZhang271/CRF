"""Assemble the updated Ubuntu sources without editing or importing the snapshot."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent


def prepare(root=HERE):
    destination = root / 'updated_ws'
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f'Preserve or relocate the existing workspace first: {destination}')
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', 'build', 'install', 'log', '.git')
    with TemporaryDirectory(dir=root) as temporary:
        workspace = Path(temporary) / 'workspace'
        for layer in ('ros2_ws', 'updates'):
            shutil.copytree(root / layer / 'src', workspace / 'src', dirs_exist_ok=True, ignore=ignore)
        for name in ('requirements-vision.txt', 'requirements-streaming.txt', 'requirements-rtmpose.txt'):
            shutil.copy2(root / 'ros2_ws' / name, workspace / name)
        models = root.parents[1] / 'models' / 'scrub-nurse'
        hand = workspace / 'src/sn_hand_detect/models'
        hand.mkdir(exist_ok=True)
        for name in ('hand_landmarker.task', 'rtmdet.onnx', 'rtmpose.onnx'):
            if (models / name).is_file():
                shutil.copy2(models / name, hand / name)
        workspace.rename(destination)
    return destination


if __name__ == '__main__':
    print(prepare())
