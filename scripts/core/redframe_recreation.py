"""Validate and deliver director-free Redframe recreation draft groups."""

import json
import math
import re
from uuid import uuid4
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from itertools import combinations, permutations
from pathlib import Path

from .artifacts import artifact_is_adopted, digest, load_manifest, project_path
from .asset_refs import resolve_confirmed_images, resolve_final_images
from .depth_reference_review import check_depth_coverage, check_depth_group, check_depth_subclip, product_visible_frames
from .draft_delivery import DELIVERY_RECEIPT, draft_delivery_lock, load_draft_receipt
from .io import project_lock, read_json, write_json
from .media_types import MEDIA_EXTENSIONS
from .native_references import redframe_reference_labels
from .product_reference_pack import resolve_product_pack
from .project_kickoff import (
    CANVAS_TITLE_METADATA_KEYS, CANVAS_VARIANT_KEYS, canvas_file_kwargs, resolve_canvas_file,
    load_kickoff,
    load_project_request,
    parse_canvas_title,
    require_canvas_title,
)
from .project_state import load_project_state
from .recreation_assets import film_state_keys, matches_product_rendition, require_film_state
from .recreation_segments import (PLAN, PROMPTS, prompt_narrative_issue, require_segment_action, validate_prompt_sources,
                                  require_recreation_body, require_recreation_unfrozen, segment_reference_keys, segment_steps)
from .redframe_image_ui import _valid_face_certificate
from .redframe_workspace import NativeTag, _image_output_path, validated_canvas_file, video_generation_records


from .redframe_draft_ui import (
    _SEEDANCE_MODEL,
    _SEEDANCE_REFERENCE_MODES,
    RedframeVideoDraftUI,
    _aliases,
    canvas_nodes,
    _check_layout,
    _collect,
    _configure,
    _fit,
    _insert_references,
    _label,
    _media_kind,
    _native_content,
    _native_tokens,
    _nodes,
    _position,
    _read_images,
    read_image_hashes,
    fallback_card_size,
    _reload,
    _reuse_or_create,
    _serialize,
    _set_duration,
    _upload_video,
    _verify_parameters,
    _video_data,
    _wire_image_slots,
    open_workspace,
    plan_template_canvas_layout,
    probe_canvas_media_sizes,
    verify_and_capture_layout,
    layout_image_ids,
    world_position,
)

def _checked_path(project, relative, sha256):
    path = (project / relative).resolve()
    if not path.is_relative_to(project) or not path.is_file() or digest(path) != sha256:
        raise ValueError(f'复刻草稿来源路径或字节不符：{relative}')
    return path


def current_recreation_narrative(project):
    state = load_project_state(project)
    entries = [row for row in load_manifest(project)['artifacts']
               if row['logical_id'] == 'narrative.package' and row['artifact_id'] in state['current_artifacts']
               and artifact_is_adopted(row, state, project)]
    if len(entries) != 1:
        raise ValueError('复刻草稿须绑定本项目唯一已采用的编导稿')
    entry, = entries
    return entry, read_json(_checked_path(project, entry['path_or_url'], entry['checksum']))


def _inventory_canvas(project, receipt, group_canvas):
    kickoff = (load_project_request(project).get('kickoff') or {}).get('canvas') or {}
    canvas = {**kickoff, **{k: v for k, v in group_canvas.items() if k not in CANVAS_VARIANT_KEYS}}
    for field in ('target_url', 'target_project_id'):
        targets = {r[field] for r in (kickoff, group_canvas, receipt) if r.get(field)}
        if len(targets) != 1:
            raise ValueError(f'缺少画布地址或画布回执指向其他项目：{field}')
        canvas[field], = targets
    if any(c.get('platform', 'redframe') != 'redframe' for c in (kickoff, group_canvas)):
        raise ValueError('目标画布不是红帧')
    filename = resolve_canvas_file(canvas)
    if ('target_url' in receipt and validated_canvas_file(receipt.get('canvas_file')) != filename
            or 'canvas_file' in group_canvas and validated_canvas_file(group_canvas['canvas_file']) != filename):
        raise ValueError('分组稿或画布回执指向其他画布文件')
    return canvas


def recreation_groups(project, group_path, *, for_write=False, required_faces=None, inventory_only=False):
    """Bind exact user-selected groups to the current adopted narrative and clip plan."""
    if for_write:
        require_recreation_unfrozen(project, formal_delivery=True)
    group_path = group_path.resolve()
    if not group_path.is_relative_to(project):
        raise ValueError('分组稿须在当前项目内')
    groups = read_json(group_path)
    if inventory_only and not for_write:
        canvas = _inventory_canvas(project, load_draft_receipt(project), groups.get('canvas', {}))
        return {**groups, 'canvas': canvas}, canvas
    kickoff = load_kickoff(project)
    if kickoff['creation']['workflow'] != 'depth-guided-recreation':
        raise ValueError('当前项目未采用复刻线')
    canvas = kickoff['canvas']
    if not canvas.get('target_project_id') or not canvas.get('target_url'):
        raise ValueError('缺少目标画布地址或项目 ID')
    group_canvas = groups.get('canvas') or {}
    if canvas['platform'] != 'redframe' or any(
        group_canvas.get(k) != v for k, v in canvas.items() if k not in (CANVAS_TITLE_METADATA_KEYS | CANVAS_VARIANT_KEYS)
    ):
        raise ValueError('分组稿的画布和参数与开工决定不符')
    if ('canvas_file' in group_canvas
            and validated_canvas_file(group_canvas['canvas_file']) != resolve_canvas_file(canvas)):
        raise ValueError('分组稿的画布文件与开工决定不符')
    if for_write and 'redframe-ai.xmpaohong.com' in str(canvas.get('target_url', '')):
        canvas = {**canvas, 'canvas_title': require_canvas_title(canvas)}
    elif canvas.get('canvas_title') is not None:
        canvas = {**canvas, 'canvas_title': parse_canvas_title(canvas['canvas_title'])['canvas_title']}
    entry, narrative = current_recreation_narrative(project)
    if ((entry['artifact_id'], entry['revision'], entry['checksum'])
            != (groups['narrative_id'], groups['narrative_revision'], groups['narrative_sha256'])):
        raise ValueError('编导稿修订或字节已变化')
    if Path(groups['plan_path']) != PLAN or Path(groups['source_prompt_path']) != PROMPTS:
        raise ValueError('分组稿缺少本项目复刻分段与源提示词依赖')
    plan = read_json(_checked_path(project, PLAN, groups['plan_sha256']))
    source = read_json(_checked_path(project, PROMPTS, groups['source_prompt_sha256']))
    if issue := prompt_narrative_issue(source, entry):
        raise ValueError(issue)
    if source.get('plan_sha256') != groups['plan_sha256']:
        raise ValueError('复刻源提示词的 plan_sha256 与当前分段不符')
    validate_prompt_sources(source, plan, narrative)
    for step in segment_steps(project, narrative, entry, plan=plan, kickoff=kickoff):
        if step['action'] == 'director' or step['status'] == 'waiting':
            raise ValueError('复刻分段未就绪：' + step['reason'])
    saved = load_draft_receipt(project).get('recreation', {})
    delivery_plan = _with_delivered_supplements(project, groups, plan, saved, kickoff.get('product'))
    _validate_group_contents(project, groups, delivery_plan, narrative)
    locations = {a['asset_id'] for a in narrative.get('asset_requirements', []) if a['category'] == 'LOCATION'}
    faces = _require_appearance_outputs(project, plan, kickoff.get('product'), locations)
    if required_faces is not None:
        required_faces.update(faces)
    already_saved = (saved.get('phase') == 'after_refresh'
                     and saved.get('group_sha256') == digest(group_path)
                     and saved.get('group_path') == group_path.relative_to(project).as_posix())
    # A new plan needs the frame review even if someone removed every depth clip.
    needs_review = for_write or not already_saved
    windows = product_visible_frames(plan, required=needs_review)
    if needs_review:
        check_depth_coverage(plan, windows)
        for segment in plan['segments']:
            if segment['mode'] == 'depth' and segment.get('motion'):
                check_depth_subclip(project, plan, segment)
    if windows is not None:
        for group in groups['groups']:
            check_depth_group(delivery_plan, group, windows)
    return groups, canvas


