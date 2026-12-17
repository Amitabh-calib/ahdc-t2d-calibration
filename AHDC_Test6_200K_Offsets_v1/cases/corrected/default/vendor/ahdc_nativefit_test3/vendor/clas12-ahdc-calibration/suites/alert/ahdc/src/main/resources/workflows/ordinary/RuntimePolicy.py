"""Bind each iterative JVM to either the unmodified or verified corrected runtime.

This changes classpath selection and receipts only. The existing fitting macro,
reconstruction driver, native parameterization, cuts and validity rules stay
identical between arms. No class is patched by this module.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path


POLICY_SCHEMA = 'AHDC_TEST6_ITERATIVE_RUNTIME_V1'
SETUP_SCHEMA = 'AHDC_TEST6_200K_SETUP_V1'


def _need(ok, message):
    if not ok:
        raise RuntimeError(message)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _policy(directory):
    directory = Path(directory)
    path = directory / 'Execution_Policy.json'
    _need(path.is_file() and not path.is_symlink(), 'Missing iterative execution policy')
    policy = json.loads(path.read_bytes())
    _need(policy.get('schema') == POLICY_SCHEMA and policy.get('arm') in ('Native', 'Corrected'),
          'Unknown iterative execution policy')
    return policy


def _setup(policy):
    path = Path(policy['setup_receipt'])
    _need(path.is_file() and not path.is_symlink(), 'Missing verified shared Test6 setup')
    content = path.read_bytes()
    data = json.loads(content)
    _need(data.get('schema') == SETUP_SCHEMA and data.get('status') == 'SETUP_VERIFIED'
          and data.get('records') == 200000 and data.get('duplicates_in_prefix') == 0,
          'Shared Test6 setup did not pass')
    _need(policy['case_version'] in data.get('case_manifests', {}),
          'Execution policy belongs to an unknown Test6 case')
    digest = hashlib.sha256(content).hexdigest()
    expected = policy.get('setup_receipt_sha256')
    if expected is not None:
        _need(digest == expected, 'Shared Test6 setup changed after the workflow was frozen')
    return data, digest


def bind_execution_policy(directory):
    """Called only while a new workflow copy is being prepared, before its seal."""
    directory = Path(directory)
    policy = _policy(directory)
    _need(policy.get('setup_receipt_sha256') is None, 'Workflow execution policy is already bound')
    data, digest = _setup(policy)
    policy['setup_receipt_sha256'] = digest
    policy['case_manifest_sha256'] = data['case_manifests'][policy['case_version']]
    policy['overlay_receipt_sha256'] = data['overlay_receipt_sha256'] if policy['arm'] == 'Corrected' else None
    policy['overlay_receipt'] = data['overlay_receipt'] if policy['arm'] == 'Corrected' else None
    (directory / 'Execution_Policy.json').write_text(json.dumps(policy, indent=2) + '\n')
    (directory / 'Bound_Setup.json').write_bytes(Path(policy['setup_receipt']).read_bytes())
    _need(_sha(directory / 'Bound_Setup.json') == digest, 'Copied shared setup receipt differs')


def verified_setup(directory):
    directory = Path(directory)
    policy = _policy(directory)
    _need(isinstance(policy.get('setup_receipt_sha256'), str),
          'The iterative workflow has not been bound to the verified shared setup')
    data, digest = _setup(policy)
    _need(_sha(directory / 'Bound_Setup.json') == digest,
          'Frozen workflow setup evidence differs')
    _need(policy['case_manifest_sha256'] == data['case_manifests'][policy['case_version']],
          'Frozen case identity differs from the shared setup')
    return policy, data


def classpath(directory, native_classpath, runtime, java):
    """Verify on every JVM launch; only Corrected receives a class directory."""
    directory = Path(directory)
    policy, setup = verified_setup(directory)
    _need(isinstance(native_classpath, str) and native_classpath, 'Missing native classpath')
    if policy['arm'] == 'Native':
        _need(policy.get('overlay_receipt') is None and policy.get('overlay_receipt_sha256') is None,
              'The Native arm must not contain a correction overlay')
        return native_classpath
    _need(policy['overlay_receipt'] == setup['overlay_receipt'] and
          policy['overlay_receipt_sha256'] == setup['overlay_receipt_sha256'],
          'Frozen correction binding differs from the setup')
    helper = _load_module(directory / 'correction_overlay.py', 'test6_overlay_launch_guard')
    receipt = helper.validate_overlay_receipt(
        policy['overlay_receipt'], policy['overlay_receipt_sha256'],
        expected_runtime=runtime, expected_java=java)
    return str(Path(receipt['classes_directory']).resolve()) + os.pathsep + native_classpath


def groovy_stage_arguments(directory, script, arguments, runtime, java):
    """Each actual stage JVM also checks its loaded native/corrected classes.

    A Python classpath guard alone cannot prove where a JVM loaded a class.
    The neutral Groovy wrapper checks the pinned spec before evaluating the
    unmodified fitting, counting or reconstruction script in that same JVM.
    """
    directory = Path(directory)
    policy, setup = verified_setup(directory)
    helper = _load_module(directory / 'correction_overlay.py', 'test6_stage_origin_guard')
    receipt = helper.validate_overlay_receipt(
        setup['overlay_receipt'], setup['overlay_receipt_sha256'],
        expected_runtime=runtime, expected_java=java)
    spec_name = 'native_class_spec' if policy['arm'] == 'Native' else 'corrected_class_spec'
    spec = Path(receipt[spec_name])
    relative = str(spec.resolve().relative_to(Path(setup['overlay_receipt']).resolve().parent))
    digest = receipt['evidence_sha256'][relative]
    wrapper = directory / 'CheckedGroovyStage.groovy'
    _need(wrapper.is_file() and not wrapper.is_symlink(), 'Missing actual-stage class-origin check')
    return [str(wrapper), str(spec), digest, str(script)] + [str(value) for value in arguments]


def frozen_fallback_cutoff(directory):
    """Same unmodified fresh-clone lookup cutoff for both supplied T0 tables."""
    _, data = verified_setup(directory)
    from datetime import datetime
    value = data['fixed_fallback_cutoff']
    datetime.strptime(value, '%m/%d/%Y-%H:%M:%S')
    return value
