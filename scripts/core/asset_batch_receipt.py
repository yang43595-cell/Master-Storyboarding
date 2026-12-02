"""Collect exact candidate files for the user to inspect."""

import hashlib
import re
from pathlib import Path

from .manifest_store import project_path
from .io import read_json, sha256_file, sha256_json, write_bytes, write_json
from .media_types import MEDIA_EXTENSIONS
from .project_kickoff import REQUEST_PATH, load_project_request


DIRECT_REQUESTS = Path('00_项目管理/执行上下文/直做图片请求')
DIRECT_RECEIPTS = Path('00_项目管理/执行上下文/直做图片回执')
DIRECT_REQUEST_SOURCES = DIRECT_REQUESTS.with_name('直做图片请求_源')
VIEWS_BY_KIND = {
    '人物单图': 'front_full',
    '大头照': 'front_headshot',
    '服装三视图': '1x3_turnaround',
    '场景母图': 'wide_establishing',
    '道具母图': 'three_view',
}


def direct_receipt_path(binding, request_sha):
    return binding.get('receipt') or DIRECT_RECEIPTS / (request_sha + '.json')


def require_candidate_revision(previous, current):
    """An established candidate can keep its revision or advance within its numbered series."""
    if not previous or previous == current:
        return
    old = re.fullmatch(r"([vR])([0-9]+)", previous) if isinstance(previous, str) else None
    new = re.fullmatch(r"([vR])([0-9]+)", current) if isinstance(current, str) else None
    if not old or not new or old[1] != new[1] or int(new[2]) <= int(old[2]):
        raise ValueError("候选修订落后或无法与已登记版本比较")


def _identity(value):
    return (isinstance(value, str) and 0 < len(value) <= 160 and value == value.strip()
            and value.isprintable())


def _target(value):
    if not _identity(value) or value.count('@') != 1 or any(char in value for char in '/\\*?'):
        return False
    asset, output = value.split('@')
    return asset.startswith('AST-') and len(asset) > 4 and bool(output.strip())


def validate_asset_batch_targets(targets):
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 8
            or not all(_target(item) for item in targets) or len(set(targets)) != len(targets)):
        raise ValueError('资产 image_targets 须列 1–8 个不重复的准确 AST-ID@OUTPUT-ID')
    return list(targets)