def _with_delivered_supplements(project, packet, plan, saved, product):
    """Restore only scoped product references already present in verified native slots."""
    motions = packet.get('supplemental_product_motion', {})
    stills = packet.get('supplemental_product_stills', {})
    if not motions and not stills:
        return plan
    if (not product or product.get('product_usage') != 'real_use'
            or saved.get('phase') not in {'after_refresh', 'canvas_synced'}):
        raise ValueError('补充产品参考须登记进本版分段计划，或沿用本项目已回读的同段素材')
    baseline = read_json(_checked_path(project, saved['group_path'], saved['group_sha256']))
    baselines = [baseline]
    if 'supplement_source' in saved:
        prior = saved['supplement_source']
        if not prior:
            raise ValueError('画布同步未登记补充产品参考的来源与本段采用')
        baselines.append(read_json(_checked_path(project, prior['group_path'], prior['group_sha256'])))
    for version in baselines:
        if (version['narrative_sha256'] != packet['narrative_sha256'] or
                version.get('supplemental_product_motion', {}) != motions or
                version.get('supplemental_product_stills', {}) != stills):
            raise ValueError('新增或改版的产品参考须先登记来源与本段采用，不能套用旧回执')
    by_segment = {s: g for g in baseline['groups'] for s in g['source_segment_ids']}
    rows = {r['source_segment_id']: r for r in saved['rows']}
    resolved = deepcopy(plan)
    segments = {s['id']: s for s in resolved['segments']}
    approved = saved.get('scoped_product_still_revision', {})
    for sid in motions.keys() | stills.keys():
        segment = segments[sid]
        if segment['mode'] not in {'product', 'product-display'}:
            raise ValueError(f'{sid} 的补充参考超出产品段')
        group = by_segment[sid]
        if group['id'] not in rows:
            raise ValueError(f'{sid} 缺少补充产品素材的实况回读，请先登记到分段计划')
        row = rows[group['id']]
        if row['node_id'] != saved['nodes'][group['id']]:
            raise ValueError(f'{sid} 的补充产品参考回执与草稿节点不符')
        media = dict(zip(group['reference_keys'], row['ordered_media'], strict=True))
        materials = {m['reference'][1:]: m for m in group['materials']}
        extra = [*motions.get(sid, []), *stills.get(sid, {})]
        for key in extra:
            material, observed = materials[key], media[key]
            if sid not in material['uses_by_source_segment'] or observed['sha256'] != material['sha256']:
                raise ValueError(f'{sid} 的补充产品参考缺同段原件回读：{key}')
            if key in stills.get(sid, {}):
                record = stills[sid][key]
                source = {k: v for k, v in record.items() if k not in {'path', 'sha256'}}
                if (key in plan['references'] or approved.get('phase') != 'after_refresh' or
                        approved.get('segment_id') != sid or approved.get('provenance') != source or
                        not source.get('use_approval') or not source.get('image_approval') or
                        saved['assets'].get(key) != observed['node_id'] or
                        approved.get('source_card_id') != observed['node_id'] or
                        record['sha256'] != approved.get('sha256') or record['sha256'] != material['sha256'] or
                        source.get('product_id') != product['product_id']):
                    raise ValueError(f'{sid} 的产品补图缺少同图同段采用依据：{key}')
                pack = resolve_product_pack({**product, 'reference_pack_revision': source['pack_revision'],
                                             'reference_pack_sha256': source['pack_sha256']})
                if not any(r['id'] == source['product_reference_id'] and r['role'] == 'state' and
                           r['sha256'] == source['source_sha256'] == record['sha256'] and
                           r.get('user_confirmation', {}).get('decision_ref') == source['image_approval']
                           for r in pack['references']):
                    raise ValueError(f'{sid} 的产品补图与已确认锁版原件不符：{key}')
                resolved['references'][key] = {'path': record['path'], 'sha256': record['sha256'], 'role': 'appearance'}
            elif (plan['references'][key]['role'] != 'product' or material['role'] != 'product' or
                  plan['references'][key]['sha256'] != observed['sha256']):
                raise ValueError(f'{sid} 的补充动作参考不是计划内的同款实操：{key}')
    return resolved


def _validate_group_contents(project, packet, plan, narrative):
    groups = packet['groups']
    segments = {row['id']: row for row in plan['segments']}
    lines = {row['dialogue_id']: row['text'] for row in narrative['dialogues']}
    fps = plan['fps']
    if fps != packet['fps'] or [s for g in groups for s in g['source_segment_ids']] != list(segments):
        raise ValueError('分组必须按原序恰好覆盖全部源段')
    if any(len({g[k] for g in groups}) != len(groups) for k in ('node_name', 'id')):
        raise ValueError('复刻草稿名称或编号重复')
    checked = set()
    for group in groups:
        rows = [segments[ident] for ident in group['source_segment_ids']]
        expected = list(dict.fromkeys(key for row in rows for key in segment_reference_keys(row)))
        for row in rows:
            for key in [*packet.get('supplemental_product_motion', {}).get(row['id'], []),
                        *packet.get('supplemental_product_stills', {}).get(row['id'], {})]:
                if key not in expected:
                    expected.append(key)
        dialogue_ids = [line for row in rows for line in row['dialogue_ids']]
        frames = [rows[0]['frames'][0], rows[-1]['frames'][1]]
        duration = (frames[1] - frames[0]) / fps
        if (group['id'] != '+'.join(row['id'].removeprefix('SEG-') if i else row['id'] for i, row in enumerate(rows))
                or group['source_frames'] != frames or group['reference_keys'] != expected
                or group['dialogue_ids'] != dialogue_ids
                or group['generate_duration_seconds'] != math.ceil(duration) or not 4 <= duration <= 30):
            raise ValueError(f"{group['id']} 的原片范围、对白、素材顺序或生成时长不符")
        if [row['reference'] for row in group['materials']] != ['@' + key for key in expected]:
            raise ValueError(f"{group['id']} 的素材槽不符")
        require_recreation_body(group['id'], group['prompt'], expected, dialogue_ids, lines)
        for row in rows:
            require_segment_action(row, plan, group['prompt'])
        for key, material in zip(expected, group['materials'], strict=True):
            ref = plan['references'][key]
            uses = [row['id'] for row in rows if key in segment_reference_keys(row)
                    or key in packet.get('supplemental_product_motion', {}).get(row['id'], [])
                    or key in packet.get('supplemental_product_stills', {}).get(row['id'], {})]
            if material.get('uses_by_source_segment') != uses:
                raise ValueError(f'{key} 缺少准确的镜段用途')
            _media_kind(material)
            if any(material[field] != ref[field] for field in ('path', 'sha256', 'role')):
                raise ValueError(f'{key} 与原复刻计划不符')
            if key not in checked:
                _checked_path(project, ref['path'], ref['sha256'])
                checked.add(key)



