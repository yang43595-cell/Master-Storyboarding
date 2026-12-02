"""Verify Redframe draft persistence and prepare formal readback."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.canvas_readback import compare, compare_baseline, digest, rows_by_id, validate_submission
from scripts.core.artifacts import cache_file_reads, load_manifest, project_path
from scripts.core.draft_delivery import (
    DELIVERY_RECEIPT, clear_unobserved_draft, draft_delivery_lock, draft_record, load_draft_receipt,
    plan_bindings, publish_draft_readback, read_draft_delivery, readback_bundle,
    store_creation_plan, update_draft_record,
)
from scripts.core.io import read_json, write_json
from scripts.core.project_kickoff import canvas_file_kwargs, load_project_request, resolve_canvas_file
from scripts.core.native_references import redframe_reference_labels
from scripts.core.quality_evidence import draft_binding, fingerprint
from scripts.core.redframe_image_ui import ImageUIError, RedframeImageUI, _ident
from scripts.core.redframe_workspace import (
    NativeTag, RedframeWorkspace, RedframeWorkspaceError, _image_output_path, video_generation_records,
)

from scripts.core.redframe_draft_ui import (
    RedframeVideoDraftUI,
    _draft_data,
    _native_content,
    canvas_nodes,
    open_workspace,
    verify_saved,
)


def verify_placements(occupied, planned):
    """Check reservations together, before any of the planned positions are used."""
    def overlap(a, b):
        x, y, w, h = a
        u, v, p, q = b
        return x < u+p and u < x+w and y < v+q and v < y+h

    checked = {key: value for key, value in occupied.items() if key not in planned}
    for ident, row in {**checked, **planned}.items():
        if (len(row) != 4 or any(type(x) not in (int, float) or not math.isfinite(x) for x in row)
                or min(row[2:]) <= 0):
            raise ValueError(f'节点 {ident} 缺可用的矩形尺寸或位置')
    for ident, rectangle in planned.items():
        for other, reserved in checked.items():
            if overlap(rectangle, reserved):
                raise ValueError(f'写前位置冲突：{ident} 与 {other}')
        checked[ident] = rectangle


def plan_canvas_file(project, plan):
    canvas = (load_project_request(project).get('kickoff') or {}).get('canvas') or {}
    if 'variant_of_canvas' in canvas or canvas.get('canvas_file') or plan.get('canvas_file'):
        filename = resolve_canvas_file(canvas)
        if (plan.get('canvas_file', filename) != filename or
                any(plan.get(k) != canvas.get(k) for k in ('target_url', 'target_project_id'))):
            raise ValueError('计划与项目登记的目标画布不符')
        return filename
    return plan.get('canvas_file')


def measured_placements(graph, sizes, target_ids):
    nodes = canvas_nodes(graph)
    if set(sizes) != set(nodes):
        raise ValueError('画布节点集合与上次实测尺寸不同；须先采集当前真实尺寸')
    rectangles = {ident: (row['position']['x'], row['position']['y'], *sizes[ident])
                  for ident, row in nodes.items()}
    verify_placements(rectangles, {ident: rectangles[ident] for ident in target_ids})
    return {ident: rectangles[ident] for ident in target_ids}


def source_capabilities(project, frozen, read_json_bytes=None):
    registered = {item['artifact_id']: item for item in load_manifest(project)['artifacts']}
    ref, = (ref for ref in frozen['source_artifacts']
            if registered[ref['artifact_id']]['logical_id'] == 'video.prompt')
    source = registered[ref['artifact_id']]
    read_bytes = Path.read_bytes if read_json_bytes is None else read_json_bytes

    def checked_json(path, expected):
        raw = read_bytes(project_path(project, path))
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError('视频源或模型能力证据在写前已偏离登记字节')
        return json.loads(raw.decode('utf-8-sig'))

    model = checked_json(source['path_or_url'], ref['sha256'])['selected_video_model']
    by_mode = model.get('reference_mode_evidence') or {model['reference_mode']: model['capability_evidence']}
    return {mode: (model['id'], checked_json(proof['path'], proof['sha256'])['model'])
            for mode, proof in by_mode.items()}



def native_draft(graph, node, slots, models):
    ident = node['id']
    data = _draft_data(node, ident)
    if any(edge.get('target') == ident for edge in graph['edges']):
        raise ValueError(f'{ident} 存在入边，不能按直传草稿验收')
    refs = data['localReferences']['in']
    if len(refs) != len(slots):
        raise ValueError(f'{ident} 未收齐当前原生槽的下载证据')
    media = []
    for index, (ref, slot) in enumerate(zip(refs, slots), 1):
        if (ref['source'] != ident or
                (slot['source'], slot['media_id'], slot['path'], slot['index'])
                != (ident, ref['sourceHandle'], ref['value']['url'], index)):
            raise ValueError(f'{ident} 第 {index} 槽的下载证据与实际槽身份不一致')
        if slot['status'] != 200 or not slot.get('sha256'):
            raise ValueError(f'{ident} 第 {index} 槽附件读取失败 HTTP {slot["status"]}')
        media.append({'node_id': ident, 'media_id': slot['media_id'], 'sha256': slot['sha256']})
    prompt, parameters, mentions = _native_content(
        ident, data, media, [ref['dataType'].lower() for ref in refs], models)
    return {'node_id': ident, 'prompt': prompt, 'ordered_media': media, 'native_mentions': mentions,
            'edges': [], 'source_nodes': [], 'parameters': parameters}


def _uses_source_cards(draft):
    return any(ref.get('canvas_binding', {}).get('mode') == 'edge'
               for ref in draft.get('reference_checks', []))


def _check_new_plan(plan, *, allow_linked=False):
    drafts = rows_by_id(plan['drafts'])
    segments = {}
    for draft in drafts.values():
        segment = draft['source_segment_id']
        if not isinstance(segment, str) or not segment or segment in segments:
            raise ValueError('写前计划须有不重复的来源段号')
        if _uses_source_cards(draft) and not allow_linked:
            raise ValueError(f'{segment} 含源卡槽，须走整节点连线回读')
        if (draft.get('edges') != [] or draft.get('source_nodes') != []
                or draft.get('ordered_media', []) != []):
            raise ValueError(f'{segment} 须使用尚未绑定平台输入的首次写入计划')
        if draft['quality_evidence'].get('input_sha256') != fingerprint(draft_binding(draft)):
            raise ValueError(f'{segment} 写前自查证据与计划不一致')
        segments[segment] = draft
    return segments


def _bind_new_drafts(project, plan, segment_nodes, observed):
    if observed.get('revision') != plan['revision']:
        raise ValueError('刷新回读修订与写前计划不一致')
    frozen = deepcopy(plan)
    drafts = frozen['drafts']
    segments = {draft['source_segment_id'] for draft in drafts}
    actual = rows_by_id(observed['drafts'])
    if (segments != set(segment_nodes)
            or len(set(segment_nodes.values())) != len(drafts)
            or set(segment_nodes.values()) != set(actual)):
        raise ValueError('计划段号、实际创建的节点 ID 和刷新回读不一一对应')
    actual_ids = {draft['node_id']: segment_nodes[draft['source_segment_id']] for draft in drafts}
    for draft in drafts:
        segment = draft['source_segment_id']
        node_id = segment_nodes[segment]
        if node_id == draft['node_id']:
            raise ValueError(f'{segment} 须使用新建的实际节点 ID')
        row = actual[node_id]
        media = row['ordered_media']
        if [item['sha256'] for item in media] != [ref['sha256'] for ref in draft['reference_checks']]:
            raise ValueError(f'{segment} 实际输入槽身份或文件顺序与写前计划不一致')
        if _uses_source_cards(draft):
            draft.update(edges=deepcopy(row['edges']), source_nodes=deepcopy(row['source_nodes']))
        elif any(item['node_id'] != node_id for item in media):
            raise ValueError(f'{segment} 实际输入槽身份或文件顺序与写前计划不一致')
        draft.update(node_id=node_id, ordered_media=deepcopy(media))
        continuity = draft.get('continuity', {})
        predecessor = continuity.get('previous_node_id')
        if predecessor in actual_ids:
            continuity['previous_node_id'] = actual_ids[predecessor]
        draft['quality_evidence']['input_sha256'] = fingerprint(draft_binding(draft))
    observed = {**observed, 'frozen_sha256': digest(frozen)}
    result = compare(frozen, observed, project, formal_delivery=True)
    if not result['ok']:
        raise ValueError('刷新回读未通过：' + json.dumps(result['differences'], ensure_ascii=False))
    return {'frozen': frozen, 'observed': observed, 'formal_readback': result}


def finalize_new_drafts(project, plan, preflight, segment_nodes, observed):
    """Bind real IDs to a passed direct-upload plan and compare a fresh native readback."""
    # accept-artifact bundles the same preflight under its adoption result.
    report = preflight.get('preflight', preflight)
    if (preflight.get('ok') is not True or not isinstance(report, dict) or report.get('ok') is not True
            or report.get('frozen_sha256') != digest(plan)):
        raise ValueError('写前预检未通过，或快照与通过的预检不一致')
    _check_new_plan(plan)
    project = Path(project).resolve()
    with draft_delivery_lock(project):
        result = _bind_new_drafts(project, plan, segment_nodes, observed)
        readback_path = publish_draft_readback(project, plan, result)
        return {**result, 'readback_path': readback_path, 'receipt_path': DELIVERY_RECEIPT.as_posix()}


def _check_linked_observation(graph, nodes, row, draft, direct_slots, models, image_outputs):
    node_id = row['node_id']
    observed = Counter((edge['source_node_id'], edge['source_port'], edge['target_node_id'], edge['target_port'])
                       for edge in row['edges'])
    actual = Counter((edge.get('source'), edge.get('sourceHandle'), edge.get('target'), edge.get('targetHandle'))
                     for edge in graph['edges'] if edge.get('target') == node_id)
    if observed != actual:
        raise ValueError(f'{node_id} 连线回读与刷新的持久画布不符')
    for source in row['source_nodes']:
        if source['port'] != 'image':
            continue
        ident = source['node_id']
        output = image_outputs.get(ident, {})
        path = _image_output_path(nodes[ident])
        if not path or (output.get('path'), output.get('sha256'), output.get('status')) != (path, source['sha256'], 200):
            raise ValueError(f'{node_id} 图片源卡与实际端口输出原件不符：{ident}')
    kinds = [ref['kind'] for ref in draft['reference_checks']]
    prompt, parameters, mentions = _native_content(
        node_id, nodes[node_id]['data'], row['ordered_media'], kinds, models, linked=True)
    actual_mentions = [(entry['node_id'], entry['media_id']) for entry in row['native_mentions']]
    if (row['prompt'] != prompt or row['parameters'] != parameters
            or actual_mentions != [(entry['node_id'], entry['media_id']) for entry in mentions]):
        raise ValueError(f'{node_id} 正文、参数或原生引用与刷新的持久画布不符')
    direct_media = [media for media, ref in zip(row['ordered_media'], draft['reference_checks'])
                    if ref['canvas_binding']['mode'] == 'direct']
    if (len(direct_media) != len(direct_slots)
            or any(slot.get('status') != 200 or (media['node_id'], media['media_id'], media['sha256'])
                   != (slot['source'], slot['media_id'], slot.get('sha256'))
                   for media, slot in zip(direct_media, direct_slots))):
        raise ValueError(f'{node_id} 直传槽原件与整批下载证据不符')
    for slot, record in row.get('face_certifications', {}).items():
        source = nodes[record['node_id']]['data']
        port = draft['reference_checks'][int(slot) - 1]['canvas_binding']['source_port']
        output = source.get('outputs', {}).get(port) or {}
        source_url = (output.get('value') or {}).get('url')
        if (source.get('faceCertification') != record['faceCertification']
                or source_url != record['source_url']):
            raise ValueError(f'{node_id} 源卡认证与刷新的持久画布不符')


def run_new_draft_batch(project, plan, write, *, host_browser, check_layout, collect_linked=None,
                        resume=None):
    """Create unstarted drafts, resume exact existing IDs, and publish the refreshed result.

    `write(ui, planned_draft)` creates through `ui.create_video_draft` and returns
    the native ID or full saved node. `resume(ui, planned_draft, node_id)`, when
    provided, only finishes incomplete fields on that original node. Without it
    a known node is refreshed read-only. Both callbacks must avoid generation.
    The layout and linked-slot collectors are read-only.
    """
    project = Path(project).resolve()
    with draft_delivery_lock(project):
        return _run_new_draft_batch(project, plan, write, host_browser=host_browser,
                                    check_layout=check_layout, collect_linked=collect_linked, resume=resume)


def _write_draft_nodes(project, plan, drafts, bindings, existing, receipt, ui, before, write, resume):
    plan_sha256 = digest(plan)
    previous_ids = {ident for ident, node in before.items() if node.get('type') == 'remote-videoGenerationNode'}
    segment_nodes, expected = {}, {}
    plan_path = store_creation_plan(project, plan, plan_sha256) if set(drafts) - existing.keys() else None
    for segment, draft in drafts.items():
        binding = bindings[segment]
        prior = existing.get(segment)
        wrote_fields = False
        if prior:
            node_id = prior['node_id']
            _draft_data(before.get(node_id), node_id)
            ui._resume_only = True
            record = draft_record(receipt, binding) or {}
            already_written = record.get('write_finished_for') == plan_sha256
            if resume is not None and prior['status'] == 'resume' and not already_written:
                saved = resume(ui, deepcopy(draft), node_id)
                if saved is not None and (saved.get('id') if isinstance(saved, dict) else saved) != node_id:
                    raise ValueError(f'{segment} 续作须使用原草稿节点 {node_id}')
                wrote_fields = True
            else:
                saved = None
        else:
            update_draft_record(project, receipt, binding, phase='creation_unknown',
                                plan_sha256=plan_sha256, plan_path=plan_path,
                                previous_node_ids=sorted(previous_ids))

            def record_created(ident):
                ident = _ident(ident)
                if ident in previous_ids or ident in expected or ident == draft['node_id']:
                    raise ValueError(f'{segment} 须绑定本批新建的唯一草稿节点 ID：{ident}')
                update_draft_record(project, receipt, binding, phase='node_observed', node_id=ident)
                ui._resume_only = True

            ui._draft_created = record_created
            saved = write(ui, deepcopy(draft))
            node_id = _ident(saved.get('id') if isinstance(saved, dict) else saved)
            record = draft_record(receipt, binding)
            if record.get('node_id') != node_id:
                observed_node = saved if isinstance(saved, dict) else canvas_nodes(ui.workspace.read_canvas()).get(node_id)
                _draft_data(observed_node, node_id)
                record_created(node_id)
            previous_ids.add(node_id)
            wrote_fields = True
        ui._draft_created = None
        ui._resume_only = False
        node = saved if isinstance(saved, dict) else None
        if node is not None:
            _draft_data(node, node_id)
        if node_id in expected:
            raise ValueError(f'{segment} 的草稿节点与本批其他段冲突：{node_id}')
        if wrote_fields:
            update_draft_record(project, receipt, binding, node_id=node_id, phase='node_observed',
                                write_finished_for=plan_sha256)
        segment_nodes[segment] = node_id
        expected[node_id] = node
    return segment_nodes, expected


def _run_new_draft_batch(project, plan, write, *, host_browser, check_layout, collect_linked, resume):
    started = time.monotonic()
    canvas_file = plan_canvas_file(project, plan)
    drafts = _check_new_plan(plan, allow_linked=True)
    linked = {segment: draft for segment, draft in drafts.items() if _uses_source_cards(draft)}
    if linked and collect_linked is None:
        raise ValueError('认证源卡槽须提供本批真实连线、原件和认证回读')
    if any(draft.get('native_identity_mode', 'media_id') != 'media_id' for draft in drafts.values()):
        raise ValueError('该批次入口只接收原生媒体 ID 回读')
    read_json_bytes = cache_file_reads(Path.read_bytes)
    preflight = validate_submission(plan, project, formal_delivery=True, preflight=True, read_json_bytes=read_json_bytes)
    bindings = plan_bindings(project, plan)
    existing = read_draft_delivery(project, plan, next(iter(bindings.values()))['source'], drafts)
    if unknown := [segment for segment, row in existing.items() if row['status'] == 'unknown']:
        raise ValueError('创建结果未知，先核原画布及原回执：' + '、'.join(sorted(unknown)))
    receipt = load_draft_receipt(project)
    plan_sha256 = digest(plan)
    complete = {segment: row for segment, row in existing.items() if row['status'] == 'complete'}
    if set(complete) == set(drafts) and all(
        (draft_record(receipt, binding) or {}).get('plan_sha256') == plan_sha256
        for binding in bindings.values()
    ):
        paths = {row['readback_path'] for row in complete.values()}
        if len(paths) == 1:
            path, = paths
            bundle = readback_bundle(project, path)
            nodes = {row['source_segment_id']: row['node_id'] for row in bundle['frozen']['drafts']}
            if set(nodes) == set(drafts):
                return {**bundle, 'preflight': preflight, 'segment_nodes': nodes, 'layout': None,
                        'timings': {'elapsed_seconds': round(time.monotonic() - started, 3)},
                        'reused_readback': True, 'readback_path': path,
                        'receipt_path': DELIVERY_RECEIPT.as_posix()}
    direct = [segment for segment in drafts if segment not in linked]
    models = source_capabilities(project, plan, read_json_bytes)
    target, project_id = plan['target_url'], plan['target_project_id']
    tick = time.monotonic()
    timings = {'plan_check_seconds': round(tick - started, 3)}
    with open_workspace(host_browser, target, project_id, **canvas_file_kwargs(canvas_file)) as workspace:
        ui = RedframeVideoDraftUI(workspace.page, project_id, target, workspace=workspace)
        ui.assert_target()
        before = canvas_nodes(workspace.read_canvas())
        next_tick = time.monotonic()
        timings['open_seconds'] = round(next_tick - tick, 3)
        segment_nodes, expected = _write_draft_nodes(
            project, plan, drafts, bindings, existing, receipt, ui, before, write, resume)
        tick = time.monotonic()
        timings['write_seconds'] = round(tick - next_tick, 3)
        workspace.page.reload(wait_until='domcontentloaded')
        ui.assert_target()
        graph = verify_saved(workspace, expected)
        actual = canvas_nodes(graph)
        for node_id in segment_nodes.values():
            _draft_data(actual[node_id], node_id)
        next_tick = time.monotonic()
        timings['refresh_seconds'] = round(next_tick - tick, 3)
        layout = check_layout(ui, graph, segment_nodes)
        tick = time.monotonic()
        timings['layout_seconds'] = round(tick - next_tick, 3)
        slots = workspace.digest_slots([actual[node_id] for node_id in segment_nodes.values()])
        nodes = [actual[segment_nodes[segment]] for segment in direct]
        rows = {node['id']: native_draft(graph, node, slots[node['id']], models) for node in nodes}
        if linked:
            linked_rows = rows_by_id(collect_linked(ui, graph, segment_nodes, linked, slots))
            if set(linked_rows) != {segment_nodes[segment] for segment in linked}:
                raise ValueError('认证源卡回读须与本批实际连线草稿一一对应')
            images = {edge['source'] for edge in graph['edges'] if edge['sourceHandle'] == 'image'
                      and edge['target'] in linked_rows}
            image_outputs = {item['node_id']: item for item in
                             workspace.digest_image_outputs([actual[ident] for ident in sorted(images)])} if images else {}
            for segment, draft in linked.items():
                node_id = segment_nodes[segment]
                _check_linked_observation(graph, actual, linked_rows[node_id], draft, slots[node_id], models, image_outputs)
            rows.update(linked_rows)
        next_tick = time.monotonic()
        timings['attachments_seconds'] = round(next_tick - tick, 3)
    tick = time.monotonic()
    timings['close_seconds'] = round(tick - next_tick, 3)
    observed = dict(target_url=target, target_project_id=project_id, revision=plan['revision'],
                    **canvas_file_kwargs(canvas_file), phase='after_refresh',
                    drafts=[rows[node_id] for node_id in segment_nodes.values()])
    result = _bind_new_drafts(project, plan, segment_nodes, observed)
    readback_path = publish_draft_readback(project, plan, result)
    ended = time.monotonic()
    timings.update(formal_readback_seconds=round(ended - tick, 3),
                   elapsed_seconds=round(ended - started, 3))
    return {**result, 'preflight': preflight, 'segment_nodes': segment_nodes, 'layout': layout, 'timings': timings,
            'readback_path': readback_path, 'receipt_path': DELIVERY_RECEIPT.as_posix()}


def resolve_draft_creation(project, plan, segment_id, *, host_browser, node_id=None, confirm_absent=False):
    """Resolve a recorded unknown creation against the refreshed original workspace.

    Pass the independently identified native node ID to resume it, or use the
    explicit absence path after investigating the original attempt.
    """
    if plan is None or plan.get('mode') == 'creative_linked_v3':
        from scripts.core.redframe_creative import resolve_creative_creation

        return resolve_creative_creation(project, plan, segment_id, host_browser=host_browser,
                                         node_id=node_id, confirm_absent=confirm_absent)
    if (node_id is not None) == confirm_absent:
        raise ValueError('须明确选择核对原节点 ID 或确证未创建')
    project = Path(project).resolve()
    draft = _check_new_plan(plan, allow_linked=True).get(segment_id)
    if draft is None:
        raise ValueError('须指定原计划中的准确生成段')
    if node_id is not None:
        _ident(node_id)
    with draft_delivery_lock(project):
        validate_submission(plan, project, formal_delivery=True, preflight=True)
        binding = plan_bindings(project, plan)[segment_id]
        receipt = load_draft_receipt(project)
        record = draft_record(receipt, binding)
        if not record or record['phase'] != 'creation_unknown' or record.get('plan_sha256') != digest(plan):
            raise ValueError(f'{segment_id} 缺同一原计划的创建未知记录')
        baseline = record.get('previous_node_ids')
        if not isinstance(baseline, list) or len(set(baseline)) != len(baseline):
            raise ValueError(f'{segment_id} 缺准确创建前节点范围')
        baseline = {_ident(ident) for ident in baseline}
        target, project_id = plan['target_url'], plan['target_project_id']
        with open_workspace(host_browser, target, project_id, **canvas_file_kwargs(plan_canvas_file(project, plan))) as workspace:
            ui = RedframeVideoDraftUI(workspace.page, project_id, target, workspace=workspace)
            workspace.page.reload(wait_until='domcontentloaded')
            ui.assert_target()
            nodes = {ident: node for ident, node in canvas_nodes(workspace.read_canvas()).items()
                     if node.get('type') == 'remote-videoGenerationNode'}
        new_ids = nodes.keys() - baseline
        if not baseline <= nodes.keys():
            raise ValueError(f'{segment_id} 创建前节点已变化，保留未知并核对原画布')
        if node_id is None:
            if new_ids:
                raise ValueError(f'{segment_id} 仍有新增节点，不能按缺失释放')
            clear_unobserved_draft(project, receipt, binding)
            return {'ok': True, 'segment_id': segment_id, 'status': 'confirmed_absent'}
        if node_id == draft['node_id'] or node_id not in new_ids or len(new_ids) != 1:
            raise ValueError(f'{segment_id} 实采新节点不唯一或不对应指定 ID，保留未知')
        _draft_data(nodes[node_id], node_id)
        update_draft_record(project, receipt, binding, phase='node_observed', node_id=node_id)
        return {'ok': True, 'segment_id': segment_id, 'status': 'resume', 'node_id': node_id}

def save_draft_batch(ui, baseline, staged_graph, changes, ordered_hashes, protected_ids):
    """Save staged draft edits and use one refreshed graph for cards, slots and prompts."""
    workspace = ui.workspace
    ui.assert_target()
    nodes = canvas_nodes(staged_graph)
    if set(changes) != set(ordered_hashes):
        raise ValueError("缺少本批节点有序附件哈希")
    for key, hashes in ordered_hashes.items():
        _draft_data(nodes[key], key)
        slots = changes[key].get("localReferences", nodes[key]["data"].get("localReferences", {})).get("in", [])
        if (len(hashes) != len(slots)
                or any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)):
            raise ValueError(f"{key} 须提供每个目标槽已核对的 SHA-256")
    protected = set(protected_ids)
    expected = {key: nodes[key] for key in changes}
    graph = workspace.save_draft_changes(baseline, expected, changes, protected_ids=protected,
                                         staged_edges=staged_graph["edges"])
    ui.page.reload(wait_until="domcontentloaded")
    ui.assert_target()
    desired = canvas_nodes(graph)
    actual_graph = verify_saved(workspace, {key: desired[key] for key in changes})
    actual = canvas_nodes(actual_graph)
    for key in protected:
        if actual.get(key) != desired[key]:
            raise ValueError(f"刷新后素材卡缺失或已变化：{key}")
    if actual_graph["edges"] != graph["edges"]:
        raise ValueError("刷新后连线发生变化")
    slots = workspace.digest_slots([actual[key] for key in changes])
    for key, hashes in ordered_hashes.items():
        if [item.get("sha256") for item in slots[key]] != hashes:
            raise ValueError(f"{key} 刷新后的附件字节或顺序不符")
    return actual_graph, slots


def before_write_readback(graph, baseline, targets, models):
    """Reproject the unchanged native nodes, binding already verified exact slot IDs."""
    prior = rows_by_id(baseline['drafts'])
    nodes = canvas_nodes(graph)
    rows = []
    for ident in targets:
        node = nodes[ident]
        native = node['data']['localReferences']['in']
        media = prior[ident]['ordered_media']
        if len(native) != len(media):
            raise ValueError(f'{ident} 的写前附件槽数已改变')
        slots = [{'source': item['node_id'], 'media_id': item['media_id'], 'sha256': item['sha256'],
                  'path': ref['value']['url'], 'index': index, 'status': 200}
                 for index, (item, ref) in enumerate(zip(media, native), 1)]
        rows.append(native_draft(graph, node, slots, models))
    return {**baseline, 'phase': 'before_write', 'drafts': rows}


def retest(project, frozen, baseline, trusted_graph, dimensions, *, resave=False):
    """Run one existing-node batch, with optional authorized identical resave."""
    read_json_bytes = cache_file_reads(Path.read_bytes)
    validate_submission(frozen, project, formal_delivery=True, preflight=True, read_json_bytes=read_json_bytes)
    models = source_capabilities(project, frozen, read_json_bytes)
    del read_json_bytes
    targets = rows_by_id(frozen['drafts'])
    reference = canvas_nodes(trusted_graph)
    expected = {ident: reference[ident] for ident in targets}
    sizes = {row['id']: (row['w'], row['h']) for row in dimensions}
    if set(sizes) != set(reference):
        raise ValueError('尺寸证据与最后可信画布的节点集合不一致')
    if any(row.get('edges') != [] or row.get('source_nodes') != [] for row in targets.values()):
        raise ValueError('此红帧采集入口只支持现行直传草稿')
    sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
    from headless_edge import task_browser

    timers, started = {}, time.monotonic()
    with open_workspace(task_browser, frozen['target_url'], frozen['target_project_id'], **canvas_file_kwargs(plan_canvas_file(project, frozen))) as workspace:
        if resave:
            before = workspace.read_canvas()
            current = canvas_nodes(before)
            if any(current.get(ident) != node for ident, node in expected.items()):
                raise ValueError('草稿已偏离最后可信节点；拒绝保存覆盖')
            # Only an identical resave is authorized here. Reuse verified slot bytes
            # for the write-side check only while its full native node is unchanged.
            current_read = before_write_readback(before, baseline, targets, models)
            if not compare_baseline(baseline, current_read)['ok']:
                raise ValueError('现有草稿写前比对未通过')
            measured_placements(before, sizes, targets)
            try:
                workspace.write_canvas(before, before)
            except RedframeWorkspaceError as exc:
                # An identical reread can show survival but cannot acknowledge a PUT.
                try:
                    verify_saved(workspace, expected, timeout=0)
                except (RedframeWorkspaceError, ValueError) as checked:
                    raise ValueError(f'保存没有确认回执；只读回查也未确认：{checked}') from exc
                raise ValueError(f'保存没有确认回执；原节点仍可回读：{exc}') from exc
            timers['save_seconds'] = round(time.monotonic() - started, 3)
        tick = time.monotonic()
        if resave:
            workspace.page.reload(wait_until='domcontentloaded')
        snapshot = verify_saved(workspace, expected)
        if resave and snapshot != before:
            raise ValueError('保存后画布出现并发变化；保留当前现场，不覆盖')
        actual = canvas_nodes(snapshot)
        # Reuse already measured size only while every node has the same native
        # visual state. A changed graph needs new geometry, never placeholder sizes.
        if actual != reference:
            raise ValueError('画布节点内容或位置有变化；须用当前实测尺寸检查布局')
        boxes = measured_placements(snapshot, sizes, targets)
        timers['refresh_seconds'] = round(time.monotonic() - tick, 3)
        tick = time.monotonic()
        slots = workspace.digest_slots([actual[ident] for ident in targets])
        timers['attachments_seconds'] = round(time.monotonic() - tick, 3)
        observed = {key: frozen[key] for key in ('target_url', 'target_project_id', 'revision')}
        try:
            observed.update(phase='after_refresh', frozen_sha256=digest(frozen),
                            drafts=[native_draft(snapshot, actual[ident], slots[ident], models) for ident in targets])
            result = compare(frozen, observed, project, formal_delivery=True)
        except (KeyError, ValueError) as exc:
            result = {'ok': False, 'error': str(exc)}
    timers['elapsed_seconds'] = round(time.monotonic() - started, 3)
    return {'ok': result['ok'], 'resave_acknowledged': resave, 'node_count': len(actual), 'layout': boxes,
            'timings': timers, 'slots': slots, 'observed': observed, 'formal_readback': result}


def main():
    epilog = (
        "常用子命令（传在第一个参数，支持各自 --help）：\n"
        "  write-creative     按已采用原创 v2.0 视频提示词写入红帧草稿、套用七框分组模版并拍三张验收图（支持 --preflight / --verify-only）\n"
        "  write-recreation   按已采用编导稿与 1:1 复刻分组写入红帧草稿、套用七框分组模版并拍三张验收图（支持 --preflight / --verify-only）\n"
        "  arrange-canvas     将项目已登记的红帧画布按七框分组模版自动归位、校验零重叠并拍三张验收图（不改动正文与连线）\n"
        "  finalize-new       用实采刷新回读绑定首次直传计划并生成正式检查回执\n"
        "  resolve-creation   只读核对创建结果未知的视频草稿，更新原交付回执\n"
        "  rename-canvas      同步画布标题并刷新核对\n"
        "单节点首次生成或查原任务见 scripts/redframe_video_task.py --help。\n"
        "（不传子命令时默认执行底层 frozen/baseline 回读复验）"
    )
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    for name in ('project', 'frozen', 'baseline', 'trusted-canvas', 'dimensions', 'report'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--resave', action='store_true', help='仅在有本次授权时发送一次同值保存，再在原后台会话刷新回读')
    args = parser.parse_args()
    try:
        result = retest(args.project.resolve(), read_json(args.frozen), read_json(args.baseline),
                        read_json(args.trusted_canvas), read_json(args.dimensions), resave=args.resave)
        write_json(args.report, result)
        print(json.dumps({key: result[key] for key in ('ok', 'resave_acknowledged', 'node_count', 'timings')},
                         ensure_ascii=False))
        return 0 if result['ok'] else 2
    except (ValueError, KeyError, OSError, TypeError, RedframeWorkspaceError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def finalize_new_cli(argv):
    parser = argparse.ArgumentParser(description='用实采刷新回读绑定首次直传计划并生成正式检查回执')
    for name in ('project', 'plan', 'preflight', 'segment-nodes', 'readback', 'output-dir'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = finalize_new_drafts(args.project.resolve(), read_json(args.plan), read_json(args.preflight),
                                     read_json(args.segment_nodes), read_json(args.readback))
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name in ('frozen', 'observed', 'formal_readback'):
            write_json(args.output_dir / f'{name}.json', result[name])
        report = result['formal_readback']
        print(json.dumps({**{key: report[key] for key in ('ok', 'draft_count', 'frozen_sha256')},
                          'receipt_path': result['receipt_path'], 'readback_path': result['readback_path']},
                         ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def resolve_creation_cli(argv):
    parser = argparse.ArgumentParser(description='只读核对创建结果未知的视频草稿，更新原交付回执')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--plan', type=Path, help='原写前计划，已有原创写入标记时可省略')
    parser.add_argument('--segment-id', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--node-id')
    mode.add_argument('--confirm-absent', action='store_true')
    args = parser.parse_args(argv)
    try:
        sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
        from headless_edge import task_browser

        plan = read_json(args.plan) if args.plan is not None else None
        result = resolve_draft_creation(args.project, plan, args.segment_id, host_browser=task_browser,
                                        node_id=args.node_id, confirm_absent=args.confirm_absent)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def write_recreation_cli(argv):
    from scripts.core.redframe_recreation import CanvasInventoryConflict

    parser = argparse.ArgumentParser(description='按本项目已采用编导稿与复刻分组写入并回读红帧草稿（自动等待缩略图查重叠并拍三张验收图，不点击生成）')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--groups', type=Path, help='复刻分组稿相对路径；对齐或重建默认读取回执中的分组稿')
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--verify-only', action='store_true', help='只读打开画布等待缩略图加载、核验零重叠并输出全景/素材/草稿三张验收图')
    parser.add_argument('--capture-dir', type=Path, help='可选：验收截图输出目录（默认写入草稿回读目录 screenshots/）')
    parser.add_argument('--append-revision', action='store_true')
    parser.add_argument('--changed-only', action='store_true')
    parser.add_argument('--sync-canvas', action='store_true', help='只读画布实况，同步本地素材卡和活跃草稿回执')
    parser.add_argument('--rebuild-segment', action='append', nargs='+', metavar='SEG_ID',
                        help='在旁侧另建指定段的干净草稿；支持空格、逗号和重复传参')
    parser.add_argument('--use-canvas-prompt', action='store_true', help='重建前从当前节点读取最新正文及原生引用')
    args = parser.parse_args(argv)
    try:
        rebuild = [key.strip() for batch in args.rebuild_segment or [] for item in batch for key in item.split(',')]
        if '' in rebuild or (args.use_canvas_prompt and not rebuild):
            raise ValueError('--use-canvas-prompt 须配合非空 --rebuild-segment')
        if (args.sync_canvas or rebuild) and (args.verify_only or args.append_revision or args.changed_only):
            raise ValueError('同步或重建不能与截图复验、追加修订混用')
        if args.sync_canvas and rebuild:
            raise ValueError('--sync-canvas 与 --rebuild-segment 请分开执行')
        if args.preflight and args.verify_only:
            raise ValueError('--preflight 与 --verify-only 请选择一项')
        from scripts.core.redframe_recreation import (
            _revision_scope,
            selected_rebuild_groups,
            recreation_groups,
            verify_recreation_canvas,
            write_recreation,
        )

        project = args.project.resolve()
        capture_dir = args.capture_dir.resolve() if args.capture_dir else None
        if args.verify_only:
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser

            result = verify_recreation_canvas(
                project,
                (project / args.groups) if args.groups else None,
                host_browser=task_browser,
                capture_dir=capture_dir,
            )
        else:
            if not args.groups and (rebuild or (args.sync_canvas and args.preflight)):
                receipt = load_draft_receipt(project)
                state = receipt.get('recreation_pending') or receipt.get('recreation') or {}
                args.groups = state.get('group_path') or '06_视频/红帧分组稿_1比1.json'
            if not args.groups and not args.sync_canvas:
                raise ValueError('非 --verify-only 模式须指定 --groups（如 06_视频/红帧分组稿_1比1.json）')
            group_path = project / args.groups if args.groups else None
            if args.preflight:
                packet, canvas = recreation_groups(project, group_path, for_write=True)
                result = {'ok': True, 'draft_count': len(packet['groups']), 'target_url': canvas['target_url']}
                if rebuild or args.sync_canvas:
                    result.update(mode='local_preflight', rebuild_groups=selected_rebuild_groups(packet['groups'], rebuild),
                                  canvas_observed=False)
                if args.changed_only:
                    if not args.append_revision:
                        raise ValueError('局部另建须使用 --append-revision')
                    changed, _, _ = _revision_scope(project, packet, load_draft_receipt(project).get('recreation', {}))
                    result['changed_groups'] = [group['id'] for group in changed]
                    result['write_count'] = len(changed)
            else:
                sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
                from headless_edge import task_browser

                result = write_recreation(
                    project,
                    group_path,
                    host_browser=task_browser,
                    append_revision=args.append_revision,
                    changed_only=args.changed_only,
                    sync_canvas=args.sync_canvas, rebuild_segments=rebuild, use_canvas_prompt=args.use_canvas_prompt,
                    capture_dir=capture_dir,
                )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except CanvasInventoryConflict as exc:
        print(json.dumps({'ok': False, 'error': str(exc), 'conflicts': exc.conflicts}, ensure_ascii=False))
        return 2
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def write_creative_cli(argv):
    parser = argparse.ArgumentParser(description='按本项目已采用原创视频提示词写入并回读红帧草稿（自动等待缩略图查重叠并拍三张验收图，不点击生成）')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--verify-only', action='store_true', help='只读打开画布等待缩略图加载、核验零重叠并输出全景/素材/草稿三张验收图')
    parser.add_argument('--capture-dir', type=Path, help='可选：验收截图输出目录（默认写入草稿回读目录 screenshots/）')
    parser.add_argument('--segments', action='append', help='仅配置指定段，逗号分隔，可重复；仍回读全片')
    args = parser.parse_args(argv)
    try:
        from scripts.core.redframe_creative import creative_creation_plan, creative_packet, verify_creative_canvas, write_creative

        project = args.project.resolve()
        capture_dir = args.capture_dir.resolve() if args.capture_dir else None
        if args.preflight:
            packet, canvas, entry = creative_packet(project)
            plan = creative_creation_plan(packet, canvas, entry)
            result = {
                'ok': True,
                'draft_count': len(plan['drafts']),
                'target_url': canvas['target_url'],
                'canvas_title': canvas['canvas_title'],
            }
        elif args.verify_only:
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser

            result = verify_creative_canvas(project, host_browser=task_browser, capture_dir=capture_dir)
        else:
            from scripts.core.revision_control import ensure_clean_repo_for_external_rework
            ensure_clean_repo_for_external_rework(project)
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser

            result = write_creative(project, host_browser=task_browser, capture_dir=capture_dir,
                                    **({"segments": args.segments} if args.segments else {}))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def rename_canvas_cli(argv, *, host_browser=None):
    from scripts.core.io import project_lock
    from scripts.core.project_kickoff import (
        CANVAS_COMPLETION_STATUSES,
        CANVAS_TITLE_METADATA_KEYS,
        REQUEST_PATH,
        default_product_category,
        format_canvas_title,
        parse_canvas_title,
        require_canvas_title,
        validate_kickoff,
    )
    from scripts.core.redframe_image_ui import image_browser_session

    parser = argparse.ArgumentParser(description='校验并同步红帧画布三段标题（如从 进行中/... 切换为 定稿/...）')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--canvas-title', help='完整三段标题，如 定稿/都在看我/碳酸')
    parser.add_argument('--completion-status', choices=CANVAS_COMPLETION_STATUSES, help='仅切换完成状况（进行中 或 定稿）')
    parser.add_argument('--content-summary', help='内容概括（根据视频内容开头提炼）')
    parser.add_argument('--category', help='产品品类简称，如 碳酸')
    parser.add_argument('--preflight', action='store_true', help='仅校验拟用标题，不打开浏览器或更新登记')
    args = parser.parse_args(argv)
    try:
        project = args.project.resolve(strict=True)
        kickoff = load_project_request(project).get('kickoff')
        if not kickoff or not isinstance(kickoff.get('canvas'), dict):
            raise ValueError('缺少项目开工画布配置')
        registered = kickoff['canvas']
        canvas = {key: value for key, value in registered.items() if key not in
                  (CANVAS_TITLE_METADATA_KEYS - {'canvas_title'})}
        validate_kickoff({**kickoff, 'canvas': canvas})
        if canvas.get('platform') != 'redframe' or not canvas.get('target_url') or not canvas.get('target_project_id'):
            raise ValueError('缺少红帧目标画布 URL 或 target_project_id')
        canvas_file = resolve_canvas_file(canvas)
        if args.canvas_title is not None or any(v is not None for v in (args.completion_status, args.content_summary, args.category)):
            if args.canvas_title is not None:
                parsed = parse_canvas_title(args.canvas_title)
                if (args.completion_status and args.completion_status != parsed['completion_status']) or (
                    args.content_summary and args.content_summary.strip() != parsed['content_summary']
                ) or (args.category and args.category.strip() != parsed['category']):
                    raise ValueError('--canvas-title 与分项参数不一致')
                next_title = parsed['canvas_title']
            else:
                prior = parse_canvas_title(canvas['canvas_title']) if canvas.get('canvas_title') else {}
                st = args.completion_status or prior.get('completion_status') or '进行中'
                summary = args.content_summary.strip() if args.content_summary is not None else prior.get('content_summary')
                cat = (
                    args.category.strip()
                    if args.category is not None
                    else (prior.get('category') or default_product_category(kickoff.get('product')))
                )
                if not summary or not cat:
                    raise ValueError('请提供完整 --canvas-title 或补齐 --content-summary 与 --category')
                next_title = format_canvas_title(completion_status=st, content_summary=summary, category=cat)
            canvas['canvas_title'] = next_title
        canvas_title = require_canvas_title(canvas)
        if args.preflight:
            print(json.dumps({
                'ok': True,
                'mode': 'preflight',
                'canvas_title': canvas_title,
                'target_url': canvas['target_url'],
                'target_project_id': canvas['target_project_id'], 'canvas_file': canvas_file,
            }, ensure_ascii=False))
            return 0
        if host_browser is None:
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser as host_browser
        with image_browser_session(
            host_browser,
            project_id=canvas['target_project_id'],
            canvas_url=canvas['target_url'], **canvas_file_kwargs(canvas_file),
        ) as ui:
            ui.close_dialog()
            ui.workspace.read_canvas()
            ui.ensure_canvas_title(canvas_title)
            ui.page.reload(wait_until='domcontentloaded', timeout=30_000)
            observed = ui.read_canvas_title()
            if observed != canvas_title:
                raise ValueError(f'刷新后红帧画布标题未持久化（期望 {canvas_title!r}，实测 {observed!r}）')
            ui.workspace.read_canvas()
        with project_lock(project):
            request = load_project_request(project)
            if request.get('kickoff', {}).get('canvas') != registered:
                raise ValueError('红帧改名期间，本地画布登记已变化，请重新核对')
            persisted = {**canvas, 'canvas_title': observed}
            if persisted != registered:
                request['kickoff']['canvas'] = persisted
                write_json(project / REQUEST_PATH, request)
        print(json.dumps({
            'ok': True,
            'canvas_title': observed,
            'target_url': canvas['target_url'],
            'target_project_id': canvas['target_project_id'], 'canvas_file': canvas_file,
        }, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError, ImageUIError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


def arrange_canvas_cli(argv, *, host_browser=None):
    from contextlib import ExitStack
    from scripts.core.redframe_draft_ui import (
        _label,
        _nodes,
        _position,
        _reload,
        plan_template_canvas_layout,
        probe_canvas_media_sizes,
        verify_and_capture_layout,
    )

    parser = argparse.ArgumentParser(description='按标准七框分组模版整理已登记红帧画布、核对内容无损并拍三张验收图')
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--capture-dir', type=Path, help='可选：验收截图输出目录（默认写入 06_视频/草稿回读/arrange-<canvas_file>/screenshots）')
    args = parser.parse_args(argv)
    try:
        project = args.project.resolve(strict=True)
        kickoff = load_project_request(project).get('kickoff')
        if not kickoff or not isinstance(kickoff.get('canvas'), dict):
            raise ValueError('缺少项目开工画布配置')
        canvas = kickoff['canvas']
        if canvas.get('platform') != 'redframe' or not canvas.get('target_url') or not canvas.get('target_project_id'):
            raise ValueError('项目画布不是红帧或缺少 target_url / target_project_id')
        url, project_id = canvas['target_url'], canvas['target_project_id']
        canvas_file = resolve_canvas_file(canvas)

        char_ids, scene_ids, prop_image_ids, action_video_ids, storyboard_ids = [], [], [], [], []
        draft_ids = None
        retired_ids = []
        local_hints = {}
        active_state_key = None

        receipt = load_draft_receipt(project)
        try:
            from scripts.core.redframe_creative import (
                _asset_bucket,
                _creative_state_key,
                _image_card_sizes,
                _media_kind,
                _video_card_sizes,
                creative_packet,
            )

            packet, _, _ = creative_packet(project, require_title=False)
            active_state_key = _creative_state_key(packet)
            c_state = receipt.get(active_state_key)
            if isinstance(c_state, dict):
                materials = {m['reference'][1:]: m for g in packet['groups'] for m in g['materials']}
                imgs = {k: m for k, m in materials.items() if _media_kind(m) == 'image'}
                vids = {k: m for k, m in materials.items() if _media_kind(m) == 'video'}
                amap = c_state.get('assets') or {}
                vmap = c_state.get('action_videos') or {}
                nmap = c_state.get('nodes') or {}
                char_ids = [amap[k] for k, m in imgs.items() if k in amap and _asset_bucket(k, m) == 'character']
                scene_ids = [amap[k] for k, m in imgs.items() if k in amap and _asset_bucket(k, m) == 'scene']
                prop_image_ids = [amap[k] for k, m in imgs.items() if k in amap and _asset_bucket(k, m) == 'prop']
                storyboard_ids = [amap[k] for k, m in imgs.items() if k in amap and _asset_bucket(k, m) == 'storyboard']
                action_video_ids = [vmap[k] for k in vids if k in vmap]
                if nmap:
                    draft_ids = [nmap[g['id']] for g in packet['groups'] if g['id'] in nmap]
                local_hints = _image_card_sizes(imgs, amap) | _video_card_sizes(vids, vmap)
        except Exception:
            active_state_key = None

        if draft_ids is None and isinstance(receipt.get('recreation'), dict):
            r_state = receipt['recreation']
            amap = r_state.get('assets') or {}
            nmap = r_state.get('nodes') or {}
            retired_ids = list(r_state.get('retired_nodes') or ())
            if nmap:
                draft_ids = list(nmap.values())
            for akey, aid in amap.items():
                if akey.startswith(('AST-CH-', '人物')) or '1×4' in akey or '1x4' in akey.lower():
                    char_ids.append(aid)
                elif akey.startswith(('AST-ENV-', 'AST-LOC-', '场景')):
                    scene_ids.append(aid)
                else:
                    prop_image_ids.append(aid)

        def _non_layout_signature(g):
            cards = sorted(
                (n.get('id'), n.get('type'), json.dumps(n.get('data') or {}, ensure_ascii=False, sort_keys=True))
                for n in (g.get('nodes') or [])
                if isinstance(n, dict) and n.get('type') != 'canvasGroup'
            )
            edges_sig = sorted(
                (e.get('id'), e.get('source'), e.get('sourceHandle'), e.get('target'), e.get('targetHandle'))
                for e in (g.get('edges') or []) if isinstance(e, dict)
            )
            return cards, edges_sig

        if host_browser is None:
            sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
            from headless_edge import task_browser as host_browser

        shot_dir = (
            args.capture_dir.resolve()
            if args.capture_dir is not None
            else (project / DELIVERY_RECEIPT.parent / '草稿回读' / f"arrange-{Path(canvas_file).stem}" / 'screenshots')
        )

        with draft_delivery_lock(project), ExitStack() as session:
            image_preloads = ExitStack()
            workspace = session.enter_context(open_workspace(
                host_browser, url, project_id, image_preload_scope=image_preloads,
                **canvas_file_kwargs(canvas_file),
            ))
            page = workspace.page
            page.set_viewport_size({'width': 2480, 'height': 1660})
            page.get_by_role('button', name='适应视图', exact=True).wait_for(timeout=60000)
            ui = RedframeVideoDraftUI(page, project_id, url, workspace=workspace)
            ui.close_dialog()

            before_graph = workspace.read_canvas()
            before_sig = _non_layout_signature(before_graph)
            hints = probe_canvas_media_sizes(workspace, before_graph, local_hints)
            plan, managed_assets = plan_template_canvas_layout(
                before_graph,
                char_ids=char_ids,
                scene_ids=scene_ids,
                prop_image_ids=prop_image_ids,
                action_video_ids=action_video_ids,
                storyboard_ids=storyboard_ids,
                draft_ids=draft_ids,
                retired_ids=retired_ids,
                size_hints=hints,
            )
            _position(ui, plan)
            image_preloads.close()
            _reload(ui)

            after_graph = workspace.read_canvas()
            if _non_layout_signature(after_graph) != before_sig:
                raise ValueError('排版期间卡片正文、媒体或连线意外变动')
            obs_nodes = _nodes(after_graph)
            img_wait_ids = {
                nid for nid, n in obs_nodes.items()
                if n.get('type') in {'remote-imageNode', 'remote-imageGenerationNode'} and _image_output_path(n)
            }
            active_draft_set = {
                nid for nid, gid in plan.parent_by_node.items() if gid == 'group-07-video-drafts'
            }
            asset_check_ids = set(managed_assets) or (set(plan.all_card_ids) - active_draft_set)
            label_map = {
                nid: str(_label(obs_nodes[nid]) or nid)
                for nid in plan.all_card_ids if nid in obs_nodes
            }
            layout_report = verify_and_capture_layout(
                page,
                asset_ids=asset_check_ids,
                image_ids=img_wait_ids,
                draft_ids=active_draft_set,
                label_map=label_map,
                capture_dir=shot_dir,
            )
            if active_state_key and isinstance(receipt.get(active_state_key), dict):
                receipt[active_state_key]['managed_assets'] = managed_assets
                receipt[active_state_key]['screenshots'] = layout_report['screenshots']
                write_json(project / DELIVERY_RECEIPT, receipt)

        print(json.dumps({
            'ok': True,
            'mode': 'arrange_canvas',
            'canvas_file': canvas_file,
            'group_count': len(plan.groups),
            'groups': [
                {'id': g['id'], 'label': g['data']['label'], 'position': g['position'], 'dimensions': g['dimensions']}
                for g in plan.groups
            ],
            'card_count': len(plan.all_card_ids),
            **layout_report,
        }, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError, ImageUIError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    if sys.argv[1:2] == ['finalize-new']:
        raise SystemExit(finalize_new_cli(sys.argv[2:]))
    if sys.argv[1:2] == ['resolve-creation']:
        raise SystemExit(resolve_creation_cli(sys.argv[2:]))
    if sys.argv[1:2] == ['write-recreation']:
        raise SystemExit(write_recreation_cli(sys.argv[2:]))
    if sys.argv[1:2] == ['write-creative']:
        raise SystemExit(write_creative_cli(sys.argv[2:]))
    if sys.argv[1:2] == ['arrange-canvas']:
        raise SystemExit(arrange_canvas_cli(sys.argv[2:]))
    if sys.argv[1:2] == ['rename-canvas']:
        raise SystemExit(rename_canvas_cli(sys.argv[2:]))
    raise SystemExit(main())
