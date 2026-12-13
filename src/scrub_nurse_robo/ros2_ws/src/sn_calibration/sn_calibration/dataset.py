"""每个样本一次提交图像和位姿；原始记录只增不改。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid
from datetime import datetime, timezone

import cv2

GROUPS = ('intrinsics', 'intrinsics_check', 'handeye', 'validation')


def write_json(path, data):
    text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
    Path(path).write_text(text + '\n', encoding='utf-8')


class Dataset:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.samples = self.root / 'samples'
        self.samples.mkdir(parents=True, exist_ok=True)

    def freeze(self, session):
        target = self.root / 'session.json'
        if target.exists():
            if json.loads(target.read_text(encoding='utf-8')) != session:
                raise ValueError('Frozen session changed; start a new dataset')
        else:
            write_json(target, session)

    def save(self, group, image, record):
        if group not in GROUPS:
            raise ValueError('Unknown group')
        sample_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ_') + uuid.uuid4().hex[:8]
        temporary = self.samples / ('.' + sample_id)
        final = self.samples / sample_id
        temporary.mkdir()
        try:
            if not cv2.imwrite(str(temporary / 'image.png'), image):
                raise OSError('PNG save failed')
            record = dict(record, sample_id=sample_id, group=group, valid=True,
                          exclusion_reason='', image_file='image.png',
                          image_sha256=hashlib.sha256((temporary / 'image.png').read_bytes()).hexdigest())
            write_json(temporary / 'record.json', record)
            os.rename(temporary, final)  # 同一文件系统内，图像和记录一起出现
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return final


def load_records(root):
    root = Path(root).expanduser().resolve()
    records = []
    for path in sorted((root / 'samples').glob('*/record.json')):
        if path.parent.name.startswith('.'):
            continue  # 未提交的临时目录不属于正式样本
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['sample_id'] != path.parent.name or record['group'] not in GROUPS:
            raise ValueError('Sample identity/group mismatch: ' + str(path))
        if record['image_file'] != 'image.png':
            raise ValueError('Unexpected image path')
        image = path.parent / record['image_file']
        if hashlib.sha256(image.read_bytes()).hexdigest() != record['image_sha256']:
            raise ValueError('Image hash mismatch: ' + str(image))
        records.append((path, record))
    return records
