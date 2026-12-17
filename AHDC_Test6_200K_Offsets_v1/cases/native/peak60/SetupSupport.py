"""Read-only binding of a case to the common, freshly verified Test6 input."""
import hashlib
import json
from pathlib import Path


SCHEMA = 'AHDC_TEST6_200K_SETUP_V1'


def _need(ok, message):
    if not ok:
        raise RuntimeError(message)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _stat(path):
    value = Path(path).stat()
    return {'bytes': value.st_size, 'mtime_ns': value.st_mtime_ns,
            'ctime_ns': value.st_ctime_ns, 'device': value.st_dev, 'inode': value.st_ino}


def require_setup(configuration, case_directory):
    """A direct case launch cannot bypass the new source/duplicate audit."""
    q = configuration
    path = Path(q['setup_receipt'])
    _need(path.is_file() and not path.is_symlink(),
          'Test6 shared setup has not passed. Start through the top-level run.py; missing ' + str(path))
    content = path.read_bytes()
    data = json.loads(content)
    _need(data.get('schema') == SCHEMA and data.get('status') == 'SETUP_VERIFIED',
          'Test6 setup receipt is not verified')
    source = Path(q['input_hipo'])
    _need(data.get('records') == q['records'] == 200000 and
          Path(data.get('input_path', '')).resolve() == source.resolve(),
          'Test6 setup refers to a different input or event prefix')
    _need(data.get('input_stat') == _stat(source),
          'The HIPO changed after the fresh Test6 input/duplicate audit')
    for key in ('input_sha256', 'prefix_sha256', 'prefix_payload_sha256'):
        value = data.get(key)
        _need(isinstance(value, str) and len(value) == 64 and
              all(c in '0123456789abcdef' for c in value),
              'Missing or malformed Test6 input identity: ' + key)
    manifest_sha = _sha(Path(case_directory) / 'CHECKSUMS.json')
    _need(data.get('case_manifests', {}).get(q['name']) == manifest_sha,
          'This case package differs from the shared setup that passed')
    _need(data.get('duplicates_in_prefix') == 0,
          'The selected first 200K input events have not passed the duplicate check')
    from datetime import datetime
    datetime.strptime(data['fixed_fallback_cutoff'], '%m/%d/%Y-%H:%M:%S')
    return {'setup_receipt': str(path.resolve()),
            'setup_receipt_sha256': hashlib.sha256(content).hexdigest(),
            'input_sha256': data['input_sha256'],
            'prefix_sha256': data['prefix_sha256'],
            'prefix_payload_sha256': data['prefix_payload_sha256'],
            'case_manifest_sha256': manifest_sha,
            'execution_arm': q['execution_arm'],
            'fixed_fallback_cutoff': data['fixed_fallback_cutoff']}