def _require_appearance_outputs(project, plan, product, locations=()):
    pack = resolve_product_pack(product) if product and product['mode'] != 'none' else None
    product_images = {row['sha256']: row for row in (pack or {}).get('references', [])
                      if row['role'] in {'packaging', 'material', 'state'}}
    appearance = dict.fromkeys(key for row in plan['segments'] for key in segment_reference_keys(row)
                               if key in row['appearance'] or _media_kind({'path': plan['references'][key]['path']}) == 'image')
    bundle = plan.get('product_pack') or {}
    custom_packaging = set()
    if (not pack and product and product.get('mode') != 'none'
            and bundle.get('product_id') == product.get('product_id') and bundle.get('source')):
        evidence = bundle['source']
        _checked_path(project, evidence['path'], evidence['sha256'])
        custom_packaging.update(bundle.get('packaging', []))
    face_cards = film_state_keys(plan)
    bindings = {}
    missing = []
    for key in appearance:
        ref = plan['references'][key]
        if key not in face_cards and (ref['sha256'] in product_images or key in custom_packaging):
            continue
        if key not in face_cards and ('lossless_product_source_sha256' in ref or 'resized_product_source_sha256' in ref):
            path = _checked_path(project, ref['path'], ref['sha256'])
            if path.stat().st_size >= 8_000_000 or not matches_product_rendition(project, ref, product_images):
                raise ValueError(f'{key} 须小于8 MB，且为与锁定原图逐像素一致的 WebP 或锁定膜态图的等比缩小 PNG')
            continue
        if not ref.get('asset_id') or not ref.get('output_id'):
            missing.append(key)
            continue
        bindings[key] = f"{ref['asset_id']}@{ref['output_id']}"
    if missing:
        raise ValueError('复刻外观参考缺少正式资产输出绑定：' + '、'.join(missing))
    if len(set(bindings.values())) != len(bindings):
        raise ValueError('同一正式资产输出只能登记一个复刻参考名')
    outputs = resolve_final_images(project, [binding for key, binding in bindings.items() if key not in face_cards])
    portrait_bindings = {}
    for key in face_cards:
        ref = plan['references'][key]
        portrait = ref.get('headshot_output_id')
        if not portrait or ref['sha256'] in product_images or key in custom_packaging:
            raise ValueError(f'{key} 须为从本角色大头照生成的独立上脸膜态图')
        portrait_bindings[key] = f"{ref.get('headshot_asset_id', ref['asset_id'])}@{portrait}"
    if face_cards:
        requests = dict.fromkeys([*(bindings[key] for key in face_cards), *portrait_bindings.values()])
        outputs.update(resolve_confirmed_images(project, list(requests)))
    for key, binding in bindings.items():
        ref = plan['references'][key]
        output = outputs[binding]
        if (Path(output['path']).resolve() != (project / ref['path']).resolve()
                or output['sha256'] != ref['sha256']):
            raise ValueError(f'{key} 与已确认资产 {binding} 的文件或字节不符')

        if ref["asset_id"] in locations or output.get("output_kind") in {"环境", "场景母图"}:
            review = ref.get("scene_review") or {}
            if (review.get("framing") != "广角全景" or
                    not all(isinstance(review.get(k), str) and review[k].strip()
                            for k in ("living_detail", "product_placement"))):
                raise ValueError(f"{key} 须核对广角全景、具体生活痕迹及台面产品摆放（无产品写明）")
        if key in face_cards:
            require_film_state(key, ref, output, outputs[portrait_bindings[key]])
    return face_cards | {key for key, binding in bindings.items() if outputs[binding].get("requires_face_certification")}



def _revision_scope(project, packet, previous):
    """Compare exact group content against the last refreshed packet."""
    if previous.get('phase') not in {'after_refresh', 'canvas_synced'}:
        raise ValueError('局部另建须有上一版已刷新回读的完整草稿')
    baseline = read_json(_checked_path(project, previous['group_path'], previous['group_sha256']))
    prior = {g['id']: g for g in baseline['groups']}
    rows = {r['source_segment_id']: r for r in previous['rows']}
    if (len(prior) != len(baseline['groups']) or set(prior) != set(rows) or
            any(previous['nodes'].get(k) != rows[k]['node_id'] for k in prior)):
        raise ValueError('上一版分组与节点回读不一致')
    changed, unchanged, replaced = [], {}, []
    for group in packet['groups']:
        ident = group['id']
        old = prior.get(ident)
        copied = old is not None and group == old
        previous_id = group.get('previous_id', ident)
        if old is not None and old.get('previous_id') == group.get('previous_id'):
            previous_id = ident
        replaced.append(previous_id)
        if copied:
            unchanged[ident] = rows[ident]
        else:
            changed.append(group)
    if len(set(g['id'] for g in packet['groups'])) != len(packet['groups']) or sorted(replaced) != sorted(prior):
        raise ValueError('局部另建必须准确覆盖上一版分组；改段号须声明 previous_id')
    return changed, unchanged, prior


def selected_rebuild_groups(groups, requested):
    requested = set(requested)
    known = {key for g in groups for key in [g['id'], *g['source_segment_ids']]}
    if requested - known:
        raise ValueError('未知重建段号：' + '、'.join(sorted(requested - known)))
    return [g['id'] for g in groups if requested.intersection([g['id'], *g['source_segment_ids']])]


class CanvasInventoryConflict(ValueError):
    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__('画布有多个对应节点，请明确删留：' + '、'.join(c['name'] for c in conflicts))


def _match_canvas_ids(nodes, expected, registered, types, ignored=(), *, alternatives=None, conflicts=None):
    result = {}
    for key, name in expected.items():
        ident = registered.get(key)
        matches = {ident} if ident in nodes else set()
        if alternatives:
            matches.update(i for i in alternatives.get(key, ()) if i in nodes)
        for i in matches:
            if nodes[i]['type'] not in types:
                raise ValueError(f'{name} 已登记节点类型不符：{i}')
        if not matches or conflicts is not None:
            suffix = re.compile(re.escape(name) + r'(?:｜(?:重建-)?[0-9a-f]{12})?')
            matches.update(i for i, n in nodes.items() if n['type'] in types and i not in ignored
                           and suffix.fullmatch(_label(n) or ''))
        if len(matches) > 1:
            candidates = []
            for i in sorted(matches):
                node = nodes[i]
                data = node['data']
                candidates.append(dict(id=i, name=_label(node), type=node['type'],
                                       status=data.get('status') or ('有生成记录' if video_generation_records(data)
                                                                     else '无生成记录')))
            conflict = dict(key=key, name=name, candidates=candidates)
            if conflicts is None:
                raise CanvasInventoryConflict([conflict])
            conflicts.append(conflict)
            continue
        if not matches:
            continue
        ident, = matches
        if ident in result.values():
            raise ValueError(f'{name} 与其他段或素材重复认领节点：{ident}')
        result[key] = ident
    return result


def _source_body(group, node, graph, assets, slots):
    """Recover editable text and rebind each native mark by its actual media identity."""
    data = node['data']
    body = data.get('prompt')
    if not isinstance(body, str) or not body.strip():
        raise ValueError(f"{group['id']} 画布正文为空")
    rich_marks = []
    if data.get('promptModel'):
        rich_lines = []
        for line in data['promptModel']:
            parts = []
            for token in line:
                if token['type'] == 'Custom':
                    (_, mark), = NativeTag(token['html']).refs
                    rich_marks.append(mark)
                    parts.append(mark)
                elif token['type'] == 'Write' and isinstance(token.get('text'), str):
                    parts.append(token['text'])
                else:
                    raise ValueError(f"{group['id']} 画布富文本含无法回读的内容")
            rich_lines.append(''.join(parts))
        if '\n'.join(rich_lines).replace('\ufeff', '') != body.replace('\ufeff', ''):
            raise ValueError(f"{group['id']} 画布正文与富文本不同步，请先保存网页编辑")
    tokens = _native_tokens(data)
    if not tokens and '{{ref ' not in body:
        return body
    aliases = {}
    for material in group['materials']:
        key = material['reference'][1:]
        if _media_kind(material) == 'image':
            src = assets.get(key)
            candidates = [identity for identity in tokens if identity[0] == src]
            if not any(e['source'] == src and e['sourceHandle'] == 'image' and e['target'] == node['id']
                       and e['targetHandle'] == 'in' for e in graph['edges']):
                raise ValueError(f"{key} 缺少对应源卡连线")
        else:
            candidates = [(node['id'], slot['media_id']) for slot in slots
                          if slot['status'] == 200 and slot['sha256'] == material['sha256']
                          and slot['media_id'] == material.get('prior_media_id', slot['media_id'])
                          and (node['id'], slot['media_id']) in tokens]
        if len(candidates) != 1:
            raise ValueError(f"{key} 无法唯一映射原生引用")
        mark = tokens[candidates[0]][0]
        if mark in aliases:
            raise ValueError(f"{key} 画布引用编号重复")
        aliases[mark] = '@' + key
    marks = re.findall(r'\{\{ref \d+\}\}', body)
    if marks != rich_marks or set(marks) != set(aliases):
        raise ValueError(f"{group['id']} 画布正文与原生引用实体不一致")
    return re.sub(r'\{\{ref \d+\}\}', lambda m: aliases[m[0]], body).replace('\ufeff', '')


