"""Record actual canvas draft identities and reuse the existing formal readback evidence."""
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .io import file_lock, read_json, sha256_json, write_json
from .manifest_store import load_manifest
from .redframe_workspace import DEFAULT_CANVAS_FILE, validated_canvas_file

DELIVERY_RECEIPT = Path('06_视频/画布交付回执.json')
_READBACK_FILES = ('frozen', 'observed', 'formal_readback')
_EVIDENCE_ERRORS = (ValueError, KeyError, OSError, TypeError, AttributeError, RuntimeError)


def _project_path(project, relative):
    path = (project / relative).resolve()
    if not path.is_relative_to(project):
        raise ValueError('画布交付回执与回读文件须在项目内')
    return path


def draft_delivery_lock(project):
    """Serialize canvas draft attempts and explicit recovery without locking other stages."""
    return file_lock(_project_path(project, DELIVERY_RECEIPT.with_suffix('.lock')))


def load_draft_receipt(project):
    path = _project_path(project, DELIVERY_RECEIPT)
    try:
        data = read_json(path)
    except FileNotFoundError:
        return {'draft_receipts': {}}
    if not isinstance(data, dict) or not isinstance(data.get('draft_receipts', {}), dict):
        raise ValueError(f'画布交付回执结构无效：{path}')
    data.setdefault('draft_receipts', {})
    for key, row in data['draft_receipts'].items():
        if (not isinstance(row, dict) or not isinstance(row.get('binding'), dict)
                or key != sha256_json(row['binding']) or row.get('phase') not in
                {'creation_unknown', 'node_observed', 'readback_complete'}
                or (row['phase'] == 'creation_unknown') == _native_node_id(row.get('node_id'))):
            raise ValueError(f'画布草稿回执无法核对：{path}')
    return data


def _native_node_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value))


def plan_bindings(project, plan):
    entries = {item['artifact_id']: item for item in load_manifest(project)['artifacts']}
    source, = [ref for ref in plan['source_artifacts']
               if entries[ref['artifact_id']].get('logical_id') == 'video.prompt']
    return {row['source_segment_id']: _binding(plan, source, row['source_segment_id'])
            for row in plan['drafts']}


def _binding(canvas, source, segment):
    return {'target_url': urlunsplit(urlsplit(canvas['target_url'])), 'target_project_id': canvas.get('target_project_id'),
            'canvas_file': validated_canvas_file(canvas.get('canvas_file')),
            'source': {'artifact_id': source['artifact_id'], 'revision': source['revision'],
                       'sha256': source.get('sha256', source.get('checksum'))},
            'segment_id': segment}


def _legacy_binding_key(binding):
    return sha256_json({key: value for key, value in binding.items() if key != 'canvas_file'})


def draft_record(receipt, binding):
    records = receipt['draft_receipts']
    current = records.get(sha256_json(binding))
    if binding['canvas_file'] == DEFAULT_CANVAS_FILE:
        legacy = records.get(_legacy_binding_key(binding))
        if current is not None and legacy is not None and current != {**legacy, 'binding': binding}:
            raise ValueError(f"{binding['segment_id']} 有冲突的历史和现行草稿记录")
        if current is None:
            return legacy
    return current


def _set_draft_record(receipt, binding, record):
    records = receipt['draft_receipts']
    if binding['canvas_file'] == DEFAULT_CANVAS_FILE:
        records.pop(_legacy_binding_key(binding), None)
    if record is not None:
        records[sha256_json(binding)] = record
    else:
        records.pop(sha256_json(binding), None)


def _check_node_binding(receipt, binding, node_id):
    if node_id is None:
        return
    if not _native_node_id(node_id):
        raise ValueError('须提供准确的原生草稿节点 ID')
    if any(item.get('node_id') == node_id and item['binding']['segment_id'] != binding['segment_id']
           and all(item['binding'][field] == binding[field] for field in
                   ('target_url', 'target_project_id', 'source'))
           and validated_canvas_file(item['binding'].get('canvas_file')) == binding['canvas_file']
           for item in receipt['draft_receipts'].values()):
        raise ValueError(f'{node_id} 已绑定同版稿的另一生成段')


def update_draft_record(project, receipt, binding, **evidence):
    """Caller holds the draft lock. Existing original nodes cannot be rebound."""
    prior = draft_record(receipt, binding) or {}
    node_id = evidence.get('node_id', prior.get('node_id'))
    if prior.get('node_id') and prior['node_id'] != node_id:
        raise ValueError(f"{binding['segment_id']} 已绑定原草稿节点 {prior['node_id']}")
    _check_node_binding(receipt, binding, node_id)
    row = {**prior, **evidence, 'binding': binding}
    _set_draft_record(receipt, binding, row)
    write_json(_project_path(project, DELIVERY_RECEIPT), receipt)
    return row


