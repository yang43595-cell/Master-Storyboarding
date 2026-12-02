"""Audit a registered Redframe canvas, or inspect, submit once and query a reviewed node."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.draft_delivery import _observed_rows, draft_delivery_lock, load_draft_receipt, readback_bundle
from scripts.core.io import read_json, sha256_json, write_json
from scripts.core.manifest_store import current_artifacts, load_manifest, project_path
from scripts.core.media_types import MEDIA_EXTENSIONS
from scripts.core.native_references import redframe_reference_labels, redframe_source_prompt
from scripts.core.project_kickoff import canvas_file_kwargs, canvas_target_identity, load_kickoff
from scripts.core.prompt_body import submitted_prompt_body
from scripts.core.redframe_draft_ui import (
    RedframeVideoDraftUI, _draft_data, _editor_node, _native_tokens, canvas_nodes, open_workspace,
)
from scripts.core.redframe_image_ui import _ident
from scripts.core.revision_store import require_production
from scripts.core.redframe_workspace import (
    DEFAULT_CANVAS_FILE, RedframeWorkspaceError, _retryable, _slot_path, _video_output_path,
    validated_canvas_file,
)


_REF_TOKEN = re.compile(r'\{\{\s*ref\s+(\d+)\s*\}\}')
_REF_LABEL = re.compile(r'@\s*(图片|视频|音频)\s*(\d+)')


def _audit_prompt(value):
    text = value.replace('\ufeff', '') if isinstance(value, str) else ''
    return ' '.join(text.split())


def _prompts_match(actual, expected, labels=(), native_slots=None):
    if not expected:
        return False
    if actual == expected:
        return True
    expected = _REF_LABEL.sub(r'@\1\2', expected)
    explicit = {m[0] for m in _REF_LABEL.finditer(expected)}
    # Older image-only receipts have numbered marks but no rich media table.
    def label(mark):
        index = int(mark[1])
        if native_slots is not None:
            return native_slots.get(index)
        if 1 <= index <= len(labels):
            return labels[index - 1]
        if not labels and index > 0:
            return f'@图片{index}'
        return None

    marks = list(_REF_TOKEN.finditer(actual))
    omitted = set()
    end = len(actual)
    for mark in reversed(marks):
        slot = label(mark)
        if actual[mark.end():end].strip() or not slot or slot in explicit or slot in omitted:
            break
        omitted.add(slot)
        end = mark.start()
    body = actual[:end].rstrip()
    return _REF_TOKEN.sub(lambda m: label(m) or m[0], body) == expected


def _audit_media_labels(ordered):
    kinds = []
    for row in ordered:
        suffix = Path(row.get('path', '')).suffix.lower()
        kind = next((kind for kind, extensions in MEDIA_EXTENSIONS.items() if suffix in extensions), None)
        kinds.append(kind or ('image' if row['media_id'] == 'image' else 'video'))
    return redframe_reference_labels(kinds)


def _audit_native_slots(data, ordered, labels):
    if not ordered or not data.get('promptModel'):
        return None
    tokens = _native_tokens(data)
    slots = {}
    for row, label in zip(ordered, labels):
        token = tokens.get((row['node_id'], row['media_id']))
        if token and (match := _REF_TOKEN.fullmatch(token[0])):
            index = int(match[1])
            if index in slots:
                return {}
            slots[index] = label
    return slots


def _generation_summary(node):
    data = node['data']
    task = data.get('videoTask') or {}
    draft = data.get('draft') or {}
    history = data.get('draftHistory') or {}
    output_path = _video_output_path(node)
    results, tasks = [], []
    for key, result in [*(history.items() if isinstance(history, dict) else ()), (None, draft)]:
        if not isinstance(result, dict):
            continue
        path = result.get('path') or key
        generated_by = result.get('sourceTaskId') or result.get('taskId')
        created = result.get('createdAt')
        timestamp = created if type(created) is int else 0
        if generated_by:
            tasks.append((timestamp, generated_by))
        if _slot_path(path, node['id']) and Path(path).suffix.lower() in MEDIA_EXTENSIONS['video']:
            results.append((timestamp, path, generated_by))
    task_id = (task.get('id') or task.get('taskId')) if isinstance(task, dict) else None
    started = task.get('startedAt') if isinstance(task, dict) else None
    if task_id:
        tasks.append((started if type(started) is int else float('inf'), task_id))
    available = [item for item in results if not output_path or item[1] == output_path]
    _, saved_path, output_task_id = max(reversed(available), key=lambda item: item[0], default=(0, None, None))
    output_path = output_path or saved_path
    _, latest_task_id = max(reversed(tasks), key=lambda item: item[0], default=(0, None))
    return {'has_video_output': bool(output_path),
            'taskId': latest_task_id,
            'output_path': output_path, 'output_task_id': output_task_id}


def _audit_canvas(project, target, graph):
    entries = [entry for entry in current_artifacts(load_manifest(project))
               if entry.get('logical_id') == 'video.prompt']
    if len(entries) > 1:
        raise ValueError('项目有多个当前 video.prompt 版本')
    source, prompts, labels = None, {}, {}
    if entries:
        entry, = entries
        path = project_path(project, entry['path_or_url'])
        if not path.is_relative_to(project):
            raise ValueError('当前 video.prompt 须在本项目内')
        raw = path.read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        if entry['checksum'] != checksum:
            raise ValueError('当前 video.prompt 字节与已采用版本不符')
        source = {'artifact_id': entry['artifact_id'], 'revision': entry['revision'], 'sha256': checksum}
        for row in json.loads(raw)['generation_segments']:
            segment = row['segment_id']
            if segment in prompts:
                raise ValueError(f'当前 video.prompt 重复生成段：{segment}')
            labels[segment] = redframe_reference_labels(m.get("kind", "image") for m in row.get("materials", []))
            prompts[segment] = _audit_prompt(redframe_source_prompt(
                submitted_prompt_body(row), row.get('materials', [])))

    records = {}
    for record in load_draft_receipt(project)['draft_receipts'].values():
        binding = record['binding']
        if (record.get('node_id') and binding.get('target_url') == target['target_url']
                and binding.get('target_project_id') == target['target_project_id']
                and validated_canvas_file(binding.get('canvas_file')) == target['canvas_file']):
            records.setdefault(record['node_id'], []).append(record)

    readbacks, nodes = {}, []
    for node_id, node in canvas_nodes(graph).items():
        if node.get('type') != 'remote-videoGenerationNode':
            continue
        node_records = records.get(node_id, [])
        current = [row for row in node_records if row['binding']['source'] == source]
        candidates = {row['binding']['segment_id'] for row in current or node_records}
        prompt = _audit_prompt(node['data'].get('prompt'))
        if not candidates and prompt:
            candidates = {key for key, value in prompts.items() if _prompts_match(prompt, value, labels[key])}
        segment = next(iter(candidates)) if len(candidates) == 1 else None
        expected = prompts.get(segment)
        matches = _prompts_match(prompt, expected, labels.get(segment, ()))
        matches_receipt, verified_current = None, False
        for record in current or node_records:
            if record['binding']['segment_id'] != segment or record['phase'] != 'readback_complete':
                continue
            path = record.get('readback_path')
            if not path:
                continue
            if path not in readbacks:
                try:
                    readbacks[path] = readback_bundle(project, path)
                except FileNotFoundError:
                    readbacks[path] = None
            if not (bundle := readbacks[path]):
                continue
            frozen, observed, report = (bundle[key] for key in ('frozen', 'observed', 'formal_readback'))
            if (report.get('ok') is not True or report.get('native_refresh_binding') != 'selected_fields_match'
                    or report.get('frozen_sha256') != sha256_json(frozen)
                    or report.get('observed_sha256') != sha256_json(observed)
                    or _observed_rows(frozen, observed, {**record['binding'], **target}).get(segment) != node_id):
                continue
            for row in observed.get('drafts', []):
                if row.get('node_id') != node_id or row.get('source_segment_id') != segment:
                    continue
                prior = _audit_prompt(row.get('prompt'))
                if prior:
                    ordered = row.get('ordered_media') or []
                    slot_labels = _audit_media_labels(ordered) if ordered else labels.get(segment, ())
                    native_slots = _audit_native_slots(node['data'], ordered, slot_labels)
                    if ordered:
                        matches = _prompts_match(prompt, expected, slot_labels, native_slots)
                    matches_receipt = bool(matches_receipt or _prompts_match(
                        prompt, prior, slot_labels, native_slots))
                    # Formal readback expands native tokens to per-media labels, including appended slots.
                    indices = {label: i for i, label in enumerate(slot_labels, 1)}
                    prior_native = _REF_LABEL.sub(
                        lambda m: '{{ref %d}}' % indices[m[0]] if m[0] in indices else m[0], prior)
                    verified_current |= (record['binding']['source'] == source
                                         and _prompts_match(prior_native, expected, slot_labels))
        nodes.append({'node_id': node_id, 'label': node['data'].get('label'), 'segment_id': segment,
                      **_generation_summary(node), 'matches_current_artifact': matches,
                      'matches_delivery_receipt': matches_receipt,
                      'stale_overwrite_detected': verified_current and not matches})
    return {**target, 'current_artifact': source, 'nodes': nodes}


def reviewed_node(graph, node_id):
    nodes = canvas_nodes(graph)
    data = _draft_data(nodes.get(node_id), node_id)
    if not data.get('prompt') or not data.get('promptModel'):
        raise ValueError('视频草稿缺少已保存的正文或原生编辑器内容')
    edges = sorted((e for e in graph['edges'] if e.get('target') == node_id), key=lambda e: e['id'])
    sources = {edge['source']: nodes[edge['source']]['data'] for edge in edges}
    return {'label': data.get('label'), 'duration': data.get('duration'), 'ratio': data.get('ratio'),
            'resolution': data.get('resolution'), 'review_sha256': sha256_json([node_id, data, edges, sources])}


def poll(workspace, record, seconds, save, *, expected_task=None):
    deadline = time.monotonic() + seconds
    while True:
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000)) if seconds else workspace.read_budget
        try:
            observed = workspace.read_video_submission(record, include_result=True,
                                                       budget_ms=min(workspace.read_budget, remaining_ms))
        except RedframeWorkspaceError as exc:
            if not _retryable(exc.attempts[-1]) and exc.attempts[-1]['error'] != 'budget':
                raise
            observed = {'phase': 'submission_unknown', 'reason': str(exc)}
        if expected_task and observed.get('task_id') not in (None, expected_task):
            raise ValueError('查到的原任务与指定任务 ID 不符，保留原提交记录')
        if any(record.get(k) != v for k, v in observed.items()) or ('reason' in record and 'reason' not in observed):
            record.pop('reason', None)
            record.update(observed)
            save()
        remaining = deadline - time.monotonic()
        if record['phase'] == 'output_observed' or remaining <= 0 or record.get('reason') == 'task_id_mismatch':
            return record
        time.sleep(min(5, remaining))


def run(args, task_browser):
    project = args.project.resolve(strict=True)
    canvas = (load_kickoff(project) or {}).get('canvas') or {}
    if canvas.get('platform') != 'redframe':
        raise ValueError('项目尚未登记红帧画布')
    if args.action == 'audit-canvas':
        target = canvas_target_identity(canvas)
        with open_workspace(task_browser, target['target_url'], target['target_project_id'],
                            **canvas_file_kwargs(target['canvas_file'])) as ws:
            return _audit_canvas(project, target, ws.read_canvas())
    node_id = _ident(args.node_id)
    target = {**canvas_target_identity(canvas), 'node_id': node_id}
    directory = project / '06_视频/单节点生成'
    path = (directory / (sha256_json(target) + '.json')).resolve()
    legacy_target = {key: value for key, value in target.items() if key != 'canvas_file'}
    legacy_path = (directory / (sha256_json(legacy_target) + '.json')).resolve()
    if not all(item.is_relative_to(project) for item in (path, legacy_path)):
        raise ValueError('生成回执须在本项目内')
    with open_workspace(task_browser, target['target_url'], target['target_project_id'],
                        **canvas_file_kwargs(target['canvas_file'])) as ws:
        ui = RedframeVideoDraftUI(ws.page, target['target_project_id'], target['target_url'], workspace=ws)
        ui.assert_target()
        if args.action == 'inspect':
            return {**target, **reviewed_node(ws.read_canvas(), node_id)}
        # Keep polling outside the draft writer lock.
        with draft_delivery_lock(project):
            if target['canvas_file'] == DEFAULT_CANVAS_FILE and not path.exists() and legacy_path.exists():
                path = legacy_path
            if path.exists():
                record = read_json(path)
                if (any(record.get(k) != v for k, v in legacy_target.items())
                        or validated_canvas_file(record.get('canvas_file')) != target['canvas_file']):
                    raise ValueError('生成回执与原节点或画布不符')
                record = {**record, **target}
                if args.action == 'submit' and record.get('review_sha256') != args.review_sha256:
                    raise ValueError('该节点已有其他版本的提交记录，请沿原任务查询')
            elif args.action == 'submit':
                require_production(project)
                if not args.authorization_ref.strip():
                    raise ValueError('请引用已覆盖本节点的用户生成授权')
                host = _editor_node(ui, node_id)
                button = host.get_by_role('button', name='生成视频', exact=True)
                ui._unique(button, 'generate video')
                button.click(trial=True, timeout=ui.timeout)
                summary = reviewed_node(ws.read_canvas(), node_id)
                if summary['review_sha256'] != args.review_sha256:
                    raise ValueError('已审节点或参考发生变化，请重新核对')
                record = {**target, **summary, 'authorization_ref': args.authorization_ref,
                          'previous_task_id': None, 'phase': 'submission_unknown',
                          'click_intent_at': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}
                write_json(path, record)
                ui._click(button, 'generate video', mutation=True, node_id=node_id)
            elif args.task_id:
                record = {**target, 'task_id': _ident(args.task_id)}
            else:
                raise ValueError('缺少本节点提交记录，请提供原回执的 --task-id')
            if getattr(args, 'task_id', None):
                if record.get('task_id') not in (None, args.task_id):
                    raise ValueError('任务 ID 与本节点提交记录不符')

        owns_receipt = 'click_intent_at' in record

        def save():
            if owns_receipt:
                with draft_delivery_lock(project):
                    prior = read_json(path)
                    if prior.get('task_id') and record.get('task_id') not in (None, prior['task_id']):
                        raise ValueError('并发回读发现任务 ID 冲突')
                    if prior.get('task_id') and not record.get('task_id'):
                        record['task_id'] = prior['task_id']
                    if prior.get('phase') != 'output_observed':
                        write_json(path, record)

        return poll(ws, record, args.wait_seconds, save, expected_task=getattr(args, 'task_id', None))


def main(argv=None, *, task_browser=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    audit = subs.add_parser('audit-canvas', help='只读核对登记画布上的视频产出与当前采用提示词')
    audit.add_argument('--project', required=True, type=Path)
    for action, description in [('inspect', '只读核对空草稿'), ('submit', '已授权节点首次提交，重复调用只查询'),
                                ('query', '只读查询原节点任务及匹配成片')]:
        sub = subs.add_parser(action, help=description)
        sub.add_argument('--project', required=True, type=Path)
        sub.add_argument('--node-id', required=True)
        if action != 'inspect':
            sub.add_argument('--wait-seconds', type=int, default=0, help='0 表示查一次，最长 900 秒')
        if action == 'submit':
            sub.add_argument('--authorization-ref', required=True)
            sub.add_argument('--review-sha256', required=True, help='同节点复核后的 inspect 摘要')
        if action == 'query':
            sub.add_argument('--task-id', help='既有提交回执中的准确任务 ID')
    args = parser.parse_args(argv)
    if not 0 <= getattr(args, 'wait_seconds', 0) <= 900:
        parser.error('--wait-seconds 必须在 0..900 内')
    try:
        if task_browser is None:
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser
        result = run(args, task_browser)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if args.action in {'audit-canvas', 'inspect'} or result['phase'] in {'task_observed', 'output_observed'} else 2
    except Exception as exc:
        # Playwright is optional for --help. Report its native timeout/navigation errors here as well.
        print(json.dumps({'ok': False, 'error_type': type(exc).__name__, 'error': str(exc).split('Call log:')[0].strip()},
                         ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