def _depth_references(group):
    return [{key: material[key] for key in ('reference', 'sha256', 'uses_by_source_segment')}
            for material in group.get('materials', []) if material.get('role') == 'depth']


def _source_depth_by_node(project, state):
    saved = dict(state.get('source_depth_by_node', {}))
    if project is None or not state.get('group_path') or not state.get('group_sha256'):
        return saved
    try:
        baseline = read_json(_checked_path(project, state['group_path'], state['group_sha256']))
    except (ValueError, OSError):
        return saved
    observed = {row.get('source_segment_id'): row for row in state.get('rows', [])}
    for group in baseline['groups']:
        row = observed.get(group['id'])
        if row and len(row.get('ordered_media', [])) == len(group.get('materials', [])):
            if all(material['sha256'] == media['sha256']
                   for material, media in zip(group['materials'], row['ordered_media'])):
                saved.setdefault(row['node_id'], _depth_references(group))
    return saved


def _legacy_depth_for_node(group, prior_row, assets):
    """Recover one replaced slot from an earlier ordered readback of this node."""
    materials, prior_media = group['materials'], prior_row.get('ordered_media', [])
    if any(not {'role', 'reference', 'path', 'sha256', 'uses_by_source_segment'} <= material.keys()
           for material in materials):
        return []
    references = _depth_references(group)
    if len(materials) != len(prior_media) or len(references) != 1:
        return []
    node_id = prior_row['node_id']
    depth = []
    for material, media in zip(materials, prior_media, strict=True):
        if material['role'] == 'depth':
            if (media.get('node_id') != node_id or not isinstance(media.get('media_id'), str)
                    or not media['media_id'] or not re.fullmatch(r'[a-f0-9]{64}', media.get('sha256') or '')):
                return []
            depth.append({**references[0], 'sha256': media['sha256'], 'media_id': media['media_id']})
        else:
            source = assets.get(material['reference'][1:]) if _media_kind(material) == 'image' else node_id
            if (source, material['sha256']) != (media.get('node_id'), media.get('sha256')):
                return []
    return depth


def _prior_depth_group(group, prior_refs):
    materials = []
    for material in group['materials']:
        matches = []
        if material.get('role') == 'depth':
            matches = [ref for ref in prior_refs if ref['reference'] == material['reference']]
            if not matches:
                matches = [ref for ref in prior_refs if ref['uses_by_source_segment'] == material['uses_by_source_segment']]
            if len(matches) > 1:
                raise ValueError(f"{group['id']} 原深度槽映射不唯一，先核原节点")
        if matches:
            prior, = matches
            material = {**material, 'sha256': prior['sha256']}
            if 'media_id' in prior:
                material['prior_media_id'] = prior['media_id']
        materials.append(material)
    return {**group, 'materials': materials}


def _sync_inventory(workspace, receipt, packet, source, faces, *, manual=False, project=None):
    graph = workspace.read_canvas()
    if not isinstance(graph.get('nodes'), list) or not isinstance(graph.get('edges'), list):
        raise ValueError('画布实况不完整')
    nodes = canvas_nodes(graph)
    state = receipt.get('recreation', {})
    alternatives = {'nodes': {}, 'assets': {}}
    conflicts = [] if manual else None
    pending = receipt.get('recreation_pending') or (state if state.get('creating') else {})
    if pending:
        # Explicit manual reconciliation also resolves an interrupted revision. If both
        # alternatives survive, the operator's choice cannot be inferred.
        for field in ('assets', 'nodes'):
            candidates = alternatives[field]
            for key, ident in pending.get(field, {}).items():
                candidates[key] = {ident}
            marker = pending.get('creating', {})
            if marker.get('field') == field:
                ident = marker.get('observed_id')
                if ident in nodes:
                    candidates.setdefault(marker['key'], set()).add(ident)
                elif not ident:
                    new_ids = nodes.keys() - set(marker['before_ids'])
                    named = [i for i in new_ids if _label(nodes[i]) == marker['name']]
                    if named:
                        candidates.setdefault(marker['key'], set()).update(named)
                    elif new_ids:
                        raise ValueError(f"创建结果不明，须先核对画布：{marker['name']}")
    retired = set(state.get('retired_nodes', []))
    historical = state.get('previous')
    while historical:
        retired.update(historical.get('nodes', {}).values())
        historical = historical.get('previous')
    pack = receipt.get('product_pack', {}).get('packaging', {})
    groups = packet['groups']
    if not groups:
        raise ValueError('缺少可对齐的复刻分组')
    names = {g['id']: g.get('node_name') or g['id'] for g in groups}
    if len(names) != len(groups) or len(set(names.values())) != len(names):
        raise ValueError('复刻草稿名称或编号重复')
    materials = {m['reference'][1:]: m for g in groups for m in g.get('materials', []) if _media_kind(m) == 'image'}
    known_assets = {**{k: r['node_id'] for k, r in pack.items()}, **state.get('assets', {})}
    asset_keys = set(materials)
    if manual:
        asset_keys.update(known_assets)
        asset_keys.update(alternatives['assets'])
        for key, record in pack.items():
            alternatives['assets'].setdefault(key, set()).add(record['node_id'])
    assets = _match_canvas_ids(nodes, {k: '1:1参考｜' + k for k in sorted(asset_keys)}, known_assets,
                               {'remote-imageNode', 'remote-imageGenerationNode'},
                               alternatives=alternatives['assets'], conflicts=conflicts)
    known_drafts = state.get('nodes', {})
    registered = {g['id']: known_drafts.get(g['id']) or known_drafts.get(g.get('previous_id'))
                  for g in groups}
    if manual:
        for row in state.get('rows', []):
            alternatives['nodes'].setdefault(row.get('source_segment_id'), set()).add(row.get('node_id'))
        segments = receipt.get('segments', {})
        for group in groups:
            ids = alternatives['nodes'].setdefault(group['id'], set())
            for sid in group.get('source_segment_ids', [group['id']]):
                ids.add(segments.get(sid, {}).get('node_id'))
    active = _match_canvas_ids(nodes, names, registered, {'remote-videoGenerationNode'}, () if manual else retired,
                               alternatives=alternatives['nodes'], conflicts=conflicts)
    if conflicts:
        raise CanvasInventoryConflict(conflicts)
    expected_hashes = {k: m['sha256'] for k, m in {**pack, **materials}.items() if m.get('sha256')}
    ids = dict.fromkeys(i for k, i in assets.items() if k in expected_hashes)
    hashes = read_image_hashes(workspace, [nodes[i] for i in ids])
    for key in assets.keys() & expected_hashes.keys():
        if hashes.get(assets[key]) != expected_hashes[key]:
            raise ValueError(f'{key} 同名素材卡实际字节与分组稿不符')
    retired.difference_update(active.values())
    # Missing or unfinished nodes are legitimate inventory. Only observed native slots earn a delivery row.
    rows, incomplete = [], {}
    source_depth = _source_depth_by_node(project, state)
    saved_rows = {row.get('node_id'): row for row in state.get('rows', [])}
    resumable = {}
    slots = workspace.digest_slots([nodes[i] for i in active.values()])
    for group in packet['groups']:
        sid = group['id']
        if sid not in active:
            continue
        ident = active[sid]
        draft = nodes[ident]['data']
        if (not video_generation_records(draft) and not str(draft.get('prompt') or '').strip('\ufeff \t\r\n')
                and not any(part.get('type') != 'Write' or str(part.get('text') or '').strip('\ufeff \t\r\n')
                            for line in draft.get('promptModel') or [] for part in line)):
            resumable[sid] = ident
            incomplete[sid] = '草稿正文为空，续用原节点'
            continue
        try:
            if ('source_segment_ids' not in group or 'materials' not in group
                    or group.get('reference_keys') != [m['reference'][1:] for m in group['materials']]
                    or any('uses_by_source_segment' not in m or 'role' not in m for m in group['materials'])):
                raise ValueError('缺少分组素材或源段信息，仅登记实况节点')
            for key in faces.intersection(group['reference_keys']):
                node = nodes[assets[key]]
                if not _valid_face_certificate(node['data'].get('faceCertification'), _image_output_path(node), hashes[node['id']]):
                    raise ValueError(f'{key} 缺本图认证')
            data, _, _, ordered = _collect(group, ident, graph, assets, slots[ident], read_source=True)
            _verify_parameters(data, group['generate_duration_seconds'], packet['canvas'], populated=True)
            prompt, parameters, mentions = _native_content(ident, data, ordered,
                list(map(_media_kind, group['materials'])), _reference_models(), linked=True, read_source=True)
            rows.append(dict(source_segment_id=sid, node_id=ident, prompt=prompt, parameters=parameters,
                             native_mentions=mentions, ordered_media=ordered, position=nodes[ident]['position']))
            source_depth[ident] = _depth_references(group)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            incomplete[sid] = str(exc)
            if (ident not in source_depth and known_drafts.get(sid) == ident
                    and (prior_row := saved_rows.get(ident)) and 'materials' in group):
                recovered = _legacy_depth_for_node(group, prior_row, state.get('assets', {}))
                if recovered:
                    source_depth[ident] = recovered
    if workspace.read_canvas() != graph:
        raise ValueError('对齐期间画布已变化，请重新同步')
    state = {**state, **source, 'phase': 'canvas_synced', 'nodes': active, 'assets': assets, 'rows': rows,
             'incomplete': incomplete, 'resumable': resumable, 'retired_nodes': sorted(retired),
             'source_depth_by_node': {ident: source_depth[ident] for ident in active.values() if ident in source_depth}}
    if 'video_assets' in state:
        state['video_assets'] = {k: i for k, i in state['video_assets'].items() if i in nodes}
    for field in ('creating', 'screenshots', 'readback_path'):
        state.pop(field, None)
    receipt.pop('recreation_pending', None)
    receipt.update(recreation=state, phase='canvas_synced')
    if packet.get('plan_sha256'):
        receipt['plan_sha256'] = packet['plan_sha256']
    if 'product_pack' in receipt:
        receipt['product_pack']['packaging'] = {
            k: {**v, 'node_id': assets[k], 'sha256': hashes[assets[k]]} if k in assets else v for k, v in pack.items()
            if k in assets or (k not in materials and v['node_id'] in nodes)}
    receipt['segments'] = _product_delivery_rows(packet, rows, receipt.get('product_pack', {}).get('packaging', {}))
    receipt.setdefault('video_draft_preparation', {}).update(status='canvas_synced', written_video_nodes=len(rows))
    return state