def clear_unobserved_draft(project, receipt, binding):
    """The caller has confirmed absence in the original workspace after refresh."""
    record = draft_record(receipt, binding)
    if not record or record['phase'] != 'creation_unknown':
        raise ValueError('只有未获节点 ID 的创建记录可以核对缺失后释放')
    _set_draft_record(receipt, binding, None)
    write_json(_project_path(project, DELIVERY_RECEIPT), receipt)



def store_creation_plan(project, plan, plan_sha256):
    relative = DELIVERY_RECEIPT.parent / '草稿回读' / '写前计划' / f'{plan_sha256}.json'
    write_json(_project_path(project, relative), plan)
    return relative.as_posix()

def readback_bundle(project, directory):
    directory = _project_path(project, directory)
    return {name: read_json(_project_path(project, directory / f'{name}.json'))
            for name in _READBACK_FILES}


def _compare_readback(project, bundle):
    from .canvas_readback import compare, compare_creative_readback

    frozen, observed, report = (bundle[name] for name in _READBACK_FILES)
    if (report.get('ok') is not True or report.get('native_refresh_binding') != 'selected_fields_match'
            or not frozen.get('revision') or report.get('revision') != frozen['revision']
            or report.get('frozen_sha256') != observed.get('frozen_sha256')):
        return False
    if frozen.get('mode') == 'creative_linked_v2':
        return False  # This version wrote the same observed rows to both documents.
    if frozen.get('mode') == 'creative_linked_v3':
        current = compare_creative_readback(frozen, observed)
        return (current['ok'] and report.get('frozen_sha256') == current['frozen_sha256']
                and report.get('observed_sha256') == current['observed_sha256'])
    try:
        current = compare(frozen, observed, project, formal_delivery=True)
    except OverflowError:
        return False
    return (current['ok'] and report.get('frozen_sha256') == current['frozen_sha256']
            and report.get('observed_sha256') == current['observed_sha256'])


def _matches_bundle(frozen, binding):
    expected = binding['source']
    return ('preview_authorization' not in frozen
            and urlunsplit(urlsplit(frozen.get('target_url', ''))) == binding['target_url']
            and frozen.get('target_project_id') == binding['target_project_id']
            and validated_canvas_file(frozen.get('canvas_file')) == binding['canvas_file']
            and any(ref.get('artifact_id') == expected['artifact_id']
                    and ref.get('revision') == expected['revision']
                    and ref.get('sha256', ref.get('checksum')) == expected['sha256']
                    for ref in frozen.get('source_artifacts', [])))


def _observed_rows(frozen, observed, binding):
    if (not _matches_bundle(frozen, binding) or observed.get('phase') != 'after_refresh'
            or urlunsplit(urlsplit(observed.get('target_url', ''))) != binding['target_url']
            or validated_canvas_file(observed.get('canvas_file')) != binding['canvas_file']
            or any(frozen.get(key) != observed.get(key) for key in ('target_project_id', 'revision'))):
        return {}
    observed_ids = {row.get('node_id') for row in observed['drafts']}
    return {row['source_segment_id']: row['node_id'] for row in frozen['drafts']
            if row.get('node_id') in observed_ids and _native_node_id(row['node_id'])}


def publish_draft_readback(project, plan, result, *, directory=None, receipt=None):
    """Publish checked actual IDs and immutable evidence to the existing delivery receipt."""
    if receipt is None:
        receipt = load_draft_receipt(project)
    bindings = plan_bindings(project, plan)
    by_segment = {row['source_segment_id']: row['node_id'] for row in result['frozen']['drafts']}
    if directory is None:
        directory = DELIVERY_RECEIPT.parent / '草稿回读' / sha256_json([result[name] for name in _READBACK_FILES])
    for segment, binding in bindings.items():
        if prior := draft_record(receipt, binding):
            if prior.get('node_id') not in (None, by_segment[segment]):
                raise ValueError(f"{segment} 已绑定原草稿节点 {prior['node_id']}")
            if prior['phase'] == 'creation_unknown':
                raise ValueError(f'{segment} 创建结果未知，先按实采节点解决原记录再收口')
        _check_node_binding(receipt, binding, by_segment[segment])
    for name in _READBACK_FILES:
        write_json(_project_path(project, directory / f'{name}.json'), result[name])
    plan_sha256 = sha256_json(plan)
    for segment, binding in bindings.items():
        _set_draft_record(receipt, binding, {'binding': binding, 'node_id': by_segment[segment],
                                           'phase': 'readback_complete', 'plan_sha256': plan_sha256,
                                           'readback_path': directory.as_posix()})
    write_json(_project_path(project, DELIVERY_RECEIPT), receipt)
    return directory.as_posix()