def validate_asset_review_targets(targets):
    """The complete human review scope may span several execution batches."""
    if (not isinstance(targets, list) or not targets or not all(_target(item) for item in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError('整轮 asset_review_targets 须列全不重复的准确 AST-ID@OUTPUT-ID')
    return list(targets)


def _inside(project, raw):
    path = project_path(project, raw)
    if path == project or not path.is_relative_to(project):
        raise ValueError('资产回执或成图路径越出项目')
    return path


def stage_asset_candidates(project, narrative, requirements, candidates):
    """Register the staged candidates and return current direct batch receipts for the round.

    The caller holds the project lock through staging and building the shown snapshot.
    """
    if not isinstance(candidates, list) or not candidates or any(not isinstance(item, dict) for item in candidates):
        raise ValueError('candidates 须为非空对象数组')
    targets = validate_asset_review_targets([item.get('target') for item in candidates])
    active = {ast for ast, req in requirements.items() if req.get('image_decision') in ('需要制作', '复用现有素材')}
    if invalid := [target for target in targets if target.partition('@')[0] not in active]:
        raise ValueError('候选图须对应当前有效资产需求：' + '、'.join(invalid))

    request = load_project_request(project)
    previous_targets = request.get('asset_review_targets')
    kept = [t for t in validate_asset_review_targets(previous_targets)
            if t.partition('@')[0] in active] if previous_targets is not None else []
    request['asset_review_targets'] = list(dict.fromkeys(kept + targets))

    candidate_dir = _inside(project, '04_资产/候选/复用盘点')
    staged_rows = {}
    for item in candidates:
        target = item['target']
        src = project_path(project, item['src'])
        name = item.get('dst_name') or src.name
        if (not isinstance(name, str) or re.search(r'[\\/:*?"<>|]', name)
                or Path(name).suffix.lower() not in MEDIA_EXTENSIONS['image'] or not src.is_file()
                or not src.stat().st_size):
            raise ValueError('候选源图不存在或目标文件名无效：' + target)
        kind = str(item.get('kind') or '道具母图')
        revision = str(item.get('revision') or narrative['revision'])
        pixels = src.read_bytes()
        image_sha = hashlib.sha256(pixels).hexdigest()
        token = sha256_json([target, image_sha])[:12]
        prefix = re.sub(r'[\\/:*?"<>|]', '_', target)[:60]
        dst = _inside(project, candidate_dir / f'{prefix}__{token}__{name}')
        if not dst.is_file() or sha256_file(dst) != image_sha:
            write_bytes(dst, pixels)
        row = {
            'target': target,
            'candidate_id': str(item.get('candidate_id') or f'CAND-{token}-{revision}'),
            'candidate_revision': revision,
            'path': dst.relative_to(project).as_posix(),
            'sha256': image_sha,
            'output_kind': kind,
            'purpose': str(item.get('purpose') or f'{target} 正式候选图'),
            'view': str(item.get('view') or VIEWS_BY_KIND.get(kind, 'front_full')),
            'state': str(item.get('state') or 'default'),
        }
        if item.get('final_output_id'):
            row['final_output_id'] = str(item['final_output_id'])
        for field in ('limitations', 'accepted_deviation', 'blocking_issue'):
            if field in item:
                row[field] = item[field]
        staged_rows[target] = row

    receipts = []
    round_targets = set(request['asset_review_targets'])
    for index in sorted((project / DIRECT_REQUESTS).glob('*.json')):
        binding = read_json(_inside(project, index))
        if (binding.get('skill'), binding.get('request_sha256'), binding.get('narrative_id'),
                binding.get('narrative_sha256')) != (
                'asset-image-assistant', index.stem, narrative['artifact_id'], narrative['checksum']):
            continue
        receipt = _inside(project, direct_receipt_path(binding, index.stem))
        batch_targets = validate_asset_batch_targets(binding['targets'])
        if not round_targets.intersection(batch_targets):
            continue
        frozen_request = _inside(project, binding['request'])
        if not frozen_request.is_file() or sha256_file(frozen_request) != index.stem:
            continue  # Older numbered staging paths may have been overwritten.
        affected = staged_rows.keys() & set(batch_targets)
        document = read_json(receipt) if receipt.is_file() else {'request_sha256': index.stem, 'items': []}
        if document.get('request_sha256') != index.stem or document.get('context_id'):
            continue
        if affected:
            updated = [row for row in document['items'] if row['target'] not in affected]
            updated.extend(staged_rows.pop(target) for target in batch_targets if target in affected)
            write_json(receipt, {**document, 'items': updated})
        if receipt.is_file():
            receipts.append(receipt)

    rows = list(staged_rows.values())
    for start in range(0, len(rows), 8):
        chunk = rows[start:start + 8]
        batch_targets = [row['target'] for row in chunk]
        kinds = {row['target']: row['output_kind'] for row in chunk}
        source_request = {
            'schema_version': '1.0', 'project_name': project.name, 'stage': 'asset-image-assistant',
            'objective': '资产候选批次', 'narrative_id': narrative['artifact_id'],
            'image_targets': batch_targets, 'image_output_kinds': kinds,
            'asset_method_scopes': {'style': False, 'character': True, 'body': False, 'scene': True, 'object': True},
        }
        request_path = DIRECT_REQUEST_SOURCES / (sha256_json(source_request) + '.json')
        absolute_request = _inside(project, request_path)
        write_json(absolute_request, source_request)
        request_sha = sha256_file(absolute_request)
        receipt = DIRECT_RECEIPTS / (request_sha + '.json')
        absolute_receipt = _inside(project, receipt)
        write_json(absolute_receipt, {
            'schema_version': '1.0', 'request_sha256': request_sha,
            'batch_id': f'asset-batch-{request_sha[:12]}', 'executor': 'asset-image-assistant', 'items': chunk,
        })
        write_json(_inside(project, DIRECT_REQUESTS / (request_sha + '.json')), {
            'skill': 'asset-image-assistant', 'request': request_path.as_posix(), 'request_sha256': request_sha,
            'narrative_id': narrative['artifact_id'], 'narrative_sha256': narrative['checksum'],
            'targets': batch_targets, 'image_output_kinds': kinds, 'receipt': receipt.as_posix(),
            'requirement_sha256': {ast: sha256_json(requirements[ast])
                                   for ast in {target.partition('@')[0] for target in batch_targets}},
        })
        receipts.append(absolute_receipt)
    write_json(_inside(project, REQUEST_PATH), request)
    return receipts


def _field(row, current, historical):
    values = [row[key] for key in (current, historical) if row.get(key) is not None]
    return values[0] if values and all(value == values[0] for value in values) else None


def _pending(target, issue):
    return {'target': target, 'status': 'pending', 'issue': issue}


def _compact_issue(value, fallback='实看未通过，见原回执'):
    if not _identity(value) or any(char in value for char in '/\\<>`{}'):
        return fallback
    return value


def _candidate_row(project, target, row):
    problem = row.get('blocking_issue')
    if row.get('status') == 'blocked' and not _field(row, 'path', 'output_path'):
        return {'target': target, 'status': 'blocked', 'issue': _compact_issue(problem, '等待候选图片')}
    candidate = row.get('candidate_id')
    if not _identity(candidate):
        return _pending(target, '缺少候选版本')
    checked = {'target': target, 'candidate_id': candidate}
    if problem:
        checked['issue'] = _compact_issue(problem, '见候选记录')
    path, fingerprint = _field(row, 'path', 'output_path'), row.get('sha256')
    if (not isinstance(path, str) or not path.strip() or not isinstance(fingerprint, str)
            or not re.fullmatch(r'[A-Fa-f0-9]{64}', fingerprint)):
        return _pending(target, '候选记录缺准确图片路径或 SHA-256')
    try:
        local = _inside(project, path)
        if (local.suffix.lower() not in MEDIA_EXTENSIONS['image'] or not local.is_file()
                or not local.stat().st_size or sha256_file(local) != fingerprint.lower()):
            return _pending(target, '图片缺失、格式不受支持或文件 SHA-256 已改变')
    except (OSError, RuntimeError, ValueError):
        return _pending(target, '图片路径无法按当前项目核验')
    return {**checked, 'status': 'ready_for_review', 'path': str(local), 'sha256': fingerprint.lower()}


def _target_result(project, target, rows):
    matches = [row for row in rows if row.get('target') == target]
    if len(matches) != 1:
        return _pending(target, '请为当前输出指定一份准确候选')
    return _candidate_row(project, target, matches[0])


def summarize_asset_batch_receipt(project: Path, receipt_path: Path, targets: list[str], *, binding=None, document=None) -> dict:
    """Read only exact project-bound AST outputs, without turning self-check into approval."""
    targets = validate_asset_batch_targets(targets)
    project = project.resolve()
    receipt = _inside(project, receipt_path)
    if receipt.suffix.lower() != '.json':
        raise ValueError('资产候选记录须指定项目内的 JSON 文件')
    issue = None
    try:
        if document is None:
            document = read_json(receipt)
    except FileNotFoundError:
        issue = '候选记录尚未落盘'
    except (OSError, ValueError):
        issue = '候选记录尚不可读'
    if issue is None:
        rows = document.get('items') if isinstance(document, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            issue = '回执没有可识别的候选记录'
        elif binding is not None and any(document.get(key) != binding[key]
                                         for key in ('context_id', 'request_sha256')):
            issue = '候选记录与本批当前请求不符，待执行者交回当前结果'
    if issue:
        return {'receipt_path': str(receipt), 'status': 'pending', 'complete': False,
                'items': [{'target': item, 'status': 'pending'} for item in targets], 'issue': issue}

    items = [_target_result(project, item, rows) for item in targets]
    statuses = {item['status'] for item in items}
    status = 'pending' if 'pending' in statuses else 'blocked' if 'blocked' in statuses else 'ready_for_review'
    return {'receipt_path': str(receipt), 'status': status, 'complete': status == 'ready_for_review', 'items': items}