def _reference_models():
    return {'reference': ('Seedance 2.5', {'providerId': _SEEDANCE_MODEL[0], 'modelId': _SEEDANCE_MODEL[1],
                                           'mode': _SEEDANCE_REFERENCE_MODES})}


def _prepare_rebuild(project, workspace, packet, plan, groups, previous, state, use_canvas_prompt):
    graph = workspace.read_canvas()
    old_nodes = canvas_nodes(graph)
    old = [old_nodes[previous['nodes'][g['id']]] for g in groups]
    slots = workspace.digest_slots(old) if use_canvas_prompt else {}
    rewritten = []
    names = state.setdefault('rebuild_names', {})
    for group in groups:
        key = group['id']
        node = old_nodes[previous['nodes'][key]]
        if video_generation_records(node['data']) and not use_canvas_prompt:
            raise ValueError(f'{key} 已生成，须用 --rebuild-segment --use-canvas-prompt')
        source_group = _prior_depth_group(group, previous.get('source_depth_by_node', {}).get(node['id'], []))
        body = _source_body(source_group, node, graph, previous['assets'], slots[node['id']]) if use_canvas_prompt else group['prompt']
        rewritten.append({**group, 'prompt': body})
        names.setdefault(key, group['node_name'] + '｜重建-' + uuid4().hex[:12])
    if use_canvas_prompt:
        # Validate the actual editable text before creating anything.
        entry, narrative = current_recreation_narrative(project)
        if entry['checksum'] != packet['narrative_sha256']:
            raise ValueError('读取画布期间编导稿已变化')
        live_groups = {g['id']: g for g in rewritten}
        live_packet = {**packet, 'groups': [live_groups.get(g['id'], g) for g in packet['groups']]}
        delivery_plan = _with_delivered_supplements(project, packet, plan, previous, load_kickoff(project).get('product'))
        _validate_group_contents(project, live_packet, delivery_plan, narrative)
        for group in rewritten:
            check_depth_group(delivery_plan, group, product_visible_frames(plan, required=True))
    return rewritten, old


def _receipt_inventory_groups(state, segments):
    rows = {r['source_segment_id']: r for r in state.get('rows', []) if r.get('source_segment_id')}
    groups = []
    covered = set()
    for sid in dict.fromkeys([*state.get('nodes', {}), *rows, *state.get('missing_groups', [])]):
        first, *rest = sid.split('+')
        row = rows.get(sid, {})
        sources = row.get('source_segment_ids') or [first, *('SEG-' + part for part in rest)]
        groups.append({**row, 'id': sid, 'source_segment_ids': sources})
        covered.update(sources)
    groups.extend({'id': sid, 'source_segment_ids': [sid]} for sid in segments if sid not in covered)
    return groups


def _sync_recreation_canvas(project, group_path, receipt, host_browser):
    state = receipt.get('recreation', {})
    pending = receipt.get('recreation_pending') or {}
    implicit_path = group_path is None
    if implicit_path:
        group_path = project / (pending.get('group_path') or state.get('group_path') or '06_视频/红帧分组稿_1比1.json')
    path = group_path.resolve()
    if not path.is_relative_to(project):
        raise ValueError('分组稿须在当前项目内')
    source = {}
    if path.is_file() or not implicit_path:
        source = {'group_path': path.relative_to(project).as_posix(), 'group_sha256': digest(path)}
        packet, canvas = recreation_groups(project, path, inventory_only=True)
        if pending and any(pending.get(k) != v for k, v in source.items()):
            raise ValueError('请用未完成修订对应的分组稿同步画布')
    else:
        # A receipt can identify live nodes even when its group manuscript is no longer available.
        if pending:
            raise ValueError('请用未完成修订对应的分组稿同步画布')
        canvas = _inventory_canvas(project, receipt, {})
        packet = {'groups': _receipt_inventory_groups(state, receipt.get('segments', {})), 'canvas': canvas}
    url, project_id = canvas['target_url'], canvas['target_project_id']
    with open_workspace(host_browser, url, project_id, **canvas_file_kwargs(resolve_canvas_file(canvas))) as workspace:
        synced = _sync_inventory(workspace, receipt, packet, source, set(), manual=True, project=project)
    if source and digest(path) != source['group_sha256']:
        raise ValueError('对齐期间分组稿已变化，请重新同步')
    # Live evidence can rebind nodes, but cannot authorize a new supplemental product reference.
    if 'supplement_source' not in state:
        previous_source = {k: state.get(k) for k in ('group_path', 'group_sha256')}
        if state.get('phase') not in {'after_refresh', 'canvas_synced'} or not all(previous_source.values()):
            synced['supplement_source'] = None
        elif source and source != previous_source:
            synced['supplement_source'] = previous_source
    missing = [g['id'] for g in packet['groups'] if g['id'] not in synced['nodes']]
    if not source:
        synced['missing_groups'] = missing
    else:
        synced.pop('missing_groups', None)
    receipt.update(target_url=url, target_project_id=project_id, canvas_file=resolve_canvas_file(canvas))
    write_json(project / DELIVERY_RECEIPT, receipt)
    return {'ok': True, 'mode': 'sync_canvas', 'written_draft_count': 0, 'nodes': synced['nodes'],
            'assets': synced['assets'], 'incomplete': synced['incomplete'],
            'missing_groups': missing, 'receipt_path': str(project / DELIVERY_RECEIPT)}