def read_draft_delivery(project, canvas, entry, segment_ids):
    """Return complete/resume/unknown for exact source segments; absent means unstarted."""
    project = Path(project).resolve()
    if not canvas or not canvas.get('target_url'):
        return {}
    receipt = load_draft_receipt(project)
    bindings = {segment: _binding(canvas, entry, segment) for segment in segment_ids}
    result, verified = {}, {}
    for segment, binding in bindings.items():
        if not (row := draft_record(receipt, binding)):
            continue
        status = {'status': 'unknown', 'receipt_path': DELIVERY_RECEIPT.as_posix(),
                  'reason': '创建结果未知，先在原画布核对创建前后节点'}
        if plan_path := row.get('plan_path'):
            status['plan_path'] = plan_path
        if node_id := row.get('node_id'):
            status.update(status='resume', node_id=node_id, reason='续用原节点并补齐正式回读')
        if row['phase'] == 'readback_complete':
            path = row.get('readback_path')
            if not isinstance(path, str):
                raise ValueError(f'{segment} 缺准确正式回读路径')
            if path not in verified:
                try:
                    bundle = readback_bundle(project, path)
                    checked = _compare_readback(project, bundle)
                    verified[path] = bundle if checked else None
                except _EVIDENCE_ERRORS:
                    verified[path] = None
            if bundle := verified[path]:
                if _observed_rows(bundle['frozen'], bundle['observed'], binding).get(segment) == node_id:
                    status.update(status='complete', readback_path=path)
                    status.pop('reason', None)
        result[segment] = status

    _read_legacy_creative_attempts(receipt, bindings, result)
    # Older executors saved named triples without registration. Use exact scope only.
    missing = set(bindings) - result.keys()
    if not missing:
        return result
    root = _project_path(project, DELIVERY_RECEIPT.parent)
    if not root.is_dir():
        return result
    candidates = {}
    exact_scope = bindings[next(iter(missing))]
    for frozen_path in sorted(root.rglob('frozen.json')):
        if not frozen_path.resolve().is_relative_to(project):
            continue
        try:
            frozen = read_json(frozen_path)
            observed = read_json(_project_path(project, frozen_path.with_name('observed.json')))
            matched = _observed_rows(frozen, observed, exact_scope)
            present = missing & matched.keys()
            if not present:
                continue
            path = frozen_path.parent.relative_to(project).as_posix()
            try:
                report = read_json(_project_path(project, frozen_path.with_name('formal_readback.json')))
                complete = _compare_readback(project, {'frozen': frozen, 'observed': observed, 'formal_readback': report})
            except _EVIDENCE_ERRORS:
                complete = False
            for segment in present:
                status = {'status': 'complete' if complete else 'resume', 'node_id': matched[segment],
                          'receipt_path': path}
                if complete:
                    status['readback_path'] = path
                else:
                    status['reason'] = '已有草稿节点，须补齐正式回读'
                candidates.setdefault(segment, {}).setdefault(matched[segment], status)
                if complete:
                    candidates[segment][matched[segment]] = status
        except _EVIDENCE_ERRORS:
            continue
    for segment, by_node in candidates.items():
        if len(by_node) == 1:
            result[segment] = next(iter(by_node.values()))
        else:
            result[segment] = {'status': 'unknown', 'receipt_path': DELIVERY_RECEIPT.as_posix(),
                               'reason': '同一来源段存在多个原草稿节点，须核对原画布'}
    return result


def _read_legacy_creative_attempts(receipt, bindings, result):
    """Expose legacy native node attempts before retrying any creation."""
    for segment, binding in bindings.items():
        if segment in result or any(receipt.get(key) != binding[key] for key in ('target_url', 'target_project_id')):
            continue
        if validated_canvas_file(receipt.get('canvas_file')) != binding['canvas_file']:
            continue
        source = binding['source']
        if not isinstance(source['sha256'], str):
            continue
        state = receipt.get(f"creative_{source['revision']}_{source['sha256'][:8]}", {})
        if (not isinstance(state, dict) or any(state.get(key) != source[key] for key in ('artifact_id', 'revision'))
                or state.get('prompt_sha256') != source['sha256']):
            continue
        marker = state.get('creating', {})
        pending = (marker.get('field'), marker.get('key')) == ('nodes', segment)
        node_id = marker.get('observed_id') if pending else state.get('nodes', {}).get(segment)
        if pending and not _native_node_id(node_id):
            reason = '旧原创草稿创建结果待核，使用 resolve-creation 核对原节点'
            result[segment] = {'status': 'unknown', 'reason': reason, 'receipt_path': DELIVERY_RECEIPT.as_posix()}
        elif _native_node_id(node_id):
            result[segment] = {'status': 'resume', 'node_id': node_id, 'receipt_path': DELIVERY_RECEIPT.as_posix(),
                               'reason': '沿用原原创草稿并补齐正式回读'}
