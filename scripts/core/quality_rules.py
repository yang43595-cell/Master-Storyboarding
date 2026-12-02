"""Pure lower-L2 quality, packaging, duration, scene-state, and audio validation rules."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .segment_planner import (
    asset_kind,
    classify_framing_tier,
    evaluate_same_scene_seam,
    narrative_asset_categories,
    same_space_seam,
)
from .media_types import MEDIA_EXTENSIONS
from .prompt_body import (
    dialogue_comparison_text,
    reference_shot_ids,
    source_shot_ids,
    submitted_prompt_body,
)

IMAGE_ASPECTS = ('identity_wardrobe', 'hands_support', 'product_geometry',
                 'ownership', 'space_objects', 'product_phase', 'boundary_state')
DRAFT_ASPECTS = ('action_chain', 'persistent_objects', 'state_boundaries',
                 'framing', 'timing', 'reference_conflicts', 'packaging_identity')
PACKAGING_ASPECTS = ('shape_proportions', 'opening_structure', 'color_marks', 'product_version')
_PROMPT_TIMECODE = re.compile(r'^\s*\d+(?:\.\d+)?\s*[-–—至]\s*\d+(?:\.\d+)?\s*秒\s*[:：]\s*')
_REF_TAG_RE = re.compile(r'(?:[（(]\s*)?@(?:图片|视频)\d+(?:\s*[）)])?')
_SHOT_PREFIX_RE = re.compile(r'^\s*(?:\[|【)\s*(?:镜头|镜|Shot)\s*\d+[^\]】]*(?:\]|】)\s*[:：]?\s*', re.IGNORECASE)


def _normalize_visual_clause(text):
    cleaned = _PROMPT_TIMECODE.sub('', _SHOT_PREFIX_RE.sub('', text.strip()))
    cleaned = _REF_TAG_RE.sub('', cleaned)
    return re.sub(r'\s+', '', cleaned).strip('。；;，,、')


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _file(root, record, allowed_roots=(), *, file_digest=None):
    if not isinstance(record, dict) or not _text(record.get('path')):
        raise ValueError('quality_evidence: 缺少准确证据文件路径')
    root = Path(root).resolve()
    path = (root / record['path']).resolve()
    if not any(path.is_relative_to(r) for r in (root, *map(lambda p: Path(p).resolve(), allowed_roots))) or not path.is_file():
        raise ValueError('quality_evidence: 证据文件缺失或越出项目：' + record['path'])
    actual = hashlib.sha256(path.read_bytes()).hexdigest() if file_digest is None else file_digest(path)
    if record.get('sha256') != actual:
        raise ValueError('quality_evidence: 文件指纹已变化或缺失：' + record['path'])
    return path


def _observations(evidence, aspects):
    if not isinstance(evidence, dict):
        raise ValueError('quality_evidence: 缺少本版本、本用途的检查；可继续候选，不能据此放行')
    if evidence.get('status') != 'pass':
        raise ValueError('quality_evidence: fail/unknown/未核不得作为活动参考或生成放行依据')
    if not _text(evidence.get('observer')) or not _text(evidence.get('checked_at')):
        raise ValueError('quality_evidence: 缺检查者或带时区检查时间')
    try:
        instant = datetime.fromisoformat(evidence['checked_at'].replace('Z', '+00:00'))
        if instant.tzinfo is None:
            raise ValueError()
    except ValueError as exc:
        raise ValueError('quality_evidence: 检查时间须含时区') from exc
    checks = evidence.get('checks')
    if not isinstance(checks, dict) or set(checks) != set(aspects):
        raise ValueError('quality_evidence: 检查范围不完整：' + ', '.join(aspects))
    for aspect, check in checks.items():
        if not isinstance(check, dict) or check.get('result') not in {'pass', 'not_applicable'}:
            raise ValueError('quality_evidence: 未通过检查项：' + aspect)
        if not _text(check.get('observation')) or not _text(check.get('locator')):
            raise ValueError('quality_evidence: 缺具体观察及来源位置：' + aspect)
    # Text is an assertion, never proof that a person/agent actually inspected it.


def image_use(reference, shot_ids):
    use = {'source_shot_ids': sorted(shot_ids),
            'roles': sorted(reference.get('roles', [reference.get('role')])),
            'entity_ids': sorted(reference.get('entity_ids', [])),
            'state_id': reference.get('state_id')}
    if 'endpoint_observations' in reference:
        use['endpoint_observations'] = copy.deepcopy(reference['endpoint_observations'])
    if 'product_reference' in reference:
        use['product_reference'] = copy.deepcopy(reference['product_reference'])
    return use


def draft_binding(draft):
    """Bind exact native submission fields; excludes evidence to avoid recursion."""
    return {key: value for key, value in draft.items() if key != 'quality_evidence'}


def validate_draft_evidence(draft, packaging_requirements=()):
    evidence = draft.get('quality_evidence')
    _observations(evidence, DRAFT_ASPECTS)
    if evidence.get('input_sha256') != fingerprint(draft_binding(draft)):
        raise ValueError('quality_evidence: 正文、参数或有序引用已变化；旧检查失效')
    validate_packaging_scope(draft, packaging_requirements)
    return {'verification': 'evidence_consistency_only', 'visual_quality_verified': False}


def product_identity(product):
    """Exact product variant OR explicitly bounded visible-artwork identity.

    Artwork byte revision is never a physical SKU/batch. Unknown applicability
    cannot use the bounded branch; selected source requirements still compare
    the complete identity and cannot be downgraded by the downstream draft.
    """
    import re
    if not isinstance(product, dict) or not _text(product.get('product_id')):
        raise ValueError('packaging: 缺明确商品身份')
    bounded = {'packaging_reference_revision', 'physical_variant'}
    if bounded & set(product):
        revision, variant = product.get('packaging_reference_revision'), product.get('physical_variant')
        if ('sku' in product or 'version' in product or not _text(product.get('product_name'))
                or not isinstance(revision, dict) or set(revision) != {'sha256'}
                or not isinstance(revision['sha256'], str) or not re.fullmatch(r'[a-f0-9]{64}', revision['sha256'])
                or not isinstance(variant, dict) or set(variant) != {'status', 'scope', 'basis'}
                or variant['status'] != 'not_applicable' or variant['scope'] != 'visible_packaging_only'
                or not isinstance(variant['basis'], dict)):
            raise ValueError('packaging: 可见包装范围须有准确原件版本及物理变体不适用依据，不能混填/猜测SKU')
        basis = variant['basis']
        opened_interior = (isinstance(basis.get('visible_faces'), list)
                           and 'opened_interior' in basis['visible_faces'])
        excluded = ['back_face', 'formula_or_specification', 'efficacy_claims',
                    'opening_process' if opened_interior else 'opened_packaging']
        if (set(basis) != {'source', 'source_shot_ids', 'rationale', 'visible_faces', 'excluded_uses'}
                or not isinstance(basis['source'], dict) or set(basis['source']) != {'path', 'sha256'}
                or not _text(basis['source']['path']) or not isinstance(basis['source']['sha256'], str)
                or not re.fullmatch(r'[a-f0-9]{64}', basis['source']['sha256'])
                or not _text(basis['rationale'])
                or not isinstance(basis['source_shot_ids'], list) or not basis['source_shot_ids']
                or not all(_text(v) for v in basis['source_shot_ids'])
                or len(set(basis['source_shot_ids'])) != len(basis['source_shot_ids'])
                or not isinstance(basis['visible_faces'], list) or not basis['visible_faces']
                or not all(v in {'front', 'top', 'right', 'left', 'opened_interior'} for v in basis['visible_faces'])
                or len(set(basis['visible_faces'])) != len(basis['visible_faces'])
                or not (opened_interior or 'front' in basis['visible_faces'])
                or not isinstance(basis['excluded_uses'], list)
                or sorted(basis['excluded_uses']) != sorted(excluded)):
            raise ValueError('packaging: 物理变体不适用须绑定来源字节、镜号和有限可见面用途')
        return {key: product[key] for key in ('product_id', 'product_name', 'packaging_reference_revision', 'physical_variant')}
    if any(not _text(product.get(key)) for key in ('sku', 'version')):
        raise ValueError('packaging: 缺本镜目标商品/SKU/版本；未知不能等同物理变体不适用')
    return {key: product[key] for key in ('product_id', 'sku', 'version')}


def validate_product_reference(root, product, *, allowed_roots=(), file_digest=None):
    """Byte-bound declared identity, not an inference of SKU from pixels."""
    if (not isinstance(product, dict) or product.get('reference_role') != 'packaging'
            or not _text(product.get('evidence'))
            or not isinstance(product.get('coverage'), list)
            or set(product['coverage']) != set(PACKAGING_ASPECTS)):
        raise ValueError('packaging: 缺明确商品/SKU/版本、来源依据或完整包装覆盖')
    identity = product_identity(product)
    _file(root, product.get('source'), allowed_roots, file_digest=file_digest)
    if 'physical_variant' in identity:
        _file(root, identity['physical_variant']['basis']['source'], allowed_roots, file_digest=file_digest)
    if ('packaging_reference_revision' in identity
            and identity['packaging_reference_revision']['sha256'] != product['source']['sha256']):
        raise ValueError('packaging: 包装原件版本与实际来源字节不一致')


def validate_registered_product_reference(root, reference, artifact, *, allowed_roots=(), file_digest=None):
    declared, registered = reference.get('product_reference'), artifact.get('product_reference')
    if any(isinstance(p, dict) and p.get('reference_role') == 'packaging' for p in (declared, registered)):
        if declared != registered:
            raise ValueError('packaging: 引用商品/SKU/版本与当前已登记来源不符，正确hash不能替代')
        validate_product_reference(root, registered, allowed_roots=allowed_roots, file_digest=file_digest)


def validate_packaging_scope(draft, requirements=()):
    """Explicit assessment on the existing QA; no box-name classifier.

    Omission is not a no-packaging decision. A truthful source/visual inventory
    remains the reviewer's job; this code cannot discover an undeclared object.
    """
    check = (draft.get('quality_evidence') or {}).get('checks', {}).get('packaging_identity')
    if not isinstance(check, dict) or check.get('scope') not in {'none', 'present'}:
        raise ValueError('packaging: 缺本段明确包装归属盘点；旧动作/草稿QA不能晋升')
    items = check.get('items')
    if not isinstance(items, list) or (check['scope'] == 'none') != (items == []):
        raise ValueError('packaging: 包装检查范围与逐项声明不符')
    if check['scope'] == 'none' and check.get('result') != 'not_applicable':
        raise ValueError('packaging: 无包装仅记不适用，不报包装还原通过')
    packaging_refs = [r for r in draft.get('reference_checks', []) if isinstance(r, dict)
                      and isinstance(r.get('product_reference'), dict)
                      and r['product_reference'].get('reference_role') == 'packaging']
    if check['scope'] == 'none' and packaging_refs:
        raise ValueError('packaging: 声明无包装但活动引用明确用于包装，须核对盘点')
    if items and check.get('result') != 'pass':
        raise ValueError('packaging: 出镜包装必须逐项核对，不能标不适用')
    by_entity = {}
    shots = source_shot_ids(draft)
    if requirements and not shots:
        raise ValueError('packaging: 来源含包装要求但本段缺准确镜号，不能跳过')
    prompt = submitted_prompt_body(draft)
    for item in items:
        if (not isinstance(item, dict) or not _text(item.get('entity_id'))
                or item['entity_id'] in by_entity or not _text(item.get('source_basis'))
                or item.get('classification') not in {'ordinary_prop', 'product'}
                or not isinstance(item.get('source_shot_ids'), list) or not item['source_shot_ids']
                or not set(item['source_shot_ids']) <= set(shots)):
            raise ValueError('packaging: 未知/缺失归属、来源或镜号不能作为包装通过')
        by_entity[item['entity_id']] = item
        if item['classification'] == 'ordinary_prop':
            if item.get('product_reference') or item.get('prompt_claim') != 'ordinary_prop':
                raise ValueError('packaging: 普通道具声明与商品要求冲突')
            continue
        target = item.get('product_reference')
        target_identity = product_identity(target)
        if ('physical_variant' in target_identity
                and not set(item['source_shot_ids']) <= set(target_identity['physical_variant']['basis']['source_shot_ids'])):
            raise ValueError('packaging: 可见包装不适用依据未覆盖本镜用途')
        quote = item.get('prompt_quote')
        if item.get('prompt_claim') != 'product' or not _text(quote) or quote not in prompt:
            raise ValueError('packaging: 正文排除商品或缺准确逐字商品用途核对')
        # Bounded known contradiction in the quoted decision, not inference
        # from the word box. Other semantic contradictions require real review.
        import re
        if re.search(r'(?:不认定为|不把.{0,40}确定为|不属于|不是).{0,40}(?:商品|产品)', quote):
            raise ValueError('packaging: 正文排除商品身份与商品还原要求冲突')
        refs = [r for r in draft.get('reference_checks', []) if isinstance(r, dict)
                and item['entity_id'] in r.get('entity_ids', [])
                and isinstance(r.get('product_reference'), dict)
                and r['product_reference'].get('reference_role') == 'packaging'
                and product_identity(r['product_reference']) == target_identity
                and 'appearance' in r.get('roles', [r.get('role')]) and r.get('kind') == 'image']
        if not refs:
            raise ValueError('packaging: 有序引用虽一致但未覆盖本镜准确商品包装')
        covered = set()
        for ref in refs:
            used = set(reference_shot_ids(ref, draft))
            if not used <= set(shots):
                raise ValueError('packaging: 包装引用镜号越出当前段')
            covered.update(used)
        if not set(item['source_shot_ids']) <= covered:
            raise ValueError('packaging: 准确商品包装参考未覆盖所需镜号')
    # A composite image may contain people and ordinary props as well as the
    # product. Its whole entity_ids list is NOT a list of packaging entities.
    # Require an explicit product inventory target for each packaging reference;
    # forward checks above bind every declared product back to a matching use.
    # Undeclared visual objects remain a semantic QA responsibility, not inferred
    # from entity names, image contents or the ordinary-prop label.
    for ref in packaging_refs:
        used = set(reference_shot_ids(ref, draft))
        entities = ref.get('entity_ids')
        if not isinstance(entities, list) or not entities:
            raise ValueError('packaging: 活动包装引用缺准确实体归属')
        matches = [item for item in items if item['classification'] == 'product'
                   and item['entity_id'] in entities
                   and product_identity(item['product_reference']) == product_identity(ref['product_reference'])
                   and used <= set(item['source_shot_ids'])]
        if not matches:
            raise ValueError('packaging: 活动包装引用缺同实体/商品/本段镜号的明确商品盘点')
    for required in requirements:
        needed = set(required['source_shot_ids']) & set(shots)
        if not needed:
            continue
        item = by_entity.get(required['entity_id'])
        if (item is None or not needed <= set(item['source_shot_ids'])
                or item['classification'] != required['classification']
                or item.get('product_reference') != required.get('product_reference')):
            raise ValueError('packaging: 来源导演的包装要求被省略、降级或换版')
    return items


def packaging_requirements(payload):
    """Only current selected director shots; never scan historical QA as truth."""
    rows = []
    for scene in payload.get('scenes', []):
        for shot in scene.get('shots', []):
            declared = shot.get('packaging_requirements', [])
            if not isinstance(declared, list):
                raise ValueError('packaging: 来源包装要求须为数组')
            for item in declared:
                if (not isinstance(item, dict) or not _text(item.get('entity_id'))
                        or item.get('classification') not in {'ordinary_prop', 'product', 'unknown'}
                        or not _text(item.get('source_basis'))):
                    raise ValueError('packaging: 来源包装归属声明无效')
                rows.append({**item, 'source_shot_ids': [shot['shot_id']]})
    return rows


def native_input_binding(row):
    """Current business input, never the inherited readback claim itself."""
    return {key: value for key, value in row.items()
            if key not in {'native_binding', 'quality_evidence'}}


def required_visuals(storyboard, *, shot_ids=None):
    """Read only explicit director requirements; do not infer them from prose."""
    requirements = {}
    for scene in storyboard.get('scenes', []):
        for shot in scene.get('shots', []):
            if 'required_visuals' not in shot or (shot_ids is not None and shot.get('shot_id') not in shot_ids):
                continue
            items = shot['required_visuals']
            shot_id = shot['shot_id']
            if (not isinstance(items, list) or not items or any(
                    not isinstance(item, dict) or set(item) - {'prompt_clause', 'min_seconds', 'action_reference'}
                    or not _text(item.get('prompt_clause'))
                    or item['prompt_clause'] != item['prompt_clause'].strip()
                    or '\n' in item['prompt_clause'] or '\r' in item['prompt_clause']
                    or ('min_seconds' in item and not _positive_seconds(item['min_seconds']))
                    for item in items)
                    or len({item['prompt_clause'] for item in items}) != len(items)
                    or sum('min_seconds' in item for item in items) > 1):
                raise ValueError(f'required_visuals: {shot_id} 必保画面须有准确、唯一的单行正文指令及有效时长')
            for item in items:
                if 'action_reference' not in item:
                    continue
                action = item['action_reference']
                assets = shot.get('source_asset_requirement_ids')
                if (not isinstance(action, dict) or set(action) != {'product_ast_id', 'action_key'}
                        or any(not _text(value) or value != value.strip() for value in action.values())
                        or not isinstance(assets, list) or action['product_ast_id'] not in assets):
                    raise ValueError(f'action_reference: {shot_id} 缺本镜产品资产编号或准确动作名')
            requirements[shot_id] = items
    return requirements


def _positive_seconds(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


MAX_GENERATION_SEGMENT_SECONDS = 30


def generation_duration_values(row, parameters):
    """Collect existing generation duration aliases, excluding edit targets."""
    values = [row[key] for key in ('duration_seconds', 'generation_seconds', 'generation_duration_seconds') if key in row]
    values.extend(parameters[key] for key in ('duration_seconds', 'duration') if key in parameters)
    return values


def validate_shot_durations(row, parameters):
    """Check a declared schedule against the same budget in source and delivery."""
    identity = row.get('segment_id') or row.get('node_id')
    parts = row.get('shot_durations')
    if not isinstance(parts, list) or not parts or not all(_positive_seconds(part) for part in parts):
        raise ValueError(f'{identity}: 逐镜时长必须是非空正数数组')
    if not isinstance(parameters, dict):
        raise ValueError(f'{identity}: 生成参数结构无效')
    durations = generation_duration_values(row, parameters)
    if not durations:
        return  # Legacy source rows can carry a schedule without a generation budget.
    duration = durations[0]
    if any(not _positive_seconds(value) or value != duration for value in durations):
        raise ValueError(f'{identity}: 生成时长声明无效或冲突')
    total = sum(parts)
    if not math.isclose(total, duration, abs_tol=1e-6):
        raise ValueError(f'{identity}: 片段总长 {duration:g} 秒，逐镜合计 {total:g} 秒')


def _is_action_video(reference):
    if not isinstance(reference, dict) or reference.get('kind') != 'video':
        return False
    roles = reference.get('roles', [reference.get('role', reference.get('primary_role'))])
    return isinstance(roles, list) and 'action' in roles


def _has_action_reference(row, shot_id, action, project, delivery_sources):
    """Check the declared source clip and, for delivery, the actual bound bytes."""
    product, action_key = action['product_ast_id'], action['action_key']
    source, root = row, project
    delivered_hashes = None
    if delivery_sources is not None:
        segment = row.get('source_segment_id', row.get('node_id'))
        source, root = delivery_sources[segment]
        checks = row.get('reference_checks', [])
        if not isinstance(checks, list):
            return False
        delivered_hashes = {
            ref['sha256'] for ref in checks
            if _is_action_video(ref) and _text(ref.get('sha256'))
            and isinstance(ref.get('entity_ids'), list) and product in ref['entity_ids']
            and shot_id in reference_shot_ids(ref, row)
        }
    if root is None:
        return False
    materials = source.get('materials', source.get('candidate_upload_order', []))
    if not isinstance(materials, list):
        return False
    for ref in materials:
        if not _is_action_video(ref) or ref.get('asset_id') != product:
            continue
        uses = ref.get('action_references')
        if not isinstance(uses, list) or {'shot_id': shot_id, 'action_key': action_key} not in uses:
            continue
        if (not isinstance(ref.get('source_shot_ids'), list) or shot_id not in reference_shot_ids(ref, source)
                or not _text(ref.get('path')) or Path(ref['path']).suffix.lower() not in MEDIA_EXTENSIONS['video']
                or (delivered_hashes is not None and ref.get('sha256') not in delivered_hashes)):
            continue
        try:
            if _file(root, ref).stat().st_size > 0:
                return True
        except (ValueError, OSError):
            continue
    return False


def validate_required_visuals(rows, requirements, *, shot_order=(), project=None,
                              delivery_sources=None, action_shots=None):
    """Bind approved clauses to actual body and budget, never claim visual QA."""
    if not requirements:
        return
    by_shot = {}
    for row in rows:
        ids = source_shot_ids(row)
        lines = submitted_prompt_body(row).splitlines() if any(key in requirements for key in ids) else []
        body_lines = set(lines) | {_PROMPT_TIMECODE.sub('', line) for line in lines}
        normalized_clauses = set()
        for line in lines:
            norm_line = _normalize_visual_clause(line)
            if norm_line:
                normalized_clauses.add(norm_line)
            for part in re.split(r'[。；;]', line):
                norm_part = _normalize_visual_clause(part)
                if norm_part:
                    normalized_clauses.add(norm_part)
        for index, shot_id in enumerate(ids):
            by_shot.setdefault(shot_id, []).append((row, index, len(ids), body_lines, normalized_clauses))
    scoped = set(by_shot)
    positions = [index for index, shot_id in enumerate(shot_order) if shot_id in scoped]
    if positions:
        scoped.update(shot_order[positions[0]:positions[-1] + 1])
    for shot_id, items in requirements.items():
        if shot_id not in scoped:
            continue
        carriers = by_shot.get(shot_id, [])
        for item in items:
            clause = item['prompt_clause']
            norm_clause = _normalize_visual_clause(clause)
            matches = [
                (row, index, count)
                for row, index, count, lines, norm_set in carriers
                if clause in lines or (norm_clause and norm_clause in norm_set)
            ]
            if not matches:
                raise ValueError(f'required_visuals: {shot_id} 正文缺少必保画面：{clause}')
            minimum = item.get('min_seconds')
            if minimum is not None:
                matches = [(row, index, count) for row, index, count in matches
                           if isinstance(parts := row.get('shot_durations'), list) and len(parts) == count
                           and all(_positive_seconds(part) for part in parts) and parts[index] >= minimum]
                if not matches:
                    raise ValueError(f'required_visuals: {shot_id} 需按镜号保留至少 {minimum:g} 秒：{clause}')
            action = item.get('action_reference')
            if (action is not None and (action_shots is None or shot_id in action_shots)
                    and not any(_has_action_reference(row, shot_id, action, project, delivery_sources)
                                for row, _, _ in matches)):
                raise ValueError(f"action_reference: {shot_id} 缺实际可用的{action['action_key']}动作参考"
                                 f"（{action['product_ast_id']}）")


def validate_scene_state_references(row, requirements, *, accepted_prompt_control=False):
    """Consumer-side declared state coverage, not image or native control proof."""
    shots = source_shot_ids(row)
    refs = row.get('reference_checks', [])
    environment = any(bool({'layout', 'spatial_anchor'} & _material_roles(r)) for r in refs)
    assessment = row.get('quality_evidence', {}).get('checks', {}).get('persistent_objects', {})
    conclusion = assessment.get('scene_state_assessment')
    needed = [s for s in requirements if set(shots) & set(s['source_shot_ids'])]
    if environment or needed or conclusion is not None:
        if (conclusion not in {'changed', 'unchanged'} or
                assessment.get('source_shot_ids') != shots or not shots or
                not _text(assessment.get('observation')) or not _text(assessment.get('locator'))):
            raise ValueError('scene_state: 活动环境参考缺逐镜持久状态判断，待检查；省略scene_states不等于无变化')
        if (conclusion == 'changed') != bool(needed):
            raise ValueError('scene_state: 持久状态判断与源状态链不一致；不能删state声明绕过后态图')
    if not requirements:
        return
    if not shots:
        raise ValueError('scene_state: 有持久场景状态时必须提供完整 source_shots 映射')
    validate_scene_state_coverage(row, needed, accepted_prompt_control=accepted_prompt_control)


def validate_scene_state_coverage(row, needed, *, accepted_prompt_control=False):
    """Check declared coverage of the applicable states, independently of observation."""
    shots = source_shot_ids(row)
    refs = row.get('reference_checks', [])
    by_entity = {}
    for state in needed:
        by_entity.setdefault(state['entity_id'], set()).add(state['state_id'])
    if not accepted_prompt_control and any(len(states) > 1 for states in by_entity.values()):
        raise ValueError('scene_state: 同段多个持久状态，逐镜原生控制未证明；明确起终态并核平台能力或在真实剧情变化处分段，不能拆开用户限定的产品连续段')
    for state in needed:
        if not accepted_prompt_control and not set(shots) <= set(state['source_shot_ids']):
            raise ValueError('scene_state: 同段含变化前后镜号，文字用途范围不等于原生逐镜控制；先核真实起终控制或合法叙事分段')
    for state in needed:
        required_shots = set(shots) & set(state['source_shot_ids'])
        covered = set()
        for ref in refs:
            if state['entity_id'] not in ref.get('entity_ids', []):
                continue
            roles = set(ref.get('roles', [ref.get('role')]))
            # A stale full scene remains a conflicting active reference even if
            # the author merely relabels it as layout/appearance.
            if not roles & {'state_reference', 'layout', 'spatial_anchor', 'appearance', 'start_frame', 'end_frame'}:
                continue
            used = set(reference_shot_ids(ref, row))
            if used & required_shots:
                if ref.get('state_id') != state['state_id']:
                    raise ValueError('scene_state: 旧态/基础环境图仍为变化后活动全景参考；保留来源历史，不得继续绑定')
                if not used <= set(state['source_shot_ids']):
                    raise ValueError('scene_state: 新态图用途越出源导演状态范围')
                if ref.get('kind') == 'image' and 'state_reference' in roles:
                    covered.update(used)
        if not accepted_prompt_control and not required_shots <= covered:
            raise ValueError('scene_state: 新场景状态图待制作/待审或未实际引用，阻止提交；文字保持或假@不代替图片')


def director_shot_audio(boards):
    shot_audio = {}
    for board in boards:
        for scene in board.get('scenes', []):
            for shot in scene.get('shots', []):
                if isinstance(shot.get('audio'), dict) and 'dialogue' in shot['audio']:
                    key = shot['shot_id']
                    if key in shot_audio:
                        raise ValueError('source_audio: 来源导演镜号冲突')
                    shot_audio[key] = shot['audio']['dialogue']
    return shot_audio


def replay_source_audio(segments, shot_audio):
    """Resolve existing source_audio fragments with a transient per-shot cursor.

    No NLP, synthesized speech, new dialogue ledger, or native job guarantee.
    Call with the complete selected source segments (not an arbitrary mid-shot
    excerpt). Context/prompt prose is deliberately not a source of utterances.
    The return value is an audit projection, not another business authority.
    """
    cursors, selected, result = {}, [], []
    known_order = list(shot_audio)
    last_position = -1
    for segment in segments:
        ids = source_shot_ids(segment)
        audio = segment.get('source_audio')
        if not ids or not isinstance(audio, list) or any(not isinstance(a, dict) for a in audio):
            raise ValueError('source_audio: 缺本段准确镜号和对白片段')
        # Existing prompts also store flat fragments with source_shot_id.
        # Project that form into shot groups without reordering any utterance.
        if not audio or any('source_shot_id' in part for part in audio):
            groups = {shot: [] for shot in ids}
            order = {shot: i for i, shot in enumerate(ids)}
            previous = -1
            for part in audio:
                shot = part.get('source_shot_id')
                if not isinstance(shot, str) or shot not in order or order[shot] < previous:
                    raise ValueError('source_audio: 平铺片段必须按本段准确镜号顺序排列')
                previous = order[shot]
                groups[shot].append(part)
            audio = [{'shot_id': shot, 'dialogue': groups[shot]} for shot in ids]
        if [a.get('shot_id') for a in audio] != ids:
            raise ValueError('source_audio: 分组片段必须逐镜对应本段完整source_shots')
        output = []
        for item in audio:
            shot = item['shot_id']
            if shot not in shot_audio:
                raise ValueError('source_audio: 镜号不在准确来源导演中')
            position = known_order.index(shot)
            if position < last_position:
                raise ValueError('source_audio: 来源镜头顺序倒退')
            last_position = position
            if shot not in selected:
                selected.append(shot)
            expected = shot_audio[shot]
            placements = item.get('dialogue')
            if not isinstance(placements, list):
                raise ValueError('source_audio: 缺准确dialogue片段')
            index, offset = cursors.get(shot, (0, 0))
            for part in placements:
                if (not isinstance(part, dict) or not _text(part.get('text')) or
                        index >= len(expected)):
                    raise ValueError('source_audio: 片段为空或重复发声')
                original = expected[index]
                if any(part.get(k) != original.get(k) for k in
                       ('dialogue_id', 'speaker_id', 'presentation')):
                    raise ValueError('source_audio: 源ID/说话人/声画职责不一致')
                text = part['text']
                if not original['text'].startswith(text, offset):
                    raise ValueError('source_audio: 片段重复、漏字或改写，不得按ID重取整句')
                output.append({k: part[k] for k in
                               ('dialogue_id', 'speaker_id', 'presentation', 'text')})
                offset += len(text)
                if offset == len(original['text']):
                    index, offset = index + 1, 0
            cursors[shot] = (index, offset)
        result.append({'segment_id': segment.get('segment_id'), 'dialogue': output})
    for shot in selected:
        if cursors[shot] != (len(shot_audio[shot]), 0):
            raise ValueError('source_audio: 所选源镜对白没有完整覆盖；片段游标尚未到句末')
    return result


_DEFAULT_PRODUCT_EXEMPT_NAMES = (
    '造物者温泉酸抛光面膜 2.0',
    '造物者温泉酸抛光面膜2.0',
    '造物者温泉酸抛光面膜',
    '造物者极地奢养抛光面膜',
    '温泉酸抛光面膜',
)

_COMPLIANCE_RISK_RULES = (
    (
        'targeted_efficacy_claim',
        re.compile(
            r'专门针对[^\n。！？；”"）)]{0,16}'
            r'|针对[^\n。！？；”"）)]{0,20}(?:出油|暗沉|粗糙|黄气|毛孔|细纹|黑头|痘|色斑|垮脸)'
        ),
    ),
    (
        'strong_treatment_claim',
        re.compile(
            r'(?:专治|根治|药用级|医美级|刷酸换肤|剥脱换肤|抛光焕肤|换肤)'
            r'|(?:改善|击退|瓦解)[^\n。！？，,；”"）)]{0,8}(?:出油|暗沉|粗糙|黄气|毛孔|细纹|黑头|痘|色斑)'
        ),
    ),
    (
        'absolute_effect_guarantee',
        re.compile(
            r'一扫而空|立竿见影|前黑后白'
            r'|瞬间[^\n。！？，,；”"）)]{0,6}(?:变白|透白|提亮|去黄|发光|焕白|冷白皮|磨皮)'
            r'|彻底[^\n。！？，,；”"）)]{0,6}(?:去除|改善|告别|根除|去黄|提亮|变白)'
            r'|保证[^\n。！？，,；”"）)]{0,6}(?:有效|变白|见效|去黄|提亮)'
        ),
    ),
)


def _mask_exempt_phrases(text: str, phrases: list[str]) -> str:
    masked = text
    for phrase in sorted({p.strip() for p in phrases if isinstance(p, str) and p.strip()}, key=len, reverse=True):
        masked = masked.replace(phrase, '□' * len(phrase))
    return masked


def _scan_text_compliance(text: str, masked: str, *, target_id: str, field: str, extra: dict | None = None) -> list[dict]:
    spans: list[tuple[int, int, str]] = []
    for rule_id, pattern in _COMPLIANCE_RISK_RULES:
        for match in pattern.finditer(masked):
            spans.append((match.start(), match.end(), rule_id))
    spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    kept: list[tuple[int, int, str]] = []
    for start, end, rule_id in spans:
        if any(not (end <= s0 or start >= e0) for s0, e0, _ in kept):
            continue
        kept.append((start, end, rule_id))
    warnings: list[dict] = []
    for start, end, rule_id in kept:
        ctx_start = max(0, start - 16)
        ctx_end = min(len(text), end + 16)
        snippet = text[ctx_start:ctx_end].replace('\n', ' ').strip()
        row = {
            'severity': 'warning',
            'rule': rule_id,
            'target_id': target_id,
            'field': field,
            'matched_text': text[start:end],
            'snippet': snippet,
            'suggestion': '改写为日常护理过程、料体质地仪式感与主观舒适/清爽的精神状态，避免靶向治疗、强功效承诺或绝对化前后效果保证。',
        }
        if extra:
            row.update(extra)
        warnings.append(row)
    return warnings


def scan_narrative_compliance_warnings(narrative: dict, *, promotion_copy=None) -> list[dict]:
    """Return non-blocking cosmetic ad compliance warnings for story_paragraphs and dialogues."""
    if not isinstance(narrative, dict):
        return []
    promo_list = (
        [promotion_copy] if isinstance(promotion_copy, str)
        else list(promotion_copy) if isinstance(promotion_copy, (list, tuple, set))
        else []
    )
    promo_clean = [p.strip() for p in promo_list if isinstance(p, str) and p.strip()]
    promo_norm = {dialogue_comparison_text(p) for p in promo_clean if dialogue_comparison_text(p)}
    exempt_phrases = list(_DEFAULT_PRODUCT_EXEMPT_NAMES)
    for asset in narrative.get('asset_requirements') or []:
        if isinstance(asset, dict) and asset.get('category') == 'REAL_PRODUCT' and _text(asset.get('name')):
            exempt_phrases.append(asset['name'].strip())
    for promo in promo_clean:
        exempt_phrases.append(promo)
        stripped = promo.rstrip('。！？!?；;，,')
        if stripped:
            exempt_phrases.append(stripped)

    warnings: list[dict] = []
    for paragraph in narrative.get('story_paragraphs') or []:
        if not isinstance(paragraph, dict) or not _text(paragraph.get('text')):
            continue
        pid = str(paragraph.get('paragraph_id') or '')
        raw_text = paragraph['text']
        masked = _mask_exempt_phrases(raw_text, exempt_phrases)
        warnings.extend(_scan_text_compliance(raw_text, masked, target_id=pid, field='story_paragraphs.text'))

    for dialogue in narrative.get('dialogues') or []:
        if not isinstance(dialogue, dict) or not _text(dialogue.get('text')):
            continue
        did = str(dialogue.get('dialogue_id') or '')
        raw_text = dialogue['text']
        if dialogue_comparison_text(raw_text) in promo_norm:
            continue
        masked = _mask_exempt_phrases(raw_text, exempt_phrases)
        extra = {'source_paragraph_id': dialogue['source_paragraph_id']} if _text(dialogue.get('source_paragraph_id')) else None
        warnings.extend(_scan_text_compliance(raw_text, masked, target_id=did, field='dialogues.text', extra=extra))
    return warnings


_SPOKEN_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]|[A-Za-z]+(?:'[A-Za-z]+)?|\d+"
)


def _spoken_char_count(text: str) -> int:
    return len(_SPOKEN_TOKEN_RE.findall(str(text or '')))


def _shot_dialogue_stats(shot: dict) -> tuple[int, int]:
    audio = shot.get('audio')
    items = audio.get('dialogue') if isinstance(audio, dict) else None
    if not isinstance(items, list):
        return 0, 0
    spoken_chars = 0
    turns = 0
    for item in items:
        if isinstance(item, dict):
            if item.get('presentation') == 'ON_SCREEN_TEXT':
                continue
            txt = item.get('text') or ''
        elif isinstance(item, str):
            txt = item
        else:
            continue
        cnt = _spoken_char_count(txt)
        if cnt > 0:
            spoken_chars += cnt
            turns += 1
    return spoken_chars, turns


def _shot_seconds_value(shot: dict) -> float | None:
    if _positive_seconds(shot.get('duration_seconds')):
        return float(shot['duration_seconds'])
    rhythm = shot.get('rhythm')
    if isinstance(rhythm, str):
        match = re.search(r'(\d+(?:\.\d+)?)\s*秒', rhythm)
        if match:
            val = float(match.group(1))
            if math.isfinite(val) and val > 0:
                return val
    return None


_EXAGGERATED_ROAR_RE = re.compile(r'青筋暴起|暴怒咆哮|疯狂咆哮|歇斯底里咆哮|龇牙咧嘴|O型嘴')


def _shot_roar_match(shot: dict) -> str | None:
    parts: list[str] = []
    for key in ('purpose', 'action', 'rhythm'):
        val = shot.get(key)
        if isinstance(val, str) and val:
            parts.append(val)
    for group_key in ('camera', 'cut'):
        group = shot.get(group_key)
        if isinstance(group, dict):
            parts.extend(str(v) for v in group.values() if isinstance(v, str) and v)
    audio = shot.get('audio')
    items = audio.get('dialogue') if isinstance(audio, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get('delivery'), str) and item['delivery']:
                parts.append(item['delivery'])
    hit = _EXAGGERATED_ROAR_RE.search('\n'.join(parts))
    return hit.group(0) if hit else None


_PRODUCT_STIR_MIX_RE = re.compile(
    r'(?:顺时针)?搅拌[^。\n]{0,22}(?:起泡|发泡|奶泡|小碗|浅碗|均匀)'
    r'|(?:白\s*A|金\s*B|双剂|软管)[^。\n]{0,20}挤[入进][^。\n]{0,12}(?:小碗|浅碗|碗)'
)
_FACIAL_ZONE_RE = re.compile(r'脸颊|双颊|单颊|左颊|右颊|下巴|下颌|额头|鼻侧|鼻翼|鼻梁|全脸|上脸|面部|面颊')
_APPLY_VERB_RE = re.compile(
    r'刷涂|薄涂|涂抹|短刷|(?:扇形)?毛刷[^。\n]{0,20}(?:铺开|铺薄|轻贴|蘸|带料)|铺薄成膜'
)
_WIPE_CLAUSE_RE = re.compile(
    r'(?:湿洁面巾|湿巾|洗脸巾|纸巾)[^。\n]{0,32}(?:擦拭|擦净|擦去|轻擦|擦除|短擦)'
    r'|(?:擦拭|擦净|擦去|轻擦|擦除|短擦)[^。\n]{0,22}(?:脸颊|单颊|双颊|全脸|半边|鼻侧|余膜|胶膜|乳膜)'
)
_POST_USE_SHOWCASE_RE = re.compile(
    r'(?:水润|水光|清透|透亮|光泽|好皮肤|裸肌)[\s\S]*?(?:女一|女主|她|两人|双人|镜前|指尖|随后[^他男。]{0,16})[^。\n]{0,28}(?:浅笑|微笑|笑意|对视|轻触|自信|舒展|端详|展示)'
    r'|(?:过肩|正面近景|面部特写|多角度)[\s\S]*?(?:女一|女主|她)[^。\n]{0,24}(?:浅笑|微笑|笑意|对视|轻触|自信|舒展)'
)


def _is_facial_apply_text(text: str) -> bool:
    if not text:
        return False
    return bool(_APPLY_VERB_RE.search(text) and _FACIAL_ZONE_RE.search(text))


def _first_facial_wipe_match(text: str) -> re.Match[str] | None:
    if not text:
        return None
    for m in _WIPE_CLAUSE_RE.finditer(text):
        win_start = max(0, m.start() - 65)
        win_end = min(len(text), m.end() + 55)
        window = text[win_start:win_end]
        if _FACIAL_ZONE_RE.search(window):
            return m
    return None


def _shot_text_blob(shot: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in ('purpose', 'action'):
        val = shot.get(key)
        if isinstance(val, str) and val:
            parts.append(val)
        elif isinstance(val, Mapping):
            parts.extend(str(v) for v in val.values() if isinstance(v, str) and v)
    cam = shot.get('camera')
    if isinstance(cam, Mapping):
        parts.extend(str(v) for v in cam.values() if isinstance(v, str) and v)
    for rv in shot.get('required_visuals') or []:
        if isinstance(rv, Mapping) and isinstance(rv.get('prompt_clause'), str):
            parts.append(rv['prompt_clause'])
    return '\n'.join(parts)


def _shot_framing_text(shot: Mapping[str, Any]) -> str:
    cam = shot.get('camera')
    framing = str(cam.get('framing') or '') if isinstance(cam, Mapping) else ''
    return f'{framing}\n{_shot_text_blob(shot)}'


def _has_closeup_or_tight_framing(text: str) -> bool:
    cleaned = re.sub(r'中近景', '', text or '')
    return bool(re.search(r'近景|特写|微距', cleaned))


def _has_tight_closeup_framing(text: str) -> bool:
    return bool(re.search(r'特写|微距', text or ''))


def _shot_has_product_operation(shot: Mapping[str, Any]) -> bool:
    for rv in shot.get('required_visuals') or []:
        if isinstance(rv, Mapping) and (rv.get('action_reference') or rv.get('min_seconds') is not None):
            return True
    for aid in shot.get('source_asset_requirement_ids') or []:
        token = str(aid).upper()
        if 'PROD' in token or '-RP' in token or token.startswith('AST-RP'):
            return True
    blob = _shot_text_blob(shot)
    return bool(
        _PRODUCT_STIR_MIX_RE.search(blob)
        or _is_facial_apply_text(blob)
        or _first_facial_wipe_match(blob)
    )


def _scene_has_product_operation(scene: dict) -> bool:
    if str(scene.get('product_usage') or '') == 'real_use':
        return True
    for shot in scene.get('shots') or []:
        if isinstance(shot, dict) and _shot_has_product_operation(shot):
            return True
    return False


def scan_storyboard_pacing_issues(storyboard: dict) -> dict:
    """Check per-shot spoken pacing, cut cadence, roar words, product op budgets, and scene benchmark retention."""
    blocking_errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(storyboard, dict):
        return {'blocking_errors': blocking_errors, 'warnings': warnings}
    for scene in storyboard.get('scenes') or []:
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get('scene_id') or '?')
        scene_total_seconds = 0.0
        scene_spoken_chars = 0
        apply_shots: list[tuple[str, float]] = []
        stir_shots: list[tuple[str, float]] = []
        wipe_indices: list[int] = []
        valid_shots = [sh for sh in (scene.get('shots') or []) if isinstance(sh, dict)]
        for idx, shot in enumerate(valid_shots):
            shot_id = str(shot.get('shot_id') or '?')
            spoken_chars, turns = _shot_dialogue_stats(shot)
            scene_spoken_chars += spoken_chars
            sec = _shot_seconds_value(shot)
            blob = _shot_text_blob(shot)
            framing_blob = _shot_framing_text(shot)
            is_apply = _is_facial_apply_text(blob)
            is_stir = bool(_PRODUCT_STIR_MIX_RE.search(blob))
            is_wipe = _first_facial_wipe_match(blob) is not None
            is_prod_shot = _shot_has_product_operation(shot)
            if sec is not None:
                scene_total_seconds += sec
                if sec > 6.5 and not is_prod_shot:
                    warnings.append(
                        f'{shot_id} 单镜时长 {sec:g} 秒超过 6.5 秒，易导致画面单景别站桩拖沓；'
                        '建议按 text 子句拆入特写/空镜/反应镜，控制单镜 ≤ 5.0s（注：产品涂抹/擦除/搅拌实操镜不受此限）'
                    )
                if is_apply:
                    apply_shots.append((shot_id, sec))
                if is_stir:
                    stir_shots.append((shot_id, sec))
            if is_apply and bool(str((shot.get('camera') or {}).get('framing') or '').strip()) and not _has_closeup_or_tight_framing(framing_blob):
                warnings.append(
                    f'{shot_id} 产品涂抹镜建议采用「近景」或「特写」（可配合镜头跟随刷具/手部微推），'
                    '避免中近景/中全景人脸占比偏小导致刷过不出膜'
                )
            if is_wipe:
                wipe_indices.append(idx)
                if bool(str((shot.get('camera') or {}).get('framing') or '').strip()) and not _has_tight_closeup_framing(framing_blob):
                    warnings.append(
                        f'{shot_id} 面部产品擦除镜建议采用「特写」景别，清晰呈现湿巾擦过揭开水润裸肌的质地变化'
                    )
            roar_hit = _shot_roar_match(shot)
            if roar_hit:
                warnings.append(
                    f'{shot_id} 检测到脸谱化夸张表演词「{roar_hit}」，易诱发生成模型五官扭曲；'
                    '建议改用生活化克制微动作支点（如攥衣角、指节叩桌、摩挲杯壁、隔屏探头对视）'
                )
            if sec is None or sec <= 0 or spoken_chars <= 0:
                continue
            cps = spoken_chars / sec
            recommended_min = round(spoken_chars / 4.4 + max(0, turns - 1) * 0.4 + 0.5, 1)
            if spoken_chars >= 16 and cps > 6.2:
                blocking_errors.append(
                    f'{shot_id} 语速过快（{spoken_chars} 字 / {sec:g} 秒 = {cps:.1f} 字/秒，'
                    f'建议最低 {recommended_min} 秒；若有对标视频请参考对标对应区间并留长 15%–25% 抵消原片后期加速）'
                )
            elif spoken_chars >= 10 and 5.0 < cps <= 6.2:
                warnings.append(
                    f'{shot_id} 语速偏快（{spoken_chars} 字 / {sec:g} 秒 = {cps:.1f} 字/秒，'
                    f'建议最低 {recommended_min} 秒以保留自然气口）'
                )
        if apply_shots:
            apply_total = round(sum(s for _, s in apply_shots), 2)
            if apply_total < 14.0:
                ids_str = '、'.join(sid for sid, _ in apply_shots)
                warnings.append(
                    f'{ids_str} 面部产品涂抹实操合计仅 {apply_total:g} 秒偏紧（易导致干刷空气或局部漏涂）；'
                    '建议为涂抹过程留足 15–20 秒物理上膜时间'
                )
        if stir_shots:
            stir_total = round(sum(s for _, s in stir_shots), 2)
            if stir_total < 8.0:
                ids_str = '、'.join(sid for sid, _ in stir_shots)
                warnings.append(
                    f'{ids_str} 产品调配/搅拌实操合计仅 {stir_total:g} 秒偏紧；'
                    '建议留足 12–18 秒完整呈现挤碗、顺时针起泡与提刷挂泡质地'
                )
        if wipe_indices:
            first_wipe = wipe_indices[0]
            tail_shots = valid_shots[first_wipe:]
            tail_secs = round(sum(_shot_seconds_value(sh) or 0.0 for sh in tail_shots), 2)
            wipe_sid = str(valid_shots[wipe_indices[-1]].get('shot_id') or scene_id)
            if 0 < tail_secs < 12.0:
                warnings.append(
                    f'{wipe_sid} 面部产品擦除及后续展示合计仅 {tail_secs:g} 秒偏紧；'
                    '建议为特写擦除与擦完后的好皮肤美好展示合计留足 14–20 秒'
                )
            tail_blob = '\n'.join(_shot_text_blob(sh) for sh in tail_shots)
            if not _POST_USE_SHOWCASE_RE.search(tail_blob):
                warnings.append(
                    f'{wipe_sid} 面部擦除完成后未见明显的「用后美好效果展示」停留；'
                    '建议在擦净后保留一段近景/特写展示水润清透好皮肤光泽与人物舒展微笑/惊艳互动反应'
                )
        benchmark_raw = scene.get('benchmark_seconds')
        if _positive_seconds(benchmark_raw) and scene_total_seconds > 0:
            bm = float(benchmark_raw)
            low, high = round(bm * 1.08, 1), round(bm * 1.15, 1)
            if scene_total_seconds <= bm:
                warnings.append(
                    f'{scene_id} 场次总时长 {scene_total_seconds:g} 秒未长于对标原片加速后时长 {bm:g} 秒，'
                    f'建议留长 +8%～+15%（约 {low}–{high} 秒）以抵消原片后期加速'
                )
            elif scene_total_seconds > bm * 1.25:
                warnings.append(
                    f'{scene_id} 场次总时长 {scene_total_seconds:g} 秒超出对标原片 {bm:g} 秒的 1.25 倍，'
                    f'留时过长易导致说话慢吞吞与句间干站，建议校准在对标 +8%～+15%（约 {low}–{high} 秒，4.7–5.3 字/秒）'
                )
        if scene_spoken_chars >= 40 and scene_total_seconds > 0 and not _scene_has_product_operation(scene):
            scene_cps = scene_spoken_chars / scene_total_seconds
            if scene_cps < 3.5:
                warnings.append(
                    f'{scene_id} 场次平均语速偏慢（{scene_spoken_chars} 字 / {scene_total_seconds:g} 秒 = {scene_cps:.1f} 字/秒 < 3.5 字/秒），'
                    '留时过长易导致说话慢吞吞与句间干站，建议校准在对标 +8%～+15%、4.7–5.3 字/秒'
                )
    return {'blocking_errors': blocking_errors, 'warnings': warnings}


def scan_segment_pacing_issues(shots: list[dict], duration_seconds: float) -> dict:
    """Check effective spoken pacing and product-operation duration floor across a generation segment."""
    shot_list = [s for s in (shots or []) if isinstance(s, dict)]
    spoken_chars = 0
    turns = 0
    has_facial_apply = False
    has_facial_wipe = False
    has_stir_mix = False
    for shot in shot_list:
        c, t = _shot_dialogue_stats(shot)
        spoken_chars += c
        turns += t
        blob = _shot_text_blob(shot)
        if blob:
            has_facial_apply = has_facial_apply or _is_facial_apply_text(blob)
            has_facial_wipe = has_facial_wipe or (_first_facial_wipe_match(blob) is not None)
            has_stir_mix = has_stir_mix or bool(_PRODUCT_STIR_MIX_RE.search(blob))
    cut_overhead = round(max(0, len(shot_list) - 1) * 0.35, 4)
    dur = float(duration_seconds) if _positive_seconds(duration_seconds) else 0.0
    eff_sec = max(1.0, dur - cut_overhead)
    effective_cps = (spoken_chars / eff_sec) if spoken_chars > 0 else 0.0
    spoken_min = (
        math.ceil(spoken_chars / 4.5 + max(0, turns - 1) * 0.35 + cut_overhead)
        if spoken_chars > 0
        else 0
    )
    prod_min = 0
    prod_labels: list[str] = []
    if has_facial_apply:
        prod_min = max(prod_min, 15)
        prod_labels.append('涂抹上脸')
    if has_facial_wipe:
        prod_min = max(prod_min, 15)
        prod_labels.append('湿巾擦除与用后展示')
    if has_stir_mix:
        prod_min = max(prod_min, 14)
        prod_labels.append('调配搅拌起泡')
    recommended_min = max(spoken_min, prod_min)
    blocking_errors: list[str] = []
    warnings: list[str] = []
    shot_label = '、'.join(str(s.get('shot_id') or '?') for s in shot_list) or '本段'
    eff_label = f'{eff_sec:.2f}'.rstrip('0').rstrip('.')
    if spoken_chars >= 20 and effective_cps > 6.5:
        blocking_errors.append(
            f'生成段（{shot_label}）有效语速过快（{spoken_chars} 字 / 有效发声 {eff_label} 秒 = '
            f'{effective_cps:.1f} 字/秒，含切镜损耗 {cut_overhead:g} 秒，当前时长 {dur:g} 秒，'
            f'建议至少 {recommended_min} 秒；若有对标视频请参考对标对应区间并留长 15%–25%）'
        )
    elif spoken_chars >= 12 and 5.0 < effective_cps <= 6.5:
        warnings.append(
            f'生成段（{shot_label}）有效语速偏快（{spoken_chars} 字 / 有效发声 {eff_label} 秒 = '
            f'{effective_cps:.1f} 字/秒，建议至少 {recommended_min} 秒以保留自然气口）'
        )
    if prod_min > 0 and 0 < dur < prod_min:
        op_desc = '、'.join(prod_labels)
        warnings.append(
            f'生成段（{shot_label}）包含产品实操（{op_desc}），当前时长 {dur:g} 秒偏短；'
            f'建议留足 {prod_min}–22 秒物理操作与效果展示时间，避免干刷空气或擦除仓促'
        )
    return {
        'spoken_chars': spoken_chars,
        'turns': turns,
        'cut_overhead': cut_overhead,
        'effective_seconds': round(eff_sec, 2),
        'effective_cps': round(effective_cps, 2),
        'recommended_min_duration_seconds': recommended_min,
        'blocking_errors': blocking_errors,
        'warnings': warnings,
    }


_LAYOUT_ONLY_ROLES = frozenset({'layout', 'storyboard_layout', 'composition_layout', 'spatial_anchor'})
_FEATURELESS_STORYBOARD_MARKERS = ('无头', '粗线稿', '线稿', '木偶', '位置关系图', '位置关系约束图')
_CREATOR_MASK_MISLEADING_FILM_RE = re.compile(r'泡沫薄膜|果冻贴片|透明贴膜|透明塑料膜|白色泡沫面具|剃须泡')
_CREATOR_MASK_ON_SKIN_RE = re.compile(r'薄涂|刷涂|上脸|敷膜|脸颊|脸上|全脸')
_WIPE_ACTION_RE = re.compile(
    r'(?:湿洁面巾|湿巾|洗脸巾)[^。\n]{0,20}(?:擦拭|擦净|擦去|轻擦|擦除)'
    r'|(?:擦拭|擦净|擦去|擦除)[^。\n]{0,14}(?:脸颊|单侧脸|全脸|手背|多余)'
)
_PRE_WIPE_RESIDUE_RE = re.compile(
    r'(?:起幅|擦拭前|尚未擦|待擦)[^。\n]{0,26}(?:覆|留|挂|带|胶膜|乳膜|奶泡|白泡|泡沫|料体)'
    r'|擦过之处'
)
_INNER_MONOLOGUE_RE = re.compile(r'内心独白|画外内心|心里想|暗自想')
_LIP_MOVING_SPEECH_RE = re.compile(r'轻声自语|低声自语|小声自语|开口说|张口说')
_CLOSED_LIPS_RE = re.compile(r'闭唇|不开口|抿唇|无说话口型|无口型')
_SILENT_BAN_MELODY_RE = re.compile(r'器乐|旋律|拨弦|钢琴|严禁[^。\n]{0,12}配乐')
_ROUGH_LINE_EXCLUSION_RE = re.compile(r'粗线|线稿|黑白线|分格|黑框')


def is_featureless_layout_material(material: dict) -> bool:
    """Return True for featureless rough-line / layout-only storyboards that must skip face certification."""
    if not isinstance(material, dict):
        return False
    roles = _material_roles(material)
    if roles & {'character_appearance', 'product_face_effect'}:
        return False
    if roles & _LAYOUT_ONLY_ROLES:
        return True
    artifact_id = str(material.get('artifact_id') or material.get('id') or '')
    if artifact_id.startswith('SUP-SB'):
        return True
    raw_path = str(material.get('abs_path') or material.get('path_or_url') or material.get('path') or '')
    fname = Path(raw_path).name if raw_path else ''
    return any(tok in fname for tok in _FEATURELESS_STORYBOARD_MARKERS)


def is_faceless_scene_supplement(material: dict) -> bool:
    if is_featureless_layout_material(material):
        return True
    roles = material.get("roles") or []
    entities = material.get("entity_ids") or []
    return (bool(roles) and all(r in ("scene_background", "state_reference", "prop") for r in roles)
            and material.get("role", "state_reference") in ("scene_background", "state_reference", "prop")
            and isinstance(entities, list) and bool(entities)
            and all(isinstance(e, str) and e.startswith(("AST-LOC-", "AST-PR-")) for e in entities))


def _material_roles(material):
    return {r for r in [material.get("role"), *(material.get("roles") or [])] if r}


def _material_id(material):
    return material.get("artifact_id") or material.get("asset_id") or material.get("id") or ""


def is_spatial_anchor(material, shared_chars, asset_categories=None):
    identity = _material_id(material)
    roles = _material_roles(material)
    if not identity.startswith("SUP-"):
        return (not material.get("asset_id") and not (asset_categories or {}).get(identity)
                and not identity.startswith("AST-")
                and asset_kind(identity, asset_categories, roles) == "other"
                and bool(roles & {"start_frame", "end_frame"}))
    if roles & {"layout", "storyboard_layout", "spatial_anchor"}:
        return True
    if "product_face_effect" in roles or (roles and roles <= {"scene_background", "prop"}):
        return False
    entities = material.get("entity_ids") or []
    if not entities:
        return set(material) == {"artifact_id"}
    chars = {aid for aid in entities if asset_kind(
        aid, asset_categories, ("character",) if aid in shared_chars else ()) == "character"}
    if len(chars & shared_chars) >= 2:
        return True
    # Some older packages use entity IDs on supplements and asset IDs on references.
    def namespace(aid):
        return tuple(re.findall(r"[A-Za-z]+", aid.rpartition("-")[0].upper()))

    return (len(chars) >= 2 and
            {namespace(a) for a in chars}.isdisjoint(namespace(a) for a in shared_chars))


def _anchor_keys(materials, shared, categories):
    return {key for m in materials if is_spatial_anchor(m, shared, categories)
            for key in (_material_id(m), m.get("sha256")) if key}


def _declared_departure(cid, rows):
    for row in rows:
        if cid in (row.get("departed_character_ids") or []):
            return True
        text = " ".join(str(t) for t in (row.get("action", ""), row.get("prompt", ""),
                                          (row.get("cut") or {}).get("exit", "")))
        if re.search(re.escape(cid) + r"(?![A-Za-z0-9_-])\s*(?:已|已经|随后|转身|独自|先行)*"
                     r"(?:离场|离开(?:房间|办公室|现场)|退场)", text):
            return True
    return False


def seam_state_reference_issue(segment, opening_shot):
    split = segment.get("same_scene_split")
    if not isinstance(split, dict) or "state_id" not in split:
        return None
    state_id = split["state_id"]
    refs = segment.get("materials") or segment.get("candidate_upload_order") or []
    if _text(state_id):
        for ref in refs:
            if (isinstance(ref, dict) and ref.get("kind") == "image" and ref.get("state_id") == state_id
                    and "state_reference" in _material_roles(ref)):
                try:
                    if opening_shot in reference_shot_ids(ref, segment):
                        return None
                except ValueError:
                    continue
    return (f"{segment.get('segment_id')}（{opening_shot}）同场拆段状态 {state_id!r}"
            " 缺少覆盖下段首镜的 state_reference 图")


_SECTION_HEADER_RE = re.compile(
    r'(?:^|\n)\s*(?:\[|【)\s*(格式与风格|素材分工|分镜正文|画面正文|声音|音效|约束|限制)\s*(?:\]|】)'
)
_GENERIC_PROP_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (('饭盒', '便当', '餐盒', '食盒', '保温桶'), ('饭盒', '便当盒', '餐盒', '食盒')),
    (('砂锅', '炖盅', '汤煲', '汤锅'), ('砂锅', '炖盅', '汤煲', '汤锅')),
    (('手提箱', '行李箱', '拉杆箱', '皮箱'), ('手提箱', '行李箱', '拉杆箱', '皮箱')),
    (('礼盒', '礼品盒', '包装盒'), ('礼盒', '礼品盒')),
    (('保温杯', '马克杯', '水杯', '茶杯'), ('保温杯', '马克杯', '水杯', '茶杯')),
    (('手提包', '挎包', '公文包'), ('手提包', '挎包', '公文包')),
)
_ALL_GENERIC_PROP_TERMS = frozenset(term for _, generics in _GENERIC_PROP_GROUPS for term in generics)
_PROP_MODIFIER_HEAD_RE = re.compile(
    r'(?:(?:保温|不锈钢|双层|三层|搪瓷|玻璃|塑料|木质|竹编|复古|老旧|旧|破旧'
    r'|棕色|黑色|白色|米白|红色|粉色|丝带|黑金|雕花|紫砂|粗陶|陶瓷|牛皮|真皮|铝合金|银色)+'
    r'(?:饭盒|便当盒|餐盒|食盒|保温桶|保温壶|砂锅|炖盅|汤煲|汤锅|手提箱|行李箱|拉杆箱|皮箱|礼盒|礼品盒|手提包|挎包|公文包|首饰盒)'
    r'|保温桶|保温壶)'
)
_PROP_SINGLE_MOD_HEAD_RE = re.compile(
    r'(?:保温|不锈钢|双层|三层|搪瓷|玻璃|塑料|木质|竹编|复古|老旧|旧|破旧'
    r'|棕色|黑色|白色|米白|红色|粉色|丝带|黑金|雕花|紫砂|粗陶|陶瓷|牛皮|真皮|铝合金|银色)'
    r'(?:饭盒|便当盒|餐盒|食盒|保温桶|保温壶|砂锅|炖盅|汤煲|汤锅|手提箱|行李箱|拉杆箱|皮箱|礼盒|礼品盒|手提包|挎包|公文包|首饰盒)'
)
_NEGATED_CLAUSE_RE = re.compile(r'(?:严禁|禁止|不得|不可|不要|切勿|杜绝|不含|不出现|没有|无)[^，。；;\n<>]{0,12}')
_FACE_ONLY_EXEMPT_RE = re.compile(
    r'(?:仅取面部|仅定五官|只取面部|只定五官|仅参考面部)(?![与和及]?[衣服穿])'
    r'|不(?:取|参考|借用)(?:服装|衣着|穿搭)'
)
_WARDROBE_REWRITE_RE = re.compile(r'衬衫|西装|外套|开衫|毛衣|睡衣|围裙|长裙|亚麻裙|西装裤|套装|穿搭')
_NEGATED_APRON_RE = re.compile(r'(?:不穿|不系|不戴|不含|不带|未系|未穿|无|没有)[^，。；;\n]{0,6}围裙')
_SPLIT_SCREEN_TERM = r'左右分屏|上下分屏|双画面分屏|同屏双画面|分屏对切|split[-\s]?screen'
_SPLIT_SCREEN_RHETORIC_RE = re.compile(
    r'将画面一分为二|把画面一分为二|画面一分为二|画面左右分割|画面上下分割|' + _SPLIT_SCREEN_TERM,
    re.IGNORECASE,
)
_DIRECTOR_EXPLICIT_SPLIT_SCREEN_RE = re.compile(_SPLIT_SCREEN_TERM, re.IGNORECASE)
_NEGATED_SPLIT_SCREEN_RE = re.compile(
    r'(?:禁止|不要|严禁|避免|不采用|非(?=\s*(?:' + _SPLIT_SCREEN_TERM + r'|分屏)))'
    r'(?:(?!但|改用|改为)[^，,。；;！!？?\n])*',
    re.IGNORECASE,
)
_DENSE_TEXT_SCREEN_RE = re.compile(
    r'聊天记录界面|聊天记录列表|多条聊天记录|多条消息列表|多行聊天记录|多行文字屏幕'
    r'|滑动屏幕[^。；\n]{0,18}聊天记录|翻看[^。；\n]{0,12}聊天记录界面'
    r'|密排小字|密集文字屏幕|密集小字屏幕'
    r'|(?:正面|微距|特写)[^。；\n]{0,20}(?:聊天界面|微信界面|短信列表|消息列表)'
)
_SCREEN_ASSET_TOKEN_RE = re.compile(r'屏幕|聊天|界面|消息|微信|短信|screen|chat|phone[_-]?ui', re.IGNORECASE)


def _split_prompt_zones(prompt: str) -> tuple[str, str, str]:
    """Return (material_section, visual_body, audio_body) excluding [约束]."""
    raw = prompt if isinstance(prompt, str) else ''
    if not raw.strip():
        return '', '', ''
    matches = list(_SECTION_HEADER_RE.finditer(raw))
    if not matches:
        return '', raw, ''
    sections: dict[str, list[str]] = {}
    leading = raw[:matches[0].start()].strip()
    for idx, match in enumerate(matches):
        label = match.group(1)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        sections.setdefault(label, []).append(raw[match.end():end].strip())
    material_sec = '\n'.join(sections.get('素材分工', []))
    audio_sec = '\n'.join([*sections.get('声音', []), *sections.get('音效', [])])
    if '分镜正文' in sections or '画面正文' in sections:
        visual_sec = '\n'.join([*sections.get('分镜正文', []), *sections.get('画面正文', [])])
    else:
        visual_parts = [leading] if leading else []
        for label, chunks in sections.items():
            if label not in {'格式与风格', '素材分工', '声音', '音效', '约束', '限制'}:
                visual_parts.extend(chunks)
        visual_sec = '\n'.join(visual_parts)
    return material_sec, visual_sec, audio_sec


def _build_prop_lexicon(
    narrative: Mapping[str, Any] | None,
    categories: Mapping[str, str] | None,
) -> dict[str, dict[str, Any]]:
    lexicon: dict[str, dict[str, Any]] = {}
    if not isinstance(narrative, Mapping):
        return lexicon
    for row in narrative.get('asset_requirements') or []:
        if not isinstance(row, Mapping):
            continue
        if str(row.get('image_decision') or '').strip() == '无需独立图':
            continue
        aid = str(row.get('asset_id') or '').strip()
        if not aid or asset_kind(aid, categories) != 'prop':
            continue
        prop_name = str(row.get('name') or '').strip()
        if not prop_name:
            continue
        constraints = [str(c).strip() for c in (row.get('identity_constraints') or []) if isinstance(c, str) and c.strip()]
        corpus = ' '.join([prop_name, *constraints])
        generic_list: list[str] = []
        for triggers, generics in _GENERIC_PROP_GROUPS:
            if any(t in corpus for t in triggers):
                for g in generics:
                    if g not in generic_list:
                        generic_list.append(g)
        if prop_name in _ALL_GENERIC_PROP_TERMS and prop_name not in generic_list:
            generic_list.append(prop_name)
        exact_set: set[str] = set()
        for cand in (prop_name, re.sub(r'^[\u4e00-\u9fff]{1,4}的', '', prop_name)):
            cand = cand.strip()
            if len(cand) >= 2 and cand not in _ALL_GENERIC_PROP_TERMS and not cand.startswith('AST-'):
                exact_set.add(cand)
        for rx in (_PROP_MODIFIER_HEAD_RE, _PROP_SINGLE_MOD_HEAD_RE):
            for hit in rx.findall(corpus):
                if len(hit) >= 2 and hit not in _ALL_GENERIC_PROP_TERMS:
                    exact_set.add(hit)
        lexicon[aid] = {
            'name': prop_name,
            'exact_phrases': sorted(exact_set, key=lambda s: (-len(s), s)),
            'generic_terms': generic_list,
        }
    return lexicon


def _extract_image_ref_clauses(material_section: str) -> dict[str, list[str]]:
    ref_pat = re.compile(r'@(?:图片|视频)\d+')
    clauses_by_ref: dict[str, list[str]] = {}
    for line in material_section.splitlines():
        line = line.strip()
        if not line:
            continue
        line_refs = ref_pat.findall(line)
        if not line_refs:
            continue
        if len(set(line_refs)) == 1 and line_refs.count(line_refs[0]) == 1:
            clauses_by_ref.setdefault(line_refs[0], []).append(line)
            continue
        for sentence in re.split(r'[；;。]', line):
            s_refs = ref_pat.findall(sentence)
            if not s_refs:
                continue
            if len(set(s_refs)) == 1:
                clauses_by_ref.setdefault(s_refs[0], []).append(sentence.strip())
            else:
                active_refs: list[str] = []
                for sub in re.split(r'[，,]', sentence):
                    sub_s = sub.strip()
                    if not sub_s:
                        continue
                    sub_refs = list(dict.fromkeys(ref_pat.findall(sub_s)))
                    if sub_refs:
                        active_refs = sub_refs
                        for r in active_refs:
                            clauses_by_ref.setdefault(r, []).append(sub_s)
                    elif active_refs:
                        for r in active_refs:
                            clauses_by_ref[r][-1] = f'{clauses_by_ref[r][-1]}，{sub_s}'
    return clauses_by_ref


def _director_allows_split_screen(director_shots: Sequence[Mapping[str, Any]] | None) -> bool:
    if not director_shots:
        return False
    chunks: list[str] = []
    for shot in director_shots:
        if not isinstance(shot, Mapping):
            continue
        for key in ('action', 'purpose'):
            val = shot.get(key)
            if isinstance(val, str) and val:
                chunks.append(val)
        cam = shot.get('camera')
        if isinstance(cam, Mapping):
            chunks.extend(str(v) for v in cam.values() if isinstance(v, str) and v)
        elif isinstance(cam, str) and cam:
            chunks.append(cam)
        for rv in shot.get('required_visuals') or []:
            if isinstance(rv, Mapping) and isinstance(rv.get('prompt_clause'), str):
                chunks.append(rv['prompt_clause'])
            elif isinstance(rv, str):
                chunks.append(rv)
    return bool(_DIRECTOR_EXPLICIT_SPLIT_SCREEN_RE.search(_NEGATED_SPLIT_SCREEN_RE.sub('', '\n'.join(chunks))))


def _has_screen_reference_material(materials: list[dict] | None, material_section: str) -> bool:
    img_mats = [
        m for m in (materials or [])
        if isinstance(m, Mapping) and m.get('kind', 'image') == 'image' and not is_featureless_layout_material(m)
    ]
    for m in img_mats:
        aid = str(m.get('asset_id') or '')
        if aid.startswith(('AST-CH-', 'AST-LOC-', 'AST-ENV-')):
            continue
        if any('screen' in str(r).lower() for r in _material_roles(m)):
            return True
        basenames = [Path(str(m[k])).name for k in ('path', 'path_or_url', 'abs_path') if m.get(k)]
        hay = ' '.join([str(m.get('artifact_id') or ''), aid, str(m.get('output_id') or ''), *basenames])
        if _SCREEN_ASSET_TOKEN_RE.search(hay):
            return True
    if (materials is None or img_mats) and material_section:
        if re.search(r'@图片\d+[^；;。\n]{0,30}(?:手机屏幕|屏幕界面|聊天界面|聊天记录|消息界面|屏幕内容)', material_section):
            return True
    return False


def scan_cross_segment_seam_issues(
    storyboard: dict,
    segments: list[dict],
    *,
    asset_categories: Mapping[str, str] | None = None,
    narrative: Mapping[str, Any] | None = None,
) -> list[str]:
    categories = asset_categories or (narrative_asset_categories(narrative) if isinstance(narrative, Mapping) else None)
    index = {}
    states = {}
    for scene in storyboard.get("scenes", []):
        for shot in scene.get("shots", []):
            index[shot["shot_id"]] = (scene["scene_id"], shot)
        for state in scene.get("scene_states", []):
            for sid in state["source_shot_ids"]:
                states.setdefault(sid, {})[state["entity_id"]] = state["state_id"]

    def continuous(left_id, right_id):
        left_scene, left = index[left_id]
        right_scene, right = index[right_id]
        a, b = states.get(left_id, {}), states.get(right_id, {})
        conflict = any(a[k] != b[k] for k in a.keys() & b.keys())
        return same_space_seam(left, right, left_scene, right_scene, conflict, asset_categories=categories)

    shot_lists, materials, present, mounted, mounted_images = [], [], [], [], []
    for seg in segments:
        try:
            ids = source_shot_ids(seg) or []
        except ValueError:
            ids = []  # Package validation reports invalid mappings separately.
        shot_lists.append(ids)
        refs = [m for m in seg.get("materials") or seg.get("candidate_upload_order") or [] if isinstance(m, dict)]
        materials.append(refs)
        characters = {aid for m in refs if (aid := m.get("asset_id") or _material_id(m))
                      and asset_kind(aid, categories, _material_roles(m), m.get("output_id") or "") == "character"}
        declared = {aid for sid in ids if sid in index for aid in index[sid][1].get("source_asset_requirement_ids", [])
                    if asset_kind(aid, categories) == "character"}
        present.append(characters | declared)
        mounted.append(characters | {aid for m in refs for aid in m.get("entity_ids") or []})
        mounted_images.append({
            aid
            for m in refs
            if m.get("kind", "image") == "image" and not is_featureless_layout_material(m)
            for aid in [m.get("asset_id") or _material_id(m), *(m.get("entity_ids") or [])]
            if isinstance(aid, str) and aid
        })

    warnings = []
    continuous_edges = set()
    for i, (before, after) in enumerate(zip(shot_lists, shot_lists[1:])):
        if not before or not after or before[-1] not in index or after[0] not in index:
            continue
        left_id, right_id = before[-1], after[0]
        split = segments[i + 1].get("same_scene_split")
        if isinstance(split, dict) and split.get("from_segment_id") == segments[i].get("segment_id"):
            if issue := seam_state_reference_issue(segments[i + 1], right_id):
                warnings.append(issue)
        if not continuous(left_id, right_id):
            continue
        continuous_edges.add(i)
        _, warning = evaluate_same_scene_seam(index[left_id][1], index[right_id][1])
        shared = present[i] & present[i + 1]
        if len(shared) >= 2 and not (_anchor_keys(materials[i], shared, categories)
                                     & _anchor_keys(materials[i + 1], shared, categories)):
            advice = (f"同空间连续拆段共享角色（{', '.join(sorted(shared))}），跨段易发生左右站位翻转或背景陈设漂移；"
                      "建议在 05_分镜 补 1 张非分镜画面的「场次位置关系约束图（SUP-*，"
                      'roles: ["layout", "spatial_anchor"]）」同时挂入相邻段，仅约束人物与家具相对方位，不作为成片镜头出现')
            warning = f"{warning}；{advice}" if warning else advice
        if warning:
            warnings.append(f"{segments[i].get('segment_id')}→{segments[i + 1].get('segment_id')}（{left_id}→{right_id}）：{warning}")
        if i - 1 in continuous_edges and all(s in index for s in before) and all(
                continuous(a, b) for a, b in zip(before, before[1:])):
            missing = (present[i - 1] & present[i + 1]) - mounted[i]
            rows = [index[shot_lists[i - 1][-1]][1], segments[i], *(index[s][1] for s in before)]
            vertical = (segments[i].get("parameters") or {}).get("aspect_ratio", "9:16") == "9:16"
            tight_framing = vertical and all(
                (tier := classify_framing_tier(index[s][1].get("camera", {}).get("framing", ""))) and tier[0] >= 3
                for s in before)
            for cid in sorted(missing):
                if tight_framing and cid not in present[i]:
                    continue  # A distant character can remain outside a tight frame.
                if not _declared_departure(cid, rows):
                    warnings.append(f"{segments[i].get('segment_id')} 漏挂前后段共享的背景在场角色 {cid}，人物易凭空消失后闪现")

    prop_lexicon = _build_prop_lexicon(narrative, categories)
    if prop_lexicon:
        active_props: dict[str, None] = {}
        for idx, seg in enumerate(segments):
            if idx > 0 and (idx - 1) not in continuous_edges:
                active_props.clear()
            unmounted = [pid for pid in active_props if pid not in mounted_images[idx] and pid in prop_lexicon]
            if idx > 0 and unmounted:
                seg_id = str(seg.get("segment_id") or f"SEG-{idx + 1:02d}")
                _, visual_body, audio_body = _split_prompt_zones(str(seg.get("prompt") or ""))
                vis_clean = _NEGATED_CLAUSE_RE.sub("", visual_body)
                aud_clean = _NEGATED_CLAUSE_RE.sub("", audio_body)
                tier1_pids: set[str] = set()
                for pid in unmounted:
                    meta = prop_lexicon[pid]
                    if any(ep in vis_clean for ep in meta["exact_phrases"]):
                        warnings.append(f"{seg_id} 正文提及前序同空间道具 {pid}（{meta['name']}），疑似漏挂该道具母图")
                        tier1_pids.add(pid)
                tier2_groups: dict[str, list[str]] = {}
                for pid in unmounted:
                    if pid in tier1_pids:
                        continue
                    meta = prop_lexicon[pid]
                    hit_word = next((gt for gt in meta["generic_terms"] if gt in vis_clean), None)
                    if hit_word is None:
                        hit_word = next(
                            (w for w in [*meta["exact_phrases"], *meta["generic_terms"]] if w in aud_clean),
                            None,
                        )
                    if hit_word:
                        tier2_groups.setdefault(hit_word, []).append(pid)
                for hit_word, pids in tier2_groups.items():
                    cands = "、".join(f"{p}（{prop_lexicon[p]['name']}）" for p in pids)
                    warnings.append(
                        f"{seg_id} 提及「{hit_word}」（前序同空间候选道具：{cands}）；"
                        "请核对该道具本段是否镜内可见（排除纯画外音），若入画请补挂对应母图并对齐器物材质"
                    )
            ids = [sid for sid in shot_lists[idx] if sid in index]
            tail_ids = list(ids)
            for k in range(len(ids) - 1):
                if not continuous(ids[k], ids[k + 1]):
                    active_props.clear()
                    tail_ids = ids[k + 1:]
            tail_set = set(tail_ids)
            for m in materials[idx]:
                if m.get("kind", "image") != "image":
                    continue
                m_shots = m.get("source_shot_ids")
                if isinstance(m_shots, list) and m_shots and tail_set and not (set(m_shots) & tail_set):
                    continue
                for aid in [m.get("asset_id") or _material_id(m), *(m.get("entity_ids") or [])]:
                    if (isinstance(aid, str) and aid.startswith("AST-")
                            and asset_kind(aid, categories, _material_roles(m), m.get("output_id") or "") == "prop"):
                        active_props[aid] = None
            for sid in tail_ids:
                for aid in index[sid][1].get("source_asset_requirement_ids", []):
                    if isinstance(aid, str) and aid in prop_lexicon and (
                        aid.startswith("AST-PR-") or asset_kind(aid, categories) == "prop"
                    ):
                        active_props[aid] = None
    return warnings


def scan_segment_craft_warnings(
    prompt: str,
    *,
    product_id: str = '',
    product_usage: str = '',
    duration_seconds: float | None = None,
    source_audio: list[dict] | None = None,
    materials: list[dict] | None = None,
    segment_id: str = '',
    narrative: Mapping[str, Any] | None = None,
    director_shots: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Non-blocking craft guardrails distilled from real Seedance 2.5 post-mortems."""
    text = prompt if isinstance(prompt, str) else ''
    if not text.strip():
        return []
    prefix = f'{segment_id}: ' if segment_id else ''
    warnings: list[str] = []
    pre_constraints = re.split(r'(?:\[|【)\s*(?:约束|限制)\s*(?:\]|】)', text, maxsplit=1)[0]
    material_section, visual_body, _ = _split_prompt_zones(text)

    if product_id == 'creator-polishing-mask-2' and _CREATOR_MASK_ON_SKIN_RE.search(text):
        hit = _CREATOR_MASK_MISLEADING_FILM_RE.search(pre_constraints)
        if hit:
            warnings.append(
                f'{prefix}检测到「{hit.group(0)}」——造物者温泉酸真人上脸确认质地为'
                '「半透明乳白色胶体乳膜（湿润贴肤、保留柔和乳白刷痕）」，写「泡沫薄膜/透明贴膜」易诱发边缘生硬的果冻贴片感'
            )

    if _WIPE_ACTION_RE.search(text) and not _PRE_WIPE_RESIDUE_RE.search(text):
        warnings.append(
            f'{prefix}检测到湿巾擦除验效动作但未显式锁死擦拭前起幅残余胶膜/料体状态，'
            '切镜瞬间易直接退回干净母版脸失去一擦即净反差；建议先写「起幅脸颊/手背仍覆有明显半透明乳白水润胶膜，湿巾贴合擦过之处露出透亮裸肌」'
        )

    has_os_mode = any(
        isinstance(sa, dict)
        and any(
            isinstance(d, dict) and str(d.get('delivery_mode') or '').upper() in {'VOICEOVER', 'INNER_MONOLOGUE', 'OS'}
            for d in (sa.get('dialogue') or [])
        )
        for sa in (source_audio or [])
    )
    if (has_os_mode or _INNER_MONOLOGUE_RE.search(text)) and _LIP_MOVING_SPEECH_RE.search(text) and not _CLOSED_LIPS_RE.search(text):
        warnings.append(
            f'{prefix}检测到内心独白（OS）与「自语/开口」混用，易导致人物张嘴动口型穿帮；'
            '建议改为「双唇轻抿微笑不开口（闭唇无口型），画外内心独白音：“……”」'
        )

    spoken_count = sum(
        len(str(d.get('text') or '').strip())
        for sa in (source_audio or [])
        if isinstance(sa, dict)
        for d in (sa.get('dialogue') or [])
        if isinstance(d, dict) and str(d.get('delivery_mode') or '').upper() != 'ON_SCREEN_TEXT'
    )
    if source_audio is not None and spoken_count == 0 and '[声音]' in text and not _SILENT_BAN_MELODY_RE.search(text):
        warnings.append(
            f'{prefix}本段为无对白默剧段，Seedance 2.5 易自动垫入拨弦/钢琴旋律；'
            '建议在 [声音] 显式写明「纯环境底声与动作拟音，严禁任何拨弦、钢琴等器乐旋律配乐」'
        )

    layouts = [m for m in materials or [] if is_featureless_layout_material(m)]

    def is_position_map(material):
        name = str(material.get("path") or material.get("path_or_url") or material.get("abs_path") or "")
        return ("spatial_anchor" in _material_roles(material)
                or any(token in Path(name).name for token in ("位置关系图", "位置关系约束图")))

    if any(is_position_map(m) for m in layouts):
        position_only = re.search(r"(?:仅|只)[^。；\n]{0,32}(?:方位|位置|站位|构图|谁在左)", text)
        off_camera = re.search(
            r"(?:禁止|严禁|不得|不可|不能|不)(?:作为|用作)(?:成片)?(?:分镜|镜头)"
            r"|(?:禁止|严禁|不得|不能|不要|不把|不将)[^。；，\n]{0,32}(?:图|素体|人偶)[^。；，\n]{0,24}(?:成片|镜头|分镜)"
            r"|(?:图|素体|人偶)[^。；，\n]{0,6}(?:禁止|严禁|不得|不能|不可)[^。；，\n]{0,12}(?:入镜|成片|镜头|分镜)", text)
        if not (position_only and off_camera):
            warnings.append(f'{prefix}请在 [素材分工] 声明位置关系图仅作人物与家具方位约束，严禁将俯视示意图或素体人偶拍进成片镜头。')
    if any(not is_position_map(m) for m in layouts):
        if not _ROUGH_LINE_EXCLUSION_RE.search(text):
            warnings.append(
                f'{prefix}本段绑定了粗线稿/构图故事板，建议在 [素材分工] 显式声明'
                '「仅取构图与动作顺序，不借用黑白粗线画风、分格黑框与底部文字」'
            )

    if material_section and isinstance(narrative, Mapping) and materials:
        char_wardrobes: dict[str, list[dict[str, Any]]] = {
            str(req['asset_id']): [w for w in (req.get('wardrobe_states') or []) if isinstance(w, Mapping)]
            for req in (narrative.get('asset_requirements') or [])
            if isinstance(req, Mapping) and req.get('asset_id') and req.get('wardrobe_states')
        }
        ref_clauses = _extract_image_ref_clauses(material_section)
        img_counter = 0
        for mat in materials:
            if not isinstance(mat, Mapping):
                continue
            if mat.get('kind', 'image') == 'image':
                img_counter += 1
            else:
                continue
            ref_tag = str(mat.get('reference') or f'@图片{img_counter}')
            raw_ref = str(mat.get('ref') or '')
            ast_id = str(mat.get('asset_id') or (raw_ref.split('@', 1)[0] if raw_ref else '')).strip()
            out_id = str(mat.get('output_id') or (raw_ref.split('@', 1)[1] if '@' in raw_ref else '')).strip()
            ws_list = char_wardrobes.get(ast_id) or []
            if not ws_list or ref_tag not in ref_clauses:
                continue
            clause = '；'.join(ref_clauses[ref_tag])
            if _FACE_ONLY_EXEMPT_RE.search(clause):
                continue
            bound_ws = next((w for w in ws_list if str(w.get('output_id') or '') == out_id and out_id), None)
            if bound_ws is None and len(ws_list) == 1 and not ws_list[0].get('output_id'):
                cand_name = str(ws_list[0].get('name') or '').strip()
                if cand_name and not cand_name.endswith('默认造型'):
                    bound_ws = ws_list[0]
            if bound_ws is None:
                continue
            bound_name = str(bound_ws.get('name') or '').strip()
            other_hit = next(
                (
                    str(w.get('name') or '').strip()
                    for w in ws_list
                    if w is not bound_ws
                    and _text(w.get('name'))
                    and str(w.get('name')).strip() != bound_name
                    and str(w.get('name')).strip() in clause
                ),
                None,
            )
            apron_mismatch = (
                '围裙' not in bound_name
                and '围裙' in _NEGATED_APRON_RE.sub('', clause)
            )
            binding_desc = f'{ast_id}@{out_id}' if out_id else ast_id
            if other_hit or apron_mismatch:
                wrong_label = other_hit or '围裙'
                warnings.append(
                    f'{prefix}[素材分工] 中 {ref_tag}（绑定 {binding_desc}，所绑造型「{bound_name}」）'
                    f'写出了不一致造型「{wrong_label}」，请核对所绑 output_id 图面实际服装与 [素材分工] 基准行一致'
                )
            elif bound_name and bound_name not in clause and _WARDROBE_REWRITE_RE.search(clause):
                warnings.append(
                    f'{prefix}[素材分工] 中 {ref_tag}（绑定 {binding_desc}）改写了衣着词但未包含标准造型名「{bound_name}」，'
                    f'建议在基准行直接带出「{bound_name}」以防漏写外搭引发跨段脱穿跳变'
                )

    split_hit = _SPLIT_SCREEN_RHETORIC_RE.search(_NEGATED_CLAUSE_RE.sub('', pre_constraints))
    if split_hit and not _director_allows_split_screen(director_shots):
        warnings.append(
            f'{prefix}检测到「{split_hit.group(0)}」——Seedance 2.5 易将修辞性分割词硬切为独立双画面分屏；'
            '请改写为「同一连续实景空间内，透过前景门框/隔断竖梃纵深遮挡局部，两人仍共用同一背景空间」'
        )

    screen_zone = _NEGATED_CLAUSE_RE.sub('', visual_body or pre_constraints)
    screen_hit = _DENSE_TEXT_SCREEN_RE.search(screen_zone)
    if screen_hit and not _has_screen_reference_material(materials, material_section):
        warnings.append(
            f'{prefix}检测到无屏幕参考图的密集文字屏幕描写（「{screen_hit.group(0)}」），480p 直出极易汉字粘连乱码；'
            '请按「观众是否必须读懂原文」二分：无需逐字读懂时改拍滑动动作/屏幕微光或过肩+看屏反应；'
            '必须读懂原文时优先挂已确认屏幕资产图或走后期贴屏（即便保留 ≤2 行大字短句，也必须在最终输出尺寸与正常播放倍速下逐字验读字形与停留时长）'
        )

    roar_hit = _EXAGGERATED_ROAR_RE.search(text)
    if roar_hit:
        warnings.append(
            f'{prefix}检测到脸谱化夸张表演词「{roar_hit.group(0)}」，易诱发 Seedance 2.5 五官扭曲；'
            '建议改用生活化克制微动作支点（如攥衣角、指节叩桌、摩挲杯壁、隔屏探头对视）'
        )

    real_use_ctx = (
        str(product_usage or '') == 'real_use'
        or any(
            isinstance(m, Mapping)
            and (
                m.get('kind') == 'video'
                or m.get('product_reference_id')
                or str(m.get('ref') or '').startswith('PROD:')
            )
            for m in (materials or [])
        )
        or any(isinstance(sh, Mapping) and _shot_has_product_operation(sh) for sh in (director_shots or []))
    )
    if real_use_ctx:
        body_zone = visual_body or pre_constraints
        dur_val = float(duration_seconds) if _positive_seconds(duration_seconds) else None
        if _is_facial_apply_text(body_zone):
            if not _has_closeup_or_tight_framing(body_zone):
                warnings.append(
                    f'{prefix}产品涂抹段建议采用「近景」或「特写」（推荐配合镜头跟随刷具/手部微推），'
                    '避免中近景/中全景人脸占比偏小导致刷过不出膜'
                )
            if dur_val is not None and dur_val < 15.0 and not director_shots:
                warnings.append(
                    f'{prefix}产品涂抹实操段当前时长 {dur_val:g} 秒偏短；建议留足 15–22 秒物理上膜时间'
                )
        if _PRODUCT_STIR_MIX_RE.search(body_zone) and dur_val is not None and dur_val < 14.0 and not director_shots:
            warnings.append(
                f'{prefix}产品调配/搅拌段当前时长 {dur_val:g} 秒偏短；建议留足 14–20 秒完整呈现挤料起泡与挂刷质地'
            )
        wipe_match = _first_facial_wipe_match(body_zone)
        if wipe_match:
            wipe_tail = body_zone[max(0, wipe_match.start() - 35):]
            if not _has_tight_closeup_framing(wipe_tail):
                warnings.append(
                    f'{prefix}面部产品擦除动作建议采用「特写」景别，清晰呈现湿巾贴肤擦过露出水润裸肌的质地变化'
                )
            if dur_val is not None and dur_val < 15.0 and not director_shots:
                warnings.append(
                    f'{prefix}面部产品擦除与效果展示段当前时长 {dur_val:g} 秒偏短；建议留足 15–20 秒'
                )
            after_wipe = body_zone[wipe_match.start():]
            if not _POST_USE_SHOWCASE_RE.search(after_wipe):
                warnings.append(
                    f'{prefix}面部擦除完成后未见明显的「用后美好效果展示」停留；'
                    '建议在擦净后保留一段画面展示使用完产品后的水润好皮肤光泽与使用者本人舒展微笑/互动状态'
                )

    return warnings