def write_recreation(project, group_path, *, host_browser, append_revision=False, changed_only=False, capture_dir=None,
                     sync_canvas=False, rebuild_segments=(), use_canvas_prompt=False):
    """Save native drafts for one exact recreation batch. Never submit generation."""

    project = project.resolve()
    required_faces = set()
    if changed_only and not append_revision:
        raise ValueError('局部另建须使用 --append-revision')
    if use_canvas_prompt and not rebuild_segments:
        raise ValueError('--use-canvas-prompt 须配合 --rebuild-segment')
    if (sync_canvas or rebuild_segments) and append_revision:
        raise ValueError('画布对齐或重建与 --append-revision 分开执行')
    if sync_canvas and rebuild_segments:
        raise ValueError('--sync-canvas 与 --rebuild-segment 请分开执行')
    with (nullcontext() if sync_canvas else project_lock(project)), draft_delivery_lock(project), ExitStack() as session:
        if sync_canvas:
            return _sync_recreation_canvas(project, group_path, load_draft_receipt(project), host_browser)
        source = {'group_path': str(group_path.resolve().relative_to(project)), 'group_sha256': digest(group_path)}
        packet, canvas = recreation_groups(project, group_path, for_write=True, required_faces=required_faces)
        if digest(group_path) != source['group_sha256']:
            raise ValueError('预检期间分组稿已变化')
        all_groups = packet['groups']
        url, project_id = canvas['target_url'], canvas['target_project_id']
        canvas_file = resolve_canvas_file(canvas)
        receipt = load_draft_receipt(project)
        previous = receipt.get('recreation', {})
        pending = receipt.get('recreation_pending')
        if ((receipt.get('target_url', url), receipt.get('target_project_id', project_id)) != (url, project_id)
                or 'target_url' in receipt and validated_canvas_file(receipt.get('canvas_file')) != canvas_file):
            raise ValueError('画布回执指向其他项目或画布文件')
        targets = selected_rebuild_groups(all_groups, rebuild_segments) if rebuild_segments else []
        scoped = bool(targets or (previous.get('phase') == 'canvas_synced'
                                 and (not append_revision or previous.get('group_sha256') == source['group_sha256'])))
        if pending:
            if (any(pending.get(key) != value for key, value in source.items())
                    or pending.get('rebuild_segments', []) != targets
                    or pending.get('use_canvas_prompt', False) != use_canvas_prompt
                    or pending.get('changed_only', False) != changed_only
                    or not (append_revision or scoped)):
                raise ValueError('请先按原文件和写入范围恢复未完成的复刻修订')
        same_source = all(previous.get(key) == value for key, value in source.items())
        if not pending and not scoped and previous.get('phase') == 'after_refresh' and same_source:
            return {'ok': True, 'draft_count': len(all_groups), 'written_draft_count': 0,
                    'receipt_path': str(project / DELIVERY_RECEIPT)}
        if scoped and previous.get('group_sha256') and not same_source:
            raise ValueError('同步或重建须使用原分组稿，换版请用 --append-revision')

        def save():
            write_json(project / DELIVERY_RECEIPT, receipt)

        image_preloads = ExitStack()
        workspace = None
        receipt.update(target_url=url, target_project_id=project_id, canvas_file=canvas_file)
        if scoped and not pending:
            workspace = session.enter_context(open_workspace(
                host_browser, url, project_id, image_preload_scope=image_preloads,
                **canvas_file_kwargs(resolve_canvas_file(canvas))))
            previous = _sync_inventory(workspace, receipt, packet, source, required_faces, project=project)
        groups, unchanged_rows, prior = all_groups, {}, {}
        if changed_only and not scoped:
            groups, unchanged_rows, prior = _revision_scope(project, packet, previous)
            if not groups:
                return {'ok': True, 'draft_count': len(all_groups), 'written_draft_count': 0,
                        'receipt_path': str(project / DELIVERY_RECEIPT)}
        if scoped:
            groups = [g for g in all_groups if (g['id'] in targets if targets else
                      g['id'] not in previous['nodes'] or g['id'] in previous.get('resumable', {}))]
            if not groups:
                save()
                return {'ok': True, 'draft_count': len(previous['nodes']), 'written_draft_count': 0,
                        'incomplete': previous.get('incomplete', {}), 'receipt_path': str(project / DELIVERY_RECEIPT)}
            if targets and set(targets) - previous['nodes'].keys():
                raise ValueError('待重建段缺少当前画布节点，请先 --sync-canvas 核对删留')
        prior_hashes = {m['reference'][1:]: m['sha256'] for g in prior.values() for m in g['materials']}
        prior_names = {g['node_name'] for g in prior.values()}
        materials = {m['reference'][1:]: m for group in groups for m in group['materials']}
        images = {key: m for key, m in materials.items() if _media_kind(m) == 'image'}
        reused_assets = {key for key in previous.get('assets', {}) if key in images and
                         (not changed_only or prior_hashes.get(key) == images[key]['sha256'])}
        if scoped or (append_revision and previous.get('group_sha256') != source['group_sha256']):
            state = receipt.setdefault('recreation_pending', {
                **source, 'changed_only': changed_only,
                'nodes': {g['id']: previous['resumable'][g['id']] for g in groups
                          if scoped and not targets and g['id'] in previous.get('resumable', {})},
                'assets': {key: node for key, node in previous.get('assets', {}).items() if key in reused_assets},
            })
        else:
            state = receipt.setdefault('recreation', {**source, 'nodes': {}, 'assets': {}})
        is_new_revision = state is receipt.get('recreation_pending')
        reuse_previous_layout = is_new_revision or state.get('append_revision', False)
        if not reuse_previous_layout:
            reused_assets = set()
        if any(state.get(key) != value for key, value in source.items()):
            raise ValueError('原画布已绑定其他分组稿；请沿原修订和节点办理返修')

        plan = read_json(_checked_path(project, PLAN, packet['plan_sha256']))
        bundle = plan.get('product_pack') or {}
        pack_receipt = receipt.get('product_pack', {})
        if pack_receipt and pack_receipt.get('product_id') != bundle.get('product_id'):
            raise ValueError('原画布的产品包与本版分段不符')
        if workspace is None:
            workspace = session.enter_context(open_workspace(
                host_browser, url, project_id, image_preload_scope=image_preloads,
                **canvas_file_kwargs(resolve_canvas_file(canvas))))
        if is_new_revision and not scoped:
            live_nodes = canvas_nodes(workspace.read_canvas())
            for group in groups:
                old_id = previous.get('nodes', {}).get(group.get('previous_id', group['id']))
                if old_id in live_nodes and video_generation_records(live_nodes[old_id]['data']):
                    raise ValueError(f"{group['id']} 原节点已生成；先用新版分组稿 --sync-canvas，再用 "
                                     "--rebuild-segment --use-canvas-prompt 回读手改正文另建")
        if scoped:
            state.update(rebuild_segments=targets, use_canvas_prompt=use_canvas_prompt)
        if targets:
            groups, old = _prepare_rebuild(project, workspace, packet, plan, groups, previous, state, use_canvas_prompt)
        page = workspace.page
        page.set_viewport_size({'width': 2480, 'height': 1660})
        page.get_by_role('button', name='适应视图', exact=True).wait_for(timeout=60000)
        ui = RedframeVideoDraftUI(page, project_id, url, workspace=workspace)
        ui.close_dialog()
        if host_browser is not None or 'redframe-ai.xmpaohong.com' in str(url) or canvas.get('canvas_title') is not None:
            canvas_title = require_canvas_title(canvas)
            observed_canvas_title = (
                ui.ensure_canvas_title(canvas_title) if hasattr(ui, 'ensure_canvas_title') else canvas_title
            )
            receipt['canvas_title'] = observed_canvas_title
            state['canvas_title'] = observed_canvas_title
        existing_pack = pack_receipt.get('packaging', {})
        for key, asset in existing_pack.items():
            if key in images:
                if asset['sha256'] != images[key]['sha256']:
                    raise ValueError(f'原产品素材已换版：{key}')
                state['assets'][key] = asset['node_id']
        # Resume the pending native object first, without creating its replacement.
        order = list(images)
        if state.get('creating', {}).get('field') == 'assets':
            key = state['creating']['key']
            order.remove(key)
            order.insert(0, key)
        created_any_asset = False
        for key in order:
            if key in existing_pack or key in reused_assets:
                continue
            was_known = key in state['assets']
            path = project / images[key]['path']
            name = '1:1参考｜' + key
            if changed_only and key in prior_hashes and prior_hashes[key] != images[key]['sha256']:
                name += '｜' + images[key]['sha256'][:12]
            ident = _reuse_or_create(ui, state, 'assets', key, name,
                                     lambda x, y: ui.upload_source(path, x, y), save,
                                     expected_hash=images[key]['sha256'], reload_after_rename=False)
            if not was_known:
                created_any_asset = True
            print('素材卡', key, ident, flush=True)
        if created_any_asset:
            _reload(ui)
        graph = workspace.read_canvas()
        nodes = _nodes(graph)
        used_images = [nodes[state['assets'][key]] for key in images]
        image_checks = _read_images(ui, used_images)
        if any(image_checks[state['assets'][key]] != material['sha256'] for key, material in images.items()):
            raise ValueError('源素材卡的实际字节与分组稿不符')
        def _recreation_template_plan(cur_graph):
            merged_assets = {**previous.get('assets', {}), **state.get('assets', {})}
            c_ids, s_ids, p_ids = [], [], []
            for akey, aid in merged_assets.items():
                mat_path = str((images.get(akey) or {}).get('path') or '')
                if (
                    (akey in required_faces and '膜态' not in akey and '上脸' not in akey and '膜态' not in mat_path)
                    or akey.startswith(('AST-CH-', '人物'))
                    or '1×4' in akey or '1x4' in akey.lower()
                    or '1×4' in mat_path or '1x4' in mat_path.lower()
                ):
                    c_ids.append(aid)
                elif akey.startswith(('AST-ENV-', 'AST-LOC-', '场景')) or any(
                    tok in akey for tok in ('长廊', '办公室', '客厅', '前厅', '卧室', '环境')
                ):
                    s_ids.append(aid)
                else:
                    p_ids.append(aid)
            merged_nodes = {**previous.get('nodes', {}), **state.get('nodes', {})}
            d_ids = [merged_nodes[g['id']] for g in all_groups if g['id'] in merged_nodes]
            ret_ids = list(set(previous.get('retired_nodes', [])) | set(state.get('retired_nodes', [])))
            hints = probe_canvas_media_sizes(workspace, cur_graph)
            plan_pos, _ = plan_template_canvas_layout(
                cur_graph,
                char_ids=c_ids,
                scene_ids=s_ids,
                prop_image_ids=p_ids,
                draft_ids=d_ids,
                retired_ids=ret_ids,
                size_hints=hints,
            )
            return plan_pos

        if targets:
            new_asset_ids = [state['assets'][k] for k in images if k not in existing_pack and k not in reused_assets]
            moving = set(new_asset_ids) | set(state['nodes'].values())
            # Group containers carry absolute bounds; their children use relative positions.
            fixed = [n for n in nodes.values() if n['id'] not in moving and not n.get('parentNode')]
            y = max((n['position']['y'] + (n.get('dimensions', {}).get('height') or fallback_card_size(n)[1])
                     for n in fixed), default=50) + 220
            asset_positions = {}
            hints = probe_canvas_media_sizes(workspace, graph)
            for start in range(0, len(new_asset_ids), 4):
                x, height = 720, 0
                for ident in new_asset_ids[start:start + 4]:
                    w, h = fallback_card_size(nodes[ident])
                    hw, hh = hints.get(ident, (0, 0))
                    asset_positions[ident] = (x, y)
                    x += max(w, hw) + 48
                    height = max(height, h, hh)
                y += height + 48
        else:
            asset_positions = _recreation_template_plan(graph)
        _position(ui, asset_positions)
        attempts = receipt.setdefault("face_certification_attempts", {})
        for key in sorted(required_faces.intersection(images)):
            ident = state["assets"][key]
            ui.ensure_face_certification(ident, images[key]["sha256"], attempts, save,
                                         verified_source=(_image_output_path(nodes[ident]), image_checks[ident]))
        created_any_node = False
        for group in groups:
            was_known = group['id'] in state['nodes']
            name, key = group['node_name'], group['id']
            if targets:
                name = state['rebuild_names'][key]
            elif scoped and key in previous.get('resumable', {}):
                name = _label(_nodes(workspace.read_canvas())[state['nodes'][key]])
            elif name in prior_names:
                name += '｜' + source['group_sha256'][:12]
            ident = _reuse_or_create(ui, state, 'nodes', key, name,
                                     lambda x, y: ui._new_node(x, y, menu_name='视频',
                                                              generation_kind='remote-videoGenerationNode'),
                                     save, reload_after_rename=False)
            if not was_known:
                created_any_node = True
            print('草稿节点', key, ident, flush=True)
        if created_any_node:
            _reload(ui)
        placement_raw = workspace.read_canvas()
        placement_graph = canvas_nodes(placement_raw)
        for ident in state['nodes'].values():
            _video_data(placement_graph[ident])
        if targets:
            moving = set(state['nodes'].values())
            right = max(float(n['position']['x']) + float(n.get('dimensions', {}).get('width') or 420)
                        for ident, n in placement_graph.items() if ident not in moving and not n.get('parentNode'))
            draft_positions = {state['nodes'][g['id']]: (right + 220 + i * 550,
                               world_position(placement_graph, previous['nodes'][g['id']])[1])
                               for i, g in enumerate(groups)}
        else:
            draft_positions = _recreation_template_plan(placement_raw)
        _position(ui, draft_positions)
        _wire_image_slots(ui, groups, state)
        for group in groups:
            ident = state['nodes'][group['id']]
            _configure(ui, group, ident, state['assets'], project, canvas)
            print('已绑定原生素材', group['id'], flush=True)
        graph = workspace.read_canvas()
        staged = deepcopy(graph)
        observed = _nodes(graph)
        if use_canvas_prompt and any(observed.get(node['id'], {}).get('data') != node['data'] for node in old):
            raise ValueError('重建期间原节点正文或素材发生变化，请用相同参数重试')
        next_nodes = _nodes(staged)
        slots = workspace.digest_slots([observed[ident] for ident in state['nodes'].values()])
        for group in groups:
            ident = state['nodes'][group['id']]
            _, identities, tokens, _ = _collect(group, ident, graph, state['assets'], slots[ident])
            prompt, rich = _serialize(group, identities, tokens)
            next_nodes[ident]['data'].update(prompt=prompt, promptModel=rich)
        if graph != staged:
            workspace.write_canvas(graph, staged)
        _reload(ui)
        graph = workspace.read_canvas()
        observed = _nodes(graph)
        slots = workspace.digest_slots([observed[ident] for ident in state['nodes'].values()])
        checked = _read_images(ui, [observed[state['assets'][key]] for key in images])
        if any(checked[state['assets'][key]] != material['sha256'] for key, material in images.items()):
            raise ValueError('刷新后图片源卡字节变化')
        for key in sorted(required_faces.intersection(images)):
            node = observed[state['assets'][key]]
            cert = node['data'].get('faceCertification')
            if not _valid_face_certificate(cert, _image_output_path(node), images[key]['sha256']):
                raise ValueError(f'刷新后人物源卡缺本图认证：{key}')
        models = _reference_models()
        rows = []
        source_depth = previous.get('source_depth_by_node', {}).copy() if changed_only or scoped else {}
        for group in groups:
            ident = state['nodes'][group['id']]
            data, _, _, ordered = _collect(group, ident, graph, state['assets'], slots[ident])
            _verify_parameters(data, group['generate_duration_seconds'], canvas, populated=True)
            if (data['prompt'], data['promptModel']) != (next_nodes[ident]['data']['prompt'],
                                                       next_nodes[ident]['data']['promptModel']):
                raise ValueError(f'刷新后正文或引用结构发生变化：{ident}')
            prompt, parameters, mentions = _native_content(ident, data, ordered,
                list(map(_media_kind, group['materials'])), models, linked=True)
            labels = redframe_reference_labels(map(_media_kind, group['materials']))
            label_by_key = dict(zip(group['reference_keys'], labels, strict=True))
            expected = _aliases(label_by_key).sub(lambda m: label_by_key[m[0][1:]], group['prompt'])
            if prompt != expected or len(mentions) < len(ordered):
                raise ValueError(f'刷新后的原生正文、引用或素材身份核对失败：{ident}')
            rows.append({'source_segment_id': group['id'], 'node_id': ident, 'parameters': parameters,
                         'ordered_media': ordered, 'native_mentions': mentions, 'prompt': prompt,
                         'position': observed[ident]['position']})
            source_depth[ident] = _depth_references(group)
            print('刷新回读', group['id'], len(ordered), flush=True)
        _fit(ui)
        rb_rel = (DELIVERY_RECEIPT.parent / '草稿回读' / f"recreation-{source['group_sha256'][:12]}").as_posix()
        shot_dir = Path(capture_dir) if capture_dir is not None else (project / rb_rel / 'screenshots')
        if changed_only and not scoped:
            new_rows = {row['source_segment_id']: row for row in rows}
            rows = [new_rows.get(group['id']) or unchanged_rows[group['id']] for group in all_groups]
            state['nodes'] = {row['source_segment_id']: row['node_id'] for row in rows}
            state['assets'] = {**previous['assets'], **state['assets']}
        if scoped:
            refreshed = {row['source_segment_id']: row for row in previous.get('rows', []) + rows}
            rows = [refreshed[g['id']] for g in all_groups if g['id'] in refreshed]
            state['nodes'] = {**previous['nodes'], **state['nodes']}
            state['assets'] = {**previous['assets'], **state['assets']}
            state['retired_nodes'] = sorted(set(previous.get('retired_nodes', [])) |
                                            {previous['nodes'][key] for key in targets})
            state['incomplete'] = {k: v for k, v in previous.get('incomplete', {}).items() if k not in refreshed}
            state['resumable'] = {k: v for k, v in previous.get('resumable', {}).items() if k not in refreshed}
        label_map = (
            {v: k for k, v in state['assets'].items()}
            | {v: k for k, v in state['nodes'].items()}
        )
        delivery_drafts = {state['nodes'][group['id']] for group in groups}
        required, optional = layout_image_ids(graph, delivery_drafts, {state['assets'][key] for key in images})
        image_preloads.close()
        _reload(ui)
        layout_report = verify_and_capture_layout(
            page,
            asset_ids=set(state['assets'].values()),
            required_image_ids=required,
            optional_image_ids=optional,
            canvas_nodes_by_id=observed,
            draft_ids=set(state['nodes'].values()),
            label_map=label_map,
            capture_dir=shot_dir,
        )
        if digest(group_path) != source['group_sha256'] or digest(project / PLAN) != packet['plan_sha256']:
            raise ValueError('草稿写入期间本地分组稿或分段计划已变更，保留待核节点')
        state.update(phase='after_refresh', rows=rows, readback_path=rb_rel, screenshots=layout_report['screenshots'],
                     source_depth_by_node={i: source_depth[i] for i in state['nodes'].values() if i in source_depth})
        if scoped and len(rows) != len(all_groups):
            state['phase'] = 'canvas_synced'
        if is_new_revision:
            state['append_revision'] = True
            if not scoped:
                state['previous'] = previous
            for key in ('face_certification', 'film_png_certification_attempt', 'product_image_size_repair', 'scoped_product_still_revision'):
                if key in previous:
                    state[key] = previous[key]
            receipt['recreation'] = receipt.pop('recreation_pending')
        receipt['phase'] = state['phase']
        receipt['plan_sha256'] = packet['plan_sha256']
        if bundle:
            packaging = {
                key: {'node_id': state['assets'][key], 'sha256': material['sha256']}
                for key, material in images.items() if key in bundle['packaging']
            }
            receipt['product_pack'] = {
                'product_id': bundle['product_id'], 'packaging': {**existing_pack, **packaging},
            }
        receipt['segments'] = _product_delivery_rows(packet, rows, receipt.get('product_pack', {}).get('packaging', {}))
        receipt.setdefault('video_draft_preparation', {}).update(
            status='saved_and_read_back' if state['phase'] == 'after_refresh' else 'canvas_synced',
            written_video_nodes=len(rows))
        receipt['video_draft_preparation'].pop('blocker', None)
        save()
        return {
            'ok': True,
            'draft_count': len(rows),
            'written_draft_count': len(groups),
            'phase': state['phase'],
            'incomplete': state.get('incomplete', {}),
            'missing_groups': [g['id'] for g in all_groups if g['id'] not in state['nodes']],
            'receipt_path': str(project / DELIVERY_RECEIPT),
            **layout_report,
        }


def verify_recreation_canvas(project, group_path=None, *, host_browser, capture_dir=None):
    project = Path(project).resolve()
    receipt = load_draft_receipt(project)
    state = receipt.get('recreation')
    if not isinstance(state, dict) or not state.get('nodes'):
        raise ValueError('未找到已写入画布的复刻草稿回执（receipt.recreation），请先运行 write-recreation')
    canvas = _inventory_canvas(project, receipt, {})
    url, project_id = canvas['target_url'], canvas['target_project_id']
    rb_rel = state.get('readback_path') or (DELIVERY_RECEIPT.parent / '草稿回读' / 'verify-recreation').as_posix()
    shot_dir = Path(capture_dir) if capture_dir is not None else (project / rb_rel / 'screenshots')
    label_map = (
        {v: k for k, v in (state.get('assets') or {}).items()}
        | {v: k for k, v in (state.get('nodes') or {}).items()}
    )

    def _graph_signature(g):
        ns = sorted(
            (n.get('id'), n.get('type'), round(float((n.get('position') or {}).get('x', 0)), 1),
             round(float((n.get('position') or {}).get('y', 0)), 1), (n.get('data') or {}).get('label'),
             (n.get('data') or {}).get('prompt'))
            for n in (g.get('nodes') or []) if isinstance(n, dict)
        )
        es = sorted(
            (e.get('source'), e.get('target'), e.get('sourceHandle'), e.get('targetHandle'))
            for e in (g.get('edges') or []) if isinstance(e, dict)
        )
        return (ns, es)

    with open_workspace(host_browser, url, project_id, **canvas_file_kwargs(resolve_canvas_file(canvas))) as workspace:
        before_graph = workspace.read_canvas()
        before_sig = _graph_signature(before_graph)
        obs_nodes = _nodes(before_graph)
        asset_ids = set((state.get('assets') or {}).values())
        draft_ids = set(state["nodes"].values())
        required, optional = layout_image_ids(before_graph, draft_ids)
        layout_report = verify_and_capture_layout(
            workspace.page,
            asset_ids=asset_ids,
            required_image_ids=required,
            optional_image_ids=optional,
            canvas_nodes_by_id=obs_nodes,
            draft_ids=draft_ids,
            label_map=label_map,
            capture_dir=shot_dir,
        )
        after_sig = _graph_signature(workspace.read_canvas())
        if before_sig != after_sig:
            raise ValueError('只读截图核验期间画布节点位置、标题正文或连线意外变动')
    return {
        'ok': True,
        'mode': 'verify_only',
        'group_path': str(group_path) if group_path else state.get('group_path'),
        **layout_report,
    }



def _product_delivery_rows(packet, observed, packaging):
    """Keep the ordinary product handoff keyed to its original source segment."""
    by_id = {row['source_segment_id']: row for row in observed}
    output = {}
    for group in packet['groups']:
        if group['id'] not in by_id:
            continue
        actual = by_id[group['id']]
        identities = dict(zip(group['reference_keys'], actual['ordered_media'], strict=True))
        for source_id in group['source_segment_ids']:
            relevant = [m['reference'][1:] for m in group['materials']
                        if source_id in m['uses_by_source_segment'] and (m['role'] == 'product' or
                                                                        m['reference'][1:] in packaging)]
            if relevant:
                output[source_id] = {'node_id': actual['node_id'],
                                     'reference_identities': {key: identities[key] for key in relevant},
                                     'verified_product_inputs': {key: identities[key]['sha256'] for key in relevant}}
    return output
