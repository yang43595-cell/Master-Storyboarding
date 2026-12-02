"""Shared Redframe video draft UI controls and Seedance canvas node helpers."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
import hashlib
from itertools import combinations, permutations
import json
import math
from pathlib import Path
import re
import time

from .prompt_body import reference_aliases as _aliases
from .media_types import MEDIA_EXTENSIONS
from .native_references import redframe_reference_labels
from .redframe_image_ui import ImageUIError, RedframeImageUI, _ident
from .redframe_workspace import NativeTag, RedframeWorkspace, _canvas_id, _image_output_path, block_media_preloads, suspend_dom_image_preloads, video_generation_records

_SEEDANCE_MODEL = ['volcengineArkVideo', 'doubao-seedance-2-5-260628']
_SEEDANCE_REFERENCE_MODE = ['imageReference:30', 'videoReference:10', 'audioReference:10']
_SEEDANCE_REFERENCE_MODES = [list(mode) for mode in permutations(_SEEDANCE_REFERENCE_MODE)]


def canvas_nodes(graph):
    nodes = graph['nodes']
    registered = {node['id']: node for node in nodes}
    if len(registered) != len(nodes):
        raise ValueError('画布返回重复节点 ID')
    return registered


def verify_saved(workspace, expected_nodes, timeout=15):
    """Confirm persisted IDs (None) or exact draft contents; never retry a mutation."""
    if not expected_nodes:
        raise ValueError('保存确认须有准确草稿节点 ID')
    stop = time.monotonic() + timeout
    changed = list(expected_nodes)
    while True:
        if timeout > 0:
            budget_ms = min(workspace.read_budget, int((stop - time.monotonic()) * 1000))
            if budget_ms <= 0:
                break
            snapshot = workspace.read_canvas(budget_ms=budget_ms)
        else:
            snapshot = workspace.read_canvas()
        nodes = canvas_nodes(snapshot)
        changed = [ident for ident, expected in expected_nodes.items()
                   if ident not in nodes or (expected is not None and nodes[ident] != expected)
                   or nodes[ident].get('type') != 'remote-videoGenerationNode']
        if not changed:
            return snapshot
        remaining = stop - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1, remaining))
    raise ValueError('保存未在持久画布确证；先保留原节点 ID：' + ', '.join(changed))


def _draft_data(node, node_id):
    data = node.get('data') if node and node.get('type') == 'remote-videoGenerationNode' else None
    if not isinstance(data, dict):
        raise ValueError(f'视频草稿节点身份不符：{node_id}')
    if video_generation_records(data):
        raise ValueError(f'视频草稿节点已有生成记录：{node_id}')
    return data


def _native_content(ident, data, media, kinds, models, *, linked=False, read_source=False):
    if not read_source and data.get('outputs') not in ({}, None):
        raise ValueError(f'{ident} 缺少草稿节点的空输出字段')
    mode = data['videoMode']
    model_name, capabilities = models[mode]
    if (json.loads(data['model']) != [capabilities['providerId'], capabilities['modelId']]
            or json.loads(data['mode']) not in capabilities['mode']):
        raise ValueError(f'{ident} 的实际模型或参考模式与本轮能力不符')
    names = dict(enumerate(redframe_reference_labels(kinds), 1))
    token_pattern = r'\{\{ref (\d+)\}\}'
    mentions = []
    slots_by_identity = {(item['node_id'], item['media_id']): slot
                         for slot, item in enumerate(media, 1)}
    if len(slots_by_identity) != len(media):
        raise ValueError(f'{ident} 的实际参考身份重复')
    native_to_source = {}
    rich_lines = []
    native_marks = []
    for line in data['promptModel']:
        parts = []
        for token in line:
            if token.get('type') == 'Write' and isinstance(token.get('text'), str):
                parts.append(token['text'])
                continue
            if token.get('type') != 'Custom':
                raise ValueError(f'{ident} 的富文本包含未知内容')
            ((node_id, media_id), value), = NativeTag(token['html']).refs
            match = re.fullmatch(token_pattern, value)
            if match is None:
                raise ValueError(f'{ident} 的原生提示词引用编号无效')
            index = int(match[1])
            slot = slots_by_identity.get((node_id, media_id))
            if (not 1 <= index <= len(media) or slot is None
                    or (not linked and slot != index)
                    or native_to_source.get(index, slot) != slot):
                raise ValueError(f'{ident} 的原生提示词引用和实际槽不符')
            native_to_source[index] = slot
            parts.append(value)
            native_marks.append(match[1])
            mentions.append({'node_id': node_id, 'media_id': media_id, 'entity_type': 'reference',
                             'native_noneditable_entity': True})
        rich_lines.append(''.join(parts))
    if (len(set(native_to_source.values())) != len(native_to_source)
            or '\n'.join(rich_lines).replace('\ufeff', '') != data['prompt'].replace('\ufeff', '')
            or re.findall(token_pattern, data['prompt']) != native_marks):
        raise ValueError(f'{ident} 的正文与富文本或实际引用实体不一致')
    prompt = re.sub(token_pattern, lambda m: names[native_to_source[int(m[1])]],
                    data['prompt']).replace('\ufeff', '')
    parameters = {'model': model_name, 'aspect_ratio': data['ratio'],
                  'resolution': data['resolution'].lower(), 'duration': data['duration'],
                  'reference_mode': mode}
    return prompt, parameters, mentions


@contextmanager
def open_workspace(host_browser, target_url, project_id, *, canvas_file=None, block_media_preload: bool = True,
                   image_preload_scope: ExitStack | None = None):
    _canvas_id(target_url)
    routes = image_preload_scope if image_preload_scope is not None else ExitStack()
    with host_browser(redframe=True) as context, routes:
        page = context.new_page()
        workspace = RedframeWorkspace(page, project_id, canvas_file=canvas_file, target_url=target_url)
        if block_media_preload:
            block_media_preloads(page)
        if image_preload_scope is not None:
            routes.enter_context(suspend_dom_image_preloads(page))
        page.goto(target_url, wait_until='domcontentloaded', timeout=15000)
        yield workspace


class RedframeVideoDraftUI(RedframeImageUI):
    """Native draft controls for one target workspace, with no generate action."""

    def _draft_locator(self, node_id):
        self.assert_target()
        node = canvas_nodes(self.workspace.read_canvas()).get(_ident(node_id))
        _draft_data(node, node_id)
        return self.page.locator(f'[data-id="{node_id}"]')

    _draft_created = None
    _resume_only = False

    def create_video_draft(self, x, y, label):
        if self._resume_only:
            raise ValueError('续作须使用原草稿节点，不能再新建')
        if not isinstance(label, str) or not label.strip():
            raise ValueError('请为视频草稿提供明确名称')
        node_id = self._new_node(x, y, menu_name='视频', generation_kind='remote-videoGenerationNode')
        if self._draft_created is not None:
            self._draft_created(node_id)
        locator = self._draft_locator(node_id)
        locator.locator('.labelText').dblclick(timeout=self.timeout)
        title = locator.get_by_label('节点名称', exact=True)
        title.fill(label, timeout=self.timeout)
        title.press('Enter', timeout=self.timeout)
        self._wait_canvas(lambda g: canvas_nodes(g)[node_id]['data'].get('label') == label or None,
                          'save video draft label')
        return node_id

    def upload_draft_reference(self, path, x, y, label):
        if not isinstance(label, str) or not label.strip():
            raise ValueError('请为参考素材卡提供明确名称')
        checksum = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        try:
            source_id = self.upload_source(path, x, y)
        except ImageUIError as exc:
            if not exc.mutation_unknown or not hasattr(exc, 'previous_node_ids'):
                raise
            previous = set(exc.previous_node_ids)

            def recover(graph):
                matches = [node for node in graph['nodes'] if node['id'] not in previous
                           and node['type'] == 'remote-imageNode']
                if len(matches) > 1:
                    raise ValueError('上传后发现多个新素材卡，请核对原画布')
                return matches[0]['id'] if matches else None

            source_id = self._wait_canvas(recover, 'recover original draft reference', timeout=30)
        source = canvas_nodes(self.workspace.read_canvas())[source_id]
        actual, = self.workspace.digest_image_outputs([source])
        if actual.get('sha256') != checksum:
            raise ValueError(f'素材原件回读与本次上传不符：{source_id}')
        self.rename(source_id, label)
        return source_id

    def connect_reference(self, source_id, node_id, *, source_port='image'):
        def validate_target(graph, target_id):
            _draft_data(canvas_nodes(graph).get(target_id), target_id)

        self.close_dialog()
        self._click(self.page.get_by_role('button', name='适应视图', exact=True), 'fit video reference ports')
        self._connect(source_id, node_id, 'remote-videoGenerationNode', source_port=source_port,
                      save_timeout=35, validate_target=validate_target)

    def drag_duration(self, node_id, seconds):
        if type(seconds) is not int:
            raise ValueError('时长须为整数秒')
        self.close_dialog()
        locator = self._draft_locator(node_id)
        self._click(locator.locator('.labelText'), 'focus video draft', node_id=node_id)
        duration_control = locator.get_by_role('button', name='选择视频生成时长', exact=True)
        self._unique(duration_control, 'open video duration').evaluate('(control) => control.click()')
        slider = self.page.locator('input[type="range"][aria-label="视频时长滑块"]:visible')
        slider.wait_for(state='visible', timeout=self.timeout)
        value = self._unique(slider, 'video duration track').evaluate('''input => {
            const r = input.getBoundingClientRect();
            const marks = [...input.closest('.durationTrack').querySelectorAll('.durationMarks span')];
            return {min: +input.min, max: +input.max, step: +input.step, value: +input.value,
                    seconds: parseInt(input.getAttribute('aria-valuetext'), 10),
                    first: Number(marks[0]?.textContent), last: Number(marks.at(-1)?.textContent),
                    x: r.x, y: r.y, width: r.width, height: r.height};
        }''')
        span = value['max'] - value['min']
        if (span <= 0 or value['step'] != 1 or value['last'] - value['first'] != span
                or value['seconds'] != value['first'] + value['value'] - value['min']
                or not value['first'] <= seconds <= value['last'] or value['width'] <= 12):
            raise ValueError(f'视频时长轨道刻度与本轮秒数不符：{node_id}')
        if value['seconds'] != seconds:
            # The observed native thumb spans 12 CSS px. Its center stops inside the track edges.
            left = value['x'] + 6
            length = value['width'] - 12
            current_x = left + (value['seconds'] - value['first']) * length / span
            target_x = left + (seconds - value['first']) * length / span
            y = value['y'] + value['height'] / 2
            self.page.mouse.move(current_x, y)
            self.page.mouse.down()
            try:
                self.page.mouse.move(target_x, y, steps=18)
            finally:
                self.page.mouse.up()
            if slider.get_attribute('aria-valuetext') != f'{seconds}秒':
                raise ValueError(f'视频时长轨道未到达 {seconds} 秒：{node_id}')
        return self._wait_canvas(
            lambda g: next((node for node in g['nodes'] if node['id'] == node_id
                            and node['data'].get('duration') == seconds), None),
            'save video duration', timeout=35)

    def refresh_linked_draft(self, node_id, source_id, expected, reference_path):
        self.page.reload(wait_until='domcontentloaded')
        self.assert_target()
        snapshot = verify_saved(self.workspace, {node_id: expected})
        nodes = canvas_nodes(snapshot)
        data = _draft_data(nodes[node_id], node_id)
        edges = [edge for edge in snapshot['edges'] if
                 (edge.get('source'), edge.get('sourceHandle'), edge.get('target'), edge.get('targetHandle'))
                 == (source_id, 'image', node_id, 'in')]
        if len(edges) != 1:
            raise ValueError(f'刷新后未确认唯一参考连线：{node_id}')
        actual, = self.workspace.digest_image_outputs([nodes[source_id]])
        if actual.get('sha256') != hashlib.sha256(Path(reference_path).read_bytes()).hexdigest():
            raise ValueError(f'刷新后的参考原件与本次上传不符：{source_id}')
        return {'node_id': node_id, 'duration': data['duration'], 'source_id': source_id,
                'edge_id': edges[0]['id'], 'reference_sha256': actual['sha256']}



def clean_video_draft(node):
    data = node.get('data') if node and node.get('type') == 'remote-videoGenerationNode' else None
    return isinstance(data, dict) and not video_generation_records(data) and data.get('outputs') in ({}, None)


def removable_drafts(graph, candidates):
    nodes = _nodes(graph)
    unused = {nid for nid in candidates if clean_video_draft(nodes.get(nid))}
    # A retained consumer also protects its inputs, including chains of retired drafts.
    while True:
        consumed = {e['source'] for e in graph.get('edges', []) if e['target'] not in unused}
        if not consumed.intersection(unused):
            return unused
        unused.difference_update(consumed)


def _ancestor_ids(nodes, nid):
    seen = {nid}
    while parent := nodes[nid].get("parentNode"):
        if parent in seen or parent not in nodes:
            raise ValueError(f"画布父框缺失或循环：{nid} -> {parent}")
        yield parent
        seen.add(parent)
        nid = parent


def world_position(nodes, nid):
    chain = [nodes[key].get("position", {}) for key in (nid, *_ancestor_ids(nodes, nid))]
    return tuple(sum(pos.get(axis, 0) for pos in chain) for axis in ("x", "y"))


def _parent_first(rows):
    nodes = canvas_nodes({"nodes": rows})
    ordered = {}
    for nid in nodes:
        for key in reversed([nid, *_ancestor_ids(nodes, nid)]):
            ordered[key] = nodes[key]
    return list(ordered.values())


def _video_data(node):
    data = node['data']
    if not clean_video_draft(node):
        raise ValueError(f"目标不是未生成的视频草稿：{node['id']}")
    return data


def _nodes(graph):
    return {row['id']: row for row in graph['nodes']}


def _label(node):
    return (node.get('data') or {}).get('label')


def _fit(ui):
    ui.page.get_by_role('button', name='适应视图', exact=True).click(timeout=9000)
    ui.page.wait_for_timeout(500)


def _empty_point(ui):
    _fit(ui)
    return ui.page.evaluate('''() => {
        const pane = document.querySelector('.vue-flow__pane');
        const r = pane.getBoundingClientRect();
        for (let y = r.bottom - 110; y > r.top + 130; y -= 48) {
            for (let x = r.right - 110; x > r.left + 70; x -= 53) {
                if (document.elementFromPoint(x,y) === pane) return [x,y];
            }
        }
        throw Error('画布缺少已核对空位');
    }''')


def _position(ui, positions, protect_generated=False):
    graph = ui.workspace.read_canvas()
    changed = apply_group_layout_to_graph(graph, positions)
    if protect_generated:
        after = _nodes(changed)
        for ident, node in _nodes(graph).items():
            if node.get("type") == "remote-videoGenerationNode" and not clean_video_draft(node) and after[ident] != node:
                raise ValueError(f"已生成节点布局发生变化：{ident}")
    if graph != changed:
        ui.workspace.write_canvas(graph, changed)
        _reload(ui)


def _reload(ui):
    ui.page.reload(wait_until='domcontentloaded', timeout=30000)
    ui.page.get_by_role('button', name='适应视图', exact=True).wait_for(timeout=60000)
    ui.assert_target()


def _native_tokens(data):
    tokens = {}
    for line in data.get('promptModel') or []:
        for token in line:
            if token['type'] == 'Custom':
                (identity, mark), = NativeTag(token['html']).refs
                tokens[tuple(identity)] = (mark, token)
    return tokens


def _editor_node(ui, node_id):
    ui.close_dialog()
    host = ui._draft_locator(node_id)
    host.locator('.labelText').evaluate('(element) => element.click()', timeout=9000)
    return host


def _set_duration(ui, node_id, seconds):
    _fit(ui)
    host = _editor_node(ui, node_id)
    slider = ui.page.locator('input[type="range"][aria-label="视频时长滑块"]:visible')
    if not slider.count():
        host.get_by_role('button', name='选择视频生成时长', exact=True).evaluate('(e) => e.click()')
    slider.wait_for(timeout=9000)
    value, low, high, step, first = slider.evaluate('''e => [Number(e.value),Number(e.min),Number(e.max),
        Number(e.step),Number(e.closest('.durationTrack').querySelector('.durationMarks span').textContent)]''')
    desired = low + seconds - first
    if step != 1 or not low <= desired <= high:
        raise ValueError(f'{node_id} 的实际时长轨道不支持 {seconds} 秒')
    key = 'ArrowRight' if value < desired else 'ArrowLeft'
    for _ in range(abs(desired - value)):
        slider.press(key, timeout=7000)
    if slider.get_attribute('aria-valuetext') != f'{seconds}秒':
        raise ValueError(f'{node_id} 的实际时长轨道未到达 {seconds} 秒')
    ui._wait_canvas(lambda graph: _video_data(_nodes(graph)[node_id])['duration'] == seconds or None,
                    '保存整秒时长', timeout=35)


def _upload_video(ui, node_id, source_path, slot_count):
    host = _editor_node(ui, node_id)
    with ui.page.expect_file_chooser(timeout=12000) as picker:
        host.get_by_role('button', name='添加图片或视频参考', exact=True).evaluate('(element) => element.click()')
    picker.value.set_files(str(source_path), timeout=15000)
    ui._wait_canvas(lambda graph: len(_video_data(_nodes(graph)[node_id]).get('localReferences', {}).get('in', [])) == slot_count
                    or None, '保存直传视频引用', timeout=55)


def _wire_image_slots(ui, groups, state):
    pairs = [(state['assets'][m['reference'][1:]], state['nodes'][g['id']])
             for g in groups for m in g['materials'] if _media_kind(m) == 'image']
    if not pairs:
        return
    graph = ui.workspace.read_canvas()
    def signature(edge):
        return edge['source'], edge['sourceHandle'], edge['target'], edge['targetHandle']
    nodes = _nodes(graph)
    for target in {target for _, target in pairs}:
        _video_data(nodes[target])
    source_ids = {source for source, _ in pairs}
    first = next((edge for edge in graph['edges'] if edge['sourceHandle'] == 'image'
                  and edge['targetHandle'] == 'in' and edge['source'] in source_ids
                  and nodes.get(edge['target'], {}).get('type') == 'remote-videoGenerationNode'), None)
    if first is None:
        ui.connect_reference(*pairs[0])
        graph = ui.workspace.read_canvas()
        first, = (edge for edge in graph['edges'] if signature(edge) == (pairs[0][0], 'image', pairs[0][1], 'in'))
    for ids, port in (({s for s, _ in pairs}, 'image'), ({t for _, t in pairs}, 'in')):
        for ident in ids:
            if ui.page.locator(f'[data-nodeid="{ident}"][data-handleid="{port}"]').count() != 1:
                raise ValueError(f'未观察到唯一原生图片连线端口：{ident}/{port}')
    out = deepcopy(graph)
    known = {signature(edge) for edge in graph['edges']}
    style = {key: deepcopy(value) for key, value in first.items()
             if key in ('type', 'updatable', 'selectable', 'focusable', 'data', 'label',
                        'interactionWidth', 'animated')}
    for source, target in pairs:
        if (source, 'image', target, 'in') not in known:
            out['edges'].append({**style, 'id': f'vueflow__edge-{source}image-{target}in',
                                 'source': source, 'sourceHandle': 'image', 'target': target, 'targetHandle': 'in'})
    if out != graph:
        ui.workspace.write_canvas(graph, out)
        _reload(ui)
    _actual = [signature(edge) for edge in ui.workspace.read_canvas()['edges']]
    if any(_actual.count((source, 'image', target, 'in')) != 1 for source, target in pairs):
        raise ValueError('刷新后缺少准确的图片输入连线')


def _insert_references(ui, node_id, labels):
    _fit(ui)
    host = _editor_node(ui, node_id)
    editor = host.get_by_role('textbox', name='生成提示词', exact=True)
    for label in labels:
        editor.evaluate('''e=>{e.focus();const span=[...e.querySelectorAll('[data-set-richtype="richWrite"]')].at(-1);
            if(!span)throw Error('missing text span');const r=document.createRange();r.selectNodeContents(span);
            r.collapse(false);const s=window.getSelection();s.removeAllRanges();s.addRange(r)}''')
        host.get_by_role('button', name='引用参考素材', exact=True).evaluate('(element) => element.click()')
        option = ui.page.get_by_text(label, exact=True)
        option.wait_for(state='visible', timeout=10000)
        option.evaluate('(element) => element.click()')
        ui.page.wait_for_timeout(130)


def _serialize(group, identities, tokens):
    names = group['reference_keys']
    pattern = _aliases(names)
    lookup = {'@' + key: tokens[ident] for key, ident in zip(names, identities, strict=True)}
    rich = []
    for line in group['prompt'].split('\n'):
        parts, pos = [], 0
        for match in pattern.finditer(line):
            if pos < match.start():
                parts.append({'type': 'Write', 'text': line[pos:match.start()]})
            parts.append(deepcopy(lookup[match[0]][1]))
            pos = match.end()
        if pos < len(line) or not parts:
            parts.append({'type': 'Write', 'text': line[pos:]})
        rich.append(parts)
    return pattern.sub(lambda m: lookup[m[0]][0], group['prompt']), rich


def _media_kind(material):
    """A still stays an image whatever pack role it carries on the plan."""
    suffix = Path(material['path']).suffix.lower()
    if suffix in MEDIA_EXTENSIONS['image']:
        return 'image'
    if suffix in MEDIA_EXTENSIONS['video']:
        return 'video'
    raise ValueError(f"复刻参考须为图像或视频：{material['reference']}")


def _read_images(ui, image_nodes, batch_size=12):
    return read_image_hashes(ui.workspace, image_nodes, batch_size)


def read_image_hashes(workspace, image_nodes, batch_size=12):
    return {row['node_id']: row['sha256']
            for start in range(0, len(image_nodes), batch_size)
            for row in workspace.digest_image_outputs(image_nodes[start:start + batch_size])}


def _read_videos(ui, video_nodes):
    return {row['node_id']: row['sha256'] for row in ui.workspace.digest_video_outputs(video_nodes)}


def _collect(group, node_id, graph, image_ids, slots, *, read_source=False):
    nodes = _nodes(graph)
    node = nodes[node_id]
    data = node['data'] if read_source and node['type'] == 'remote-videoGenerationNode' else _video_data(node)
    actual_edges = [e for e in graph['edges'] if e['target'] == node_id]
    refs = iter(slots)
    identities, ordered = [], []
    tokens = _native_tokens(data)
    for material in group['materials']:
        key = material['reference'][1:]
        if _media_kind(material) == 'image':
            source = image_ids[key]
            edges = [e for e in actual_edges if e['source'] == source and e['sourceHandle'] == 'image'
                     and e['targetHandle'] == 'in']
            if len(edges) != 1:
                raise ValueError(f'{node_id} 缺唯一图片原生连线：{key}')
            identity, = (ident for ident in tokens if ident[0] == source)
        else:
            slot = next(refs, None)
            if slot is None or slot['status'] != 200 or slot['sha256'] != material['sha256']:
                raise ValueError(f'{node_id} 的视频参考回读与分组稿不符：{key}')
            identity = (node_id, slot['media_id'])
        identities.append(identity)
        ordered.append({'node_id': identity[0], 'media_id': identity[1], 'sha256': material['sha256']})
    if next(refs, None) is not None or set(identities) != set(tokens) or len(actual_edges) != (
            len(ordered) - len(slots)):
        raise ValueError(f'{node_id} 的原生素材槽或引用多于分组稿')
    return data, identities, tokens, ordered


def _verify_parameters(data, duration, canvas, *, populated=False):
    # Redframe's observed persistent identity for the selected native model.
    if (canvas['model'] != 'Seedance 2.5'
            or json.loads(data['model']) != _SEEDANCE_MODEL
            or data['videoMode'] != 'reference'
            or (populated and json.loads(data['mode']) not in _SEEDANCE_REFERENCE_MODES)
            or data['ratio'] != canvas['aspect_ratio']
            or data['resolution'].lower() != canvas['resolution'].lower()
            or data['duration'] != duration):
        raise ValueError('红帧原生模型、参考模式、比例、清晰度或时长与本组不符')


def _configure(ui, group, ident, image_ids, project, canvas):
    graph = ui.workspace.read_canvas()
    draft = _nodes(graph)[ident]
    data = _video_data(draft)
    _verify_parameters(data, data['duration'], canvas)
    duration = group['generate_duration_seconds']
    if data['duration'] != duration:
        _set_duration(ui, ident, duration)
        draft = _nodes(ui.workspace.read_canvas())[ident]
    # _wire_image_slots has already persisted and checked every required edge.
    videos = [m for m in group['materials'] if _media_kind(m) == 'video']
    slots = ui.workspace.digest_slots([draft])[ident]
    if ([m['sha256'] for m in videos[:len(slots)]] != [slot['sha256'] for slot in slots]
            or len(slots) > len(videos)):
        raise ValueError(f'{ident} 已有视频素材与目标顺序不符')
    for slot_count, material in enumerate(videos[len(slots):], len(slots) + 1):
        _upload_video(ui, ident, project / material['path'], slot_count)
    labels = [label[1:] for label in redframe_reference_labels(map(_media_kind, group['materials']))]
    data = _video_data(_nodes(ui.workspace.read_canvas())[ident])
    known = _native_tokens(data)
    direct_slots = iter(data.get('localReferences', {}).get('in', []))
    missing = []
    for label, material in zip(labels, group['materials'], strict=True):
        if _media_kind(material) == 'image':
            source_id = image_ids[material['reference'][1:]]
            exists = any(source_id == node_id for node_id, _ in known)
        else:
            exists = (ident, next(direct_slots)['sourceHandle']) in known
        if not exists:
            missing.append(label)
    if missing:
        _insert_references(ui, ident, missing)
    return ui._wait_canvas(lambda graph: len(_native_tokens(_video_data(_nodes(graph)[ident]))) == len(labels)
                           or None, '保存原生引用', timeout=35)


def _rename_new_node(ui, ident, name, *, reload_page=True):
    for attempt in range(4):
        graph = ui.workspace.read_canvas()
        updated = deepcopy(graph)
        target = _nodes(updated)[ident]
        if target['type'] == 'remote-videoGenerationNode':
            _video_data(target)
        target['data']['label'] = name
        if updated != graph:
            try:
                ui.workspace.write_canvas(graph, updated)
            except Exception as exc:
                if 'canvas_changed' in str(exc) and attempt < 3:
                    ui.page.wait_for_timeout(600)
                    continue
                raise
            if reload_page:
                _reload(ui)
        break
    if _label(_nodes(ui.workspace.read_canvas())[ident]) != name:
        raise ValueError(f'原生节点改名未保存：{ident}')


def _reuse_or_create(ui, state, field, key, name, create, save, *, expected_hash=None, reload_after_rename=True,
                     expected_media='image', digest_media=None, superseded_ids=()):
    graph = ui.workspace.read_canvas()
    nodes = _nodes(graph)
    registered = state[field]
    expected_node_type = 'remote-videoNode' if expected_media == 'video' else 'remote-imageNode'
    read_media = digest_media or (_read_videos if expected_media == 'video' else _read_images)
    if key in registered:
        # A registered native ID must always be the exact original card/draft.
        ident = registered[key]
        if ident not in nodes or _label(nodes[ident]) != name:
            raise ValueError(f'已记录节点被移动、改名或删除：{name}')
        return ident
    if marker := state.get('creating'):
        if (marker['field'], marker['key']) != (field, key):
            raise ValueError(f"须先回读结果未知的原节点：{marker['name']}")
        card_ids = {nid for nid, n in nodes.items() if n.get('type') != 'canvasGroup'}
        new_ids = card_ids - set(marker['before_ids'])
        if not new_ids:
            raise ValueError(f'原节点创建结果未知，核实画布前不能再建：{name}')
        found = [ident for ident in new_ids if _label(nodes[ident]) == name]
        observed_id = marker.get('observed_id')
        if observed_id and observed_id in new_ids:
            candidate = nodes[observed_id]
            if expected_hash:
                if read_media(ui, [candidate]).get(observed_id) != expected_hash:
                    raise ValueError(f'创建中的素材字节变化：{name}')
            else:
                _video_data(candidate)
            _rename_new_node(ui, observed_id, name, reload_page=reload_after_rename)
            found = [observed_id]
        if not found and expected_hash and len(new_ids) == 1:
            ident, = new_ids
            if nodes[ident]['type'] == expected_node_type and read_media(ui, [nodes[ident]]).get(ident) == expected_hash:
                _rename_new_node(ui, ident, name, reload_page=reload_after_rename)
                found = [ident]
        if len(found) != 1:
            raise ValueError(f'有未归属的原节点，停止重复创建：{name}')
        ident, = found
        registered[key] = ident
        state.pop('creating')
        save()
        return ident
    elif any(_label(node) == name and node["id"] not in superseded_ids
             for node in nodes.values() if node.get("type") != "canvasGroup"):
        raise ValueError(f'已存在同名节点，不能擅自认领：{name}')
    state['creating'] = {'field': field, 'key': key, 'name': name,
                         'before_ids': sorted(nid for nid, n in nodes.items() if n.get('type') != 'canvasGroup')}
    save()
    ident = create(*_empty_point(ui))
    state['creating']['observed_id'] = ident
    save()
    node = _nodes(ui.workspace.read_canvas())[ident]
    if expected_hash:
        if read_media(ui, [node]).get(ident) != expected_hash:
            raise ValueError(f'上传素材的原件字节不符：{ident}')
    else:
        _video_data(node)
    _rename_new_node(ui, ident, name, reload_page=reload_after_rename)
    registered[key] = ident
    state.pop('creating')
    save()
    return ident


def _check_layout(page, ids):
    boxes = page.locator('.vue-flow__node:visible').evaluate_all(
        '(nodes)=>nodes.map(el=>[el.dataset.id,el.getBoundingClientRect().toJSON()])')
    boxes = [box for ident, box in boxes if ident in ids]
    if len(boxes) != len(ids) or any(max(a['left'], b['left']) < min(a['right'], b['right']) and
                                    max(a['top'], b['top']) < min(a['bottom'], b['bottom'])
                                    for a, b in combinations(boxes, 2)):
        raise ValueError('刷新后草稿节点有缺失或重叠')


def wait_for_images_loaded(page, asset_ids, timeout_ms: int = 90000, *, optional=False):
    ids = sorted(set(asset_ids or ()))
    if not ids:
        return []
    effective_timeout = timeout_ms if optional else max(timeout_ms, min(180000, len(ids) * 6000))
    probe = """(ids) => {
        const nodes = new Map([...document.querySelectorAll('.vue-flow__node')].map(el => [el.dataset.id, el]));
        const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
        return ids.flatMap(id => {
            const el = nodes.get(id);
            const imgs = el ? [...el.querySelectorAll('img')] : [];
            const spinning = el && [...el.querySelectorAll('.ant-spin, .anticon-loading')].some(visible);
            if (!spinning && imgs.length > 0 && imgs.some(img => img.complete && img.naturalWidth > 0)) return [];
            return [{id, scale: el?.offsetWidth ? el.getBoundingClientRect().width / el.offsetWidth : null,
                     imgCount: imgs.length, naturalWidths: imgs.map(img => img.naturalWidth)}];
        });
    }"""
    try:
        page.wait_for_function(f"(ids) => ({probe})(ids).length === 0", arg=ids, timeout=effective_timeout)
    except Exception as exc:
        # Playwright's TimeoutError is separate from the built-in exception.
        if type(exc).__name__ != "TimeoutError":
            raise
        pending = page.evaluate(probe, ids)
        if optional:
            return [row["id"] for row in pending]
        raise TimeoutError(f"图片加载超时（{effective_timeout}ms），未就绪节点：{pending}") from exc
    if not optional:
        page.wait_for_timeout(400)
    return []


def _dom_node_state(page, target_ids):
    return page.evaluate(
        """(ids) => {
            const pane = document.querySelector('.vue-flow__pane').getBoundingClientRect().toJSON();
            const nodes = [...document.querySelectorAll('.vue-flow__node')].map(el => {
                const r = el.getBoundingClientRect().toJSON();
                const lbl = el.querySelector('.labelText, .groupLabel')?.textContent?.trim() ?? null;
                const isGroup = el.classList.contains('vue-flow__node-canvasGroup') || Boolean(el.querySelector('.groupNode'));
                return {
                    id: el.dataset.id,
                    rect: r,
                    ow: el.offsetWidth,
                    oh: el.offsetHeight,
                    label: lbl,
                    isGroup,
                    isTarget: ids.includes(el.dataset.id),
                };
            }).filter(n => n.rect.width > 0 && n.rect.height > 0);
            const sample = nodes.find(n => n.ow > 0 && !n.isGroup) || nodes.find(n => n.ow > 0);
            const scale = sample ? sample.rect.width / sample.ow : 1.0;
            return {pane, scale, nodes};
        }""",
        sorted(target_ids),
    )


def _find_empty_pane_point(page, pane, dx: float = 0.0, dy: float = 0.0):
    pts = page.evaluate(
        """(pane) => {
            const p = document.querySelector('.vue-flow__pane');
            const out = [];
            for (let x = pane.left + 120; x < pane.right - 120; x += 120) {
                for (let y = pane.top + 120; y < pane.bottom - 120; y += 120) {
                    if (document.elementFromPoint(x, y) === p) out.push([x, y]);
                }
            }
            return out;
        }""",
        pane,
    )
    if not pts:
        return ((pane["left"] + pane["right"]) / 2.0, (pane["top"] + pane["bottom"]) / 2.0)
    want_x = (pane["left"] + 200) if dx > 0 else (pane["right"] - 200)
    want_y = (pane["top"] + 200) if dy > 0 else (pane["bottom"] - 200)
    return min(pts, key=lambda pt: abs(pt[0] - want_x) + abs(pt[1] - want_y))


def _collect_overlaps(dom_nodes, check_ids: set[str], label_map: dict[str, str], *, ancestors=None):
    targets = [n for n in dom_nodes if n["id"] in check_ids]
    if len(targets) != len(check_ids):
        raise ValueError(f"画布可见节点缺失：期望 {len(check_ids)} 个，实际 {len(targets)} 个")
    overlaps = []
    min_gap = float("inf")
    for a, b in combinations(targets, 2):
        if ancestors and (a["id"] in ancestors[b["id"]] or b["id"] in ancestors[a["id"]]):
            continue
        ra, rb = a["rect"], b["rect"]
        ix = min(ra["right"], rb["right"]) - max(ra["left"], rb["left"])
        iy = min(ra["bottom"], rb["bottom"]) - max(ra["top"], rb["top"])
        if ix > 0 and iy > 0:
            overlaps.append((label_map.get(a["id"], a["id"]), label_map.get(b["id"], b["id"]), round(ix, 2), round(iy, 2)))
        else:
            gx = max(0.0, max(ra["left"], rb["left"]) - min(ra["right"], rb["right"]))
            gy = max(0.0, max(ra["top"], rb["top"]) - min(ra["bottom"], rb["bottom"]))
            min_gap = min(min_gap, max(gx, gy))
    return overlaps, (0.0 if min_gap == float("inf") else round(min_gap, 2))


def _frame_target_nodes(page, target_ids: set[str], pad_x: int = 50, pad_top: int = 75, pad_bot: int = 70):
    for _ in range(20):
        st = _dom_node_state(page, target_ids)
        pane = st["pane"]
        targets = [n for n in st["nodes"] if n["isTarget"]]
        if not targets:
            raise ValueError("待取景的目标画布节点未在 DOM 中找到")
        min_l = min(n["rect"]["left"] for n in targets)
        max_r = max(n["rect"]["right"] for n in targets)
        min_t = min(n["rect"]["top"] for n in targets)
        max_b = max(n["rect"]["bottom"] for n in targets)
        cur_w, cur_h = max(1.0, max_r - min_l), max(1.0, max_b - min_t)
        avail_w = max(100.0, (pane["right"] - pad_x) - (pane["left"] + pad_x))
        avail_h = max(100.0, (pane["bottom"] - pad_bot) - (pane["top"] + pad_top))
        desired_ratio = min(avail_w / cur_w, avail_h / cur_h)
        cx_cur, cy_cur = (min_l + max_r) / 2.0, (min_t + max_b) / 2.0
        cx_want = (pane["left"] + pad_x + pane["right"] - pad_x) / 2.0
        cy_want = (pane["top"] + pad_top + pane["bottom"] - pad_bot) / 2.0
        dx, dy = cx_want - cx_cur, cy_want - cy_cur
        if abs(dx) > 20 or abs(dy) > 20:
            px, py = _find_empty_pane_point(page, pane, dx, dy)
            step_x = max(-(px - pane["left"] - 40), min(pane["right"] - 40 - px, max(-500.0, min(500.0, dx))))
            step_y = max(-(py - pane["top"] - 40), min(pane["bottom"] - 40 - py, max(-500.0, min(500.0, dy))))
            page.mouse.move(px, py)
            page.mouse.down()
            page.mouse.move(px + step_x, py + step_y, steps=8)
            page.mouse.up()
            page.wait_for_timeout(120)
            continue
        if desired_ratio > 1.05 or desired_ratio < 0.94:
            delta = max(-40, min(40, -round(math.log(desired_ratio) * 55)))
            if delta == 0:
                delta = -2 if desired_ratio > 1 else 2
            page.mouse.move(cx_want, cy_want)
            page.keyboard.down("Control")
            page.mouse.wheel(0, delta)
            page.keyboard.up("Control")
            page.wait_for_timeout(150)
            continue
        break
    page.wait_for_timeout(300)
    return _dom_node_state(page, target_ids)


def layout_image_ids(graph, draft_ids, required=()):
    core_images = set(required)
    core_images.update(edge['source'] for edge in graph.get('edges', [])
                       if edge.get('sourceHandle') == 'image' and edge.get('target') in draft_ids)
    other_images = {node['id'] for node in graph['nodes'] if node['id'] not in core_images
                    and node.get('type') in {'remote-imageNode', 'remote-imageGenerationNode'}
                    and _image_output_path(node)}
    return core_images, other_images


def verify_and_capture_layout(
    page,
    *,
    asset_ids,
    draft_ids,
    image_ids=None,
    required_image_ids=None,
    optional_image_ids=(),
    canvas_nodes_by_id=None,
    label_map: dict[str, str] | None = None,
    capture_dir: Path | None = None,
) -> dict:
    a_set = set(asset_ids or ())
    d_set = set(draft_ids or ())
    images = a_set if image_ids is None else set(image_ids)
    if required_image_ids is not None:
        images = set(required_image_ids)
    own_ids = a_set | d_set
    labels = dict(label_map or {})
    if hasattr(page, "set_viewport_size"):
        page.set_viewport_size({"width": 2480, "height": 1660})
    fit_btn = page.get_by_role("button", name="适应视图", exact=True)
    fit_btn.wait_for(timeout=60000)
    close_btn = page.get_by_role("button", name="关闭对话", exact=True)
    if hasattr(close_btn, "count") and close_btn.count() == 1:
        close_btn.click()
        page.wait_for_timeout(200)
    if own_ids and hasattr(page, "wait_for_function"):
        page.wait_for_function(
            """(ids) => {
                const mounted = new Set([...document.querySelectorAll('.vue-flow__node')].map(el => el.dataset.id));
                return ids.every(id => mounted.has(id));
            }""",
            arg=sorted(own_ids),
            timeout=30000,
        )
    hand_btn = page.get_by_role("button", name="切换抓手/移动工具", exact=True)
    if hand_btn.count():
        hand_btn.click()
        page.wait_for_timeout(200)

    ordered_images = sorted(images)
    for offset in range(0, len(ordered_images), 12):
        batch = set(ordered_images[offset:offset + 12])
        _frame_target_nodes(page, batch)
        wait_for_images_loaded(page, batch)
    fit_btn.click()
    page.wait_for_timeout(600)
    optional = set(optional_image_ids or ()) - images
    degraded = wait_for_images_loaded(page, optional, 5000, optional=True) if optional else []
    st_fit = _dom_node_state(page, own_ids)
    card_dom_nodes = [n for n in st_fit["nodes"] if not n.get("isGroup")]
    group_dom_nodes = [n for n in st_fit["nodes"] if n.get("isGroup")]
    ancestors = {}
    if canvas_nodes_by_id is not None:
        visible = {row["id"]: row for row in st_fit["nodes"]}
        for nid, row in visible.items():
            ancestors[nid] = set(_ancestor_ids(canvas_nodes_by_id, nid))
            parent = canvas_nodes_by_id[nid].get("parentNode")
            if parent and canvas_nodes_by_id[parent].get("type") == "canvasGroup":
                if parent not in visible:
                    raise ValueError(f"可见子卡 {nid} 的父框 {parent} 未显示")
                rect, frame = row["rect"], visible[parent]["rect"]
                if (rect["left"] < frame["left"] - 6 or rect["top"] < frame["top"] - 6
                        or rect["right"] > frame["right"] + 6 or rect["bottom"] > frame["bottom"] + 6):
                    raise ValueError(f"子卡 {nid} 越出父框 {parent} 边界")
    ov_own, gap_fit = _collect_overlaps(card_dom_nodes, own_ids, labels)
    all_dom_ids = {n["id"] for n in card_dom_nodes}
    ov_all, _ = _collect_overlaps(card_dom_nodes, all_dom_ids, labels)
    own_labels = {labels.get(i, i) for i in own_ids}
    ov_vs_other = [item for item in ov_all if (item[0] in own_labels or item[1] in own_labels) and item not in ov_own]
    group_labels = {n["id"]: n.get("label") or n["id"] for n in group_dom_nodes}
    ov_groups, _ = _collect_overlaps(group_dom_nodes, set(group_labels), group_labels, ancestors=ancestors)
    if ov_own or ov_vs_other or ov_groups:
        raise ValueError(f"缩略图加载完成后检测到画布节点或分组框重叠：{ov_own + ov_vs_other + ov_groups}")

    shots: dict[str, str] = {}
    if capture_dir is not None and own_ids:
        out = Path(capture_dir)
        out.mkdir(parents=True, exist_ok=True)
        pan_p = out / "panorama.png"
        page.screenshot(path=str(pan_p))
        shots["panorama"] = str(pan_p)
        if a_set:
            _frame_target_nodes(page, a_set)
            wait_for_images_loaded(page, a_set & images)
            ast_p = out / "assets_closeup.png"
            page.screenshot(path=str(ast_p))
            shots["assets_closeup"] = str(ast_p)
        if d_set:
            _frame_target_nodes(page, d_set)
            drf_p = out / "drafts_closeup.png"
            page.screenshot(path=str(drf_p))
            shots["drafts_closeup"] = str(drf_p)
    return {
        "ok": True,
        "checked_node_count": len(own_ids),
        "min_gap_px": gap_fit,
        "degraded_optional_image_ids": degraded,
        "layout_warnings": [f"参考图未就绪：{nid}" for nid in degraded],
        "screenshots": shots,
    }


IMAGE_CARD_HEIGHT = 412.0
GROUP_PAD_LEFT = 28.0
GROUP_PAD_TOP = 56.0
GROUP_PAD_RIGHT = 28.0
GROUP_PAD_BOTTOM = 28.0


class GroupLayoutPlan(dict):
    """World-coordinate mapping (nid -> (wx, wy)) carrying native canvasGroup containers."""

    def __init__(
        self,
        world_positions: dict[str, tuple[float, float]] | None = None,
        *,
        groups: list[dict] | None = None,
        parent_by_node: dict[str, str] | None = None,
        relative_positions: dict[str, tuple[float, float]] | None = None,
        managed_assets: list[str] | None = None,
        all_card_ids: list[str] | None = None,
    ):
        super().__init__(world_positions or {})
        self.groups: list[dict] = list(groups or [])
        self.parent_by_node: dict[str, str] = dict(parent_by_node or {})
        self.relative_positions: dict[str, tuple[float, float]] = dict(relative_positions or {})
        self.managed_assets: list[str] = list(managed_assets or [])
        self.all_card_ids: list[str] = list(all_card_ids or [])


def apply_group_layout_to_graph(graph: dict, positions) -> dict:
    """Apply either a GroupLayoutPlan (with canvasGroup containers) or a plain world-position dict."""
    changed = deepcopy(graph)
    if isinstance(positions, GroupLayoutPlan):
        card_nodes = [n for n in changed.get("nodes", []) if n.get("type") != "canvasGroup"]
        for node in card_nodes:
            nid = node["id"]
            if nid in positions.relative_positions:
                rx, ry = positions.relative_positions[nid]
                gid = positions.parent_by_node.get(nid)
                if gid:
                    node["parentNode"] = gid
                    node["position"] = {"x": rx, "y": ry}
                    node["expandParent"] = False
                    node.pop("extent", None)
                else:
                    node.pop("parentNode", None)
                    node.pop("extent", None)
                    node["position"] = {"x": rx, "y": ry}
            elif nid in positions:
                wx, wy = positions[nid]
                node.pop("parentNode", None)
                node.pop("extent", None)
                node["position"] = {"x": wx, "y": wy}
        changed["nodes"] = _parent_first([deepcopy(g) for g in positions.groups] + card_nodes)
        return changed

    nodes = _nodes(changed)
    for ident, (x, y) in positions.items():
        if ident in nodes:
            nodes[ident].pop("parentNode", None)
            nodes[ident].pop("extent", None)
            nodes[ident]["position"] = {"x": x, "y": y}
    changed["nodes"] = _parent_first(changed["nodes"])
    return changed


def fallback_card_size(node: dict) -> tuple[float, float]:
    ntype = node.get("type")
    data = node.get("data") or {}
    label = str(data.get("label") or "")
    low = label.lower()
    if ntype == "remote-videoGenerationNode":
        ratio_s = str(data.get("ratio") or "9:16")
        if ratio_s in {"9:16", "2:3", "3:4"}:
            return (220.0, 480.0)
        return (280.0, 340.0)
    if ntype == "remote-videoNode":
        if "16:9" in low or "16x9" in low:
            return (360.0, 400.0)
        return (198.0, 520.0)

    dw, dh = data.get("width"), data.get("height")
    if isinstance(dw, (int, float)) and isinstance(dh, (int, float)) and dw > 0 and dh > 0:
        ratio = float(dw) / float(dh)
        est_w = max(198.0, round(240.0 * ratio + 18.0, 1))
        est_h = 450.0 if (ntype == "remote-imageGenerationNode" and dh > dw * 1.25) else IMAGE_CARD_HEIGHT
        return (est_w, est_h)

    height = IMAGE_CARD_HEIGHT if ntype in {"remote-imageNode", "remote-imageGenerationNode"} else 360.0
    ratio_s = str(data.get("ratio") or "")
    if "1×4" in label or "1x4" in low:
        return (518.0, height)
    if ratio_s == "16:9" or any(tok in low for tok in ("16x9", "16:9")) or any(
        tok in label for tok in ("长廊", "办公室", "客厅", "前厅", "卧室", "餐厅", "走廊")
    ) and "故事板" not in label and "单图" not in label:
        return (445.0, height)
    if ratio_s == "4:3" or any(tok in low for tok in ("outfit", "4x3", "4:3")) or any(
        tok in label for tok in ("三视图", "服装", "穿搭")
    ):
        return (338.0, height)
    if ratio_s == "1:1":
        return (258.0, height)
    if ratio_s == "9:16" or low.startswith("sup-") or any(tok in low for tok in ("9x16", "9:16")) or any(
        tok in label for tok in ("故事板", "人物单图")
    ):
        return (220.0, 450.0 if ntype == "remote-imageGenerationNode" else height)
    if any(tok in low for tok in ("head", "3x4", "3:4")) or any(tok in label for tok in ("大头照", "头照", "脸部")):
        return (198.0, height)
    return (240.0, height)


def probe_canvas_media_sizes(
    workspace,
    graph: dict,
    known_hints: dict[str, tuple[float, float]] | None = None,
) -> dict[str, tuple[float, float]]:
    """Measure exact image aspect ratios from Redframe workspace thumbnails when not in local hints."""
    from .redframe_workspace import _image_output_path

    out: dict[str, tuple[float, float]] = dict(known_hints or {})
    page = getattr(workspace, "page", None)
    directory = getattr(workspace, "directory", None)
    if (
        page is None
        or not isinstance(directory, str)
        or not hasattr(page, "evaluate")
        or "mock" in type(page).__module__.lower()
    ):
        return out

    targets = []
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        nid = node.get("id")
        ntype = node.get("type")
        if not nid or nid in out or ntype not in {"remote-imageNode", "remote-imageGenerationNode"}:
            continue
        data = node.get("data") or {}
        if isinstance(data.get("width"), (int, float)) and isinstance(data.get("height"), (int, float)) and data["width"] > 0 and data["height"] > 0:
            continue
        url = _image_output_path(node)
        if url:
            targets.append({"id": nid, "path": url, "ntype": ntype})
    if not targets:
        return out

    try:
        measured = page.evaluate(
            """async ({directory, targets}) => {
                const results = [];
                let cursor = 0;
                async function probeOne(item) {
                    for (const ep of ["/api/workspaces/files/thumbnail", "/api/workspaces/files/read"]) {
                        try {
                            const qs = new URLSearchParams({directory, path: item.path});
                            const res = await fetch(`${ep}?${qs}`, {
                                credentials: "same-origin",
                                signal: AbortSignal.timeout(8000),
                            });
                            if (!res.ok) continue;
                            const blob = await res.blob();
                            const bmp = await createImageBitmap(blob);
                            const w = bmp.width, h = bmp.height;
                            bmp.close();
                            if (w > 0 && h > 0) return {id: item.id, w, h, ntype: item.ntype};
                        } catch (_) {}
                    }
                    return null;
                }
                async function worker() {
                    while (cursor < targets.length) {
                        const idx = cursor++;
                        const r = await probeOne(targets[idx]);
                        if (r) results.push(r);
                    }
                }
                await Promise.all(Array.from({length: Math.min(6, targets.length)}, worker));
                return results;
            }""",
            {"directory": directory, "targets": targets},
        )
    except Exception:
        return out

    if isinstance(measured, list):
        for row in measured:
            if isinstance(row, dict) and row.get("w") and row.get("h"):
                ratio = float(row["w"]) / float(row["h"])
                est_w = max(198.0, round(240.0 * ratio + 18.0, 1))
                est_h = 450.0 if (row.get("ntype") == "remote-imageGenerationNode" and row["h"] > row["w"] * 1.25) else IMAGE_CARD_HEIGHT
                out[row["id"]] = (est_w, est_h)
    return out


def draft_row_columns(count: int) -> int:
    if count <= 6:
        return max(1, count)
    if count <= 12:
        return math.ceil(count / 2)
    return 6


_REV_SUFFIX_RE = re.compile(r"(?:[-_｜|]R(\d+))$", re.IGNORECASE)
_CHAR_KEY_RE = re.compile(r"(AST-(?:CH-)?\d+|男[一二三四五六1-6]|女[一二三四五六1-6]|[FM]\d+)", re.IGNORECASE)
_SEG_ORDER_RE = re.compile(r"SEG-(\d+)", re.IGNORECASE)
_EXPERIMENT_MARKERS = ("试验", "方法b", "方法c", "废弃", "淘汰", "old", "备份", "重建前", "sup-plan-", "sup-spot-")


def _rev_rank_and_stem(label: str) -> tuple[str, int]:
    clean = label.strip()
    m = _REV_SUFFIX_RE.search(clean)
    if m:
        return clean[:m.start()], int(m.group(1))
    return clean, 0


def _is_experiment_or_retired_label(label: str) -> bool:
    low = label.lower()
    return any(tok in low for tok in _EXPERIMENT_MARKERS)


def _is_gray_template_label(label: str) -> bool:
    low = label.lower()
    return any(tok in low for tok in ("灰模", "模版", "模板", "template", "mannequin"))


def _is_reference_source_label(label: str) -> bool:
    low = label.lower()
    if any(tok in label for tok in ("对标", "穿搭参考", "风格参考", "造型参考", "脸部参考", "人物参考", "参考图")):
        return True
    return bool(re.match(r"^(?:\d+[-_]|图[一二三四五六七八九十])", low))


def _char_part_kind(label: str) -> str | None:
    low = label.lower()
    if "1×4" in label or "1x4" in low or "人物单图" in label:
        return None
    if any(tok in label for tok in ("大头照", "头照")) or "head" in low:
        return "head"
    if any(tok in label for tok in ("服装", "三视图")) or "outfit" in low:
        return "outfit"
    return None


def _pair_character_part_rows(head_ids: list[str], outfit_ids: list[str], nodes: dict[str, dict]) -> list[list[str]]:
    def char_key(nid: str) -> str:
        lbl = str(_label(nodes.get(nid) or {}) or "")
        matches = _CHAR_KEY_RE.findall(lbl)
        return matches[0].upper() if matches else lbl

    heads_by_char: dict[str, list[str]] = {}
    outfits_by_char: dict[str, list[str]] = {}
    char_order: list[str] = []
    for nid in head_ids:
        ck = char_key(nid)
        if ck not in heads_by_char and ck not in outfits_by_char:
            char_order.append(ck)
        heads_by_char.setdefault(ck, []).append(nid)
    for nid in outfit_ids:
        ck = char_key(nid)
        if ck not in heads_by_char and ck not in outfits_by_char:
            char_order.append(ck)
        outfits_by_char.setdefault(ck, []).append(nid)

    paired_rows: list[list[str]] = []
    rem_heads: list[str] = []
    rem_outfits: list[str] = []
    for ck in sorted(char_order):
        hs = list(heads_by_char.get(ck, ()))
        os_ = list(outfits_by_char.get(ck, ()))
        while hs and os_:
            paired_rows.append([hs.pop(0), os_.pop(0)])
        rem_heads.extend(hs)
        rem_outfits.extend(os_)

    while rem_heads and rem_outfits:
        paired_rows.append([rem_heads.pop(0), rem_outfits.pop(0)])
    leftovers = rem_heads + rem_outfits
    for i in range(0, len(leftovers), 2):
        paired_rows.append(leftovers[i:i + 2])
    return paired_rows


def infer_active_draft_ids(nodes: dict[str, dict], retired_ids: set[str] | None = None) -> list[str]:
    """Infer current active video generation drafts when no explicit list is supplied."""
    retired = set(retired_ids or ())
    candidates = []
    for nid, n in nodes.items():
        if n.get("type") != "remote-videoGenerationNode" or nid in retired:
            continue
        lbl = str(_label(n) or "")
        if _is_experiment_or_retired_label(lbl):
            continue
        rev_m = re.match(r"^R(\d+)\s*[｜|]", lbl, re.IGNORECASE)
        rev_num = int(rev_m.group(1)) if rev_m else 0
        seg_m = _SEG_ORDER_RE.search(lbl)
        seg_num = int(seg_m.group(1)) if seg_m else 9999
        candidates.append((rev_num, seg_num, lbl, nid))
    if not candidates:
        return []
    max_rev = max(r for r, _, _, _ in candidates)
    if max_rev > 0:
        candidates = [c for c in candidates if c[0] == max_rev]
    candidates.sort(key=lambda item: (item[1], item[2], item[3]))
    return [nid for _, _, _, nid in candidates]


def plan_template_canvas_layout(
    graph: dict,
    *,
    char_ids: list[str] | tuple[str, ...] = (),
    scene_ids: list[str] | tuple[str, ...] = (),
    prop_image_ids: list[str] | tuple[str, ...] = (),
    action_video_ids: list[str] | tuple[str, ...] = (),
    storyboard_ids: list[str] | tuple[str, ...] = (),
    draft_ids: list[str] | tuple[str, ...] | None = (),
    retired_ids: list[str] | tuple[str, ...] = (),
    size_hints: dict[str, tuple[float, float]] | None = None,
    protect_generated: bool = False,
    start_x: float = 120.0,
    top_y: float = 400.0,
) -> tuple[GroupLayoutPlan, list[str]]:
    """Arrange Redframe canvas into the 7-group modular template (+ optional history group)."""
    card_nodes = {
        n["id"]: n for n in (graph.get("nodes") or [])
        if isinstance(n, dict) and n.get("id") and n.get("type") != "canvasGroup"
    }
    pinned = [n for n in card_nodes.values() if protect_generated
              and n.get("type") == "remote-videoGenerationNode" and not clean_video_draft(n)]
    nodes = _nodes(graph)
    anchored_ids = {key for n in pinned for key in _ancestor_ids(nodes, n["id"])}
    anchors = [g for g in graph["nodes"] if g.get("type") == "canvasGroup" and g["id"] in anchored_ids]
    if pinned:
        for node in pinned:
            del card_nodes[node["id"]]
        obstacles = [n for n in anchors + pinned if not n.get("parentNode")]
        start_x = max([start_x] + [n.get("position", {}).get("x", 0)
                      + (n.get("dimensions") or {}).get("width", 320) + 88 for n in obstacles])
    edges = graph.get("edges") or []
    hints = dict(size_hints or {})
    retired_set = set(retired_ids or ())

    def keep_existing(seq) -> list[str]:
        return list(dict.fromkeys(nid for nid in (seq or ()) if nid in card_nodes))

    c_ids = keep_existing(char_ids)
    s_ids = keep_existing(scene_ids)
    p_ids = keep_existing(prop_image_ids)
    v_ids = keep_existing(action_video_ids)
    sb_ids = keep_existing(storyboard_ids)
    d_ids = infer_active_draft_ids(card_nodes, retired_set) if draft_ids is None else keep_existing(draft_ids)

    explicit = set(c_ids) | set(s_ids) | set(p_ids) | set(v_ids) | set(sb_ids) | set(d_ids)

    out_targets: dict[str, set[str]] = {}
    in_sources: dict[str, set[str]] = {}
    for e in edges:
        src, tgt = e.get("source"), e.get("target")
        if src in card_nodes and tgt in card_nodes:
            out_targets.setdefault(src, set()).add(tgt)
            in_sources.setdefault(tgt, set()).add(src)

    active_consumers = set(d_ids) | set(sb_ids) | set(c_ids)

    def card_wh(nid: str) -> tuple[float, float]:
        fb_w, fb_h = fallback_card_size(card_nodes.get(nid) or {})
        hw, hh = hints.get(nid, (0.0, 0.0))
        return max(fb_w, float(hw)), max(fb_h, float(hh))

    ref_ids: list[str] = []
    tpl_ids: list[str] = []
    part_candidates: list[tuple[str, str, int, str]] = []
    extra_char_ids: list[str] = []
    extra_scene_ids: list[str] = []
    extra_prop_stills: list[str] = []
    extra_action_vids: list[str] = []
    extra_sb_ids: list[str] = []
    history_img_ids: list[str] = []
    history_vid_ids: list[str] = []

    unassigned_gen_stems: dict[str, int] = {}
    for nid, n in card_nodes.items():
        if nid in explicit or nid in retired_set:
            continue
        lbl = str(_label(n) or "")
        if n.get("type") == "remote-imageGenerationNode" and not _is_experiment_or_retired_label(lbl):
            stem, rev = _rev_rank_and_stem(lbl)
            unassigned_gen_stems[stem] = max(unassigned_gen_stems.get(stem, 0), rev)

    for nid, n in sorted(card_nodes.items(), key=lambda kv: str(_label(kv[1]) or kv[0])):
        if nid in explicit:
            continue
        ntype = n.get("type")
        lbl = str(_label(n) or "")
        low = lbl.lower()

        if nid in retired_set or _is_experiment_or_retired_label(lbl):
            if ntype == "remote-videoGenerationNode":
                history_vid_ids.append(nid)
            else:
                history_img_ids.append(nid)
            continue

        if ntype == "remote-videoGenerationNode":
            history_vid_ids.append(nid)
            continue

        if _is_gray_template_label(lbl):
            tpl_ids.append(nid)
            continue

        if ntype == "remote-imageNode" and _is_reference_source_label(lbl):
            ref_ids.append(nid)
            continue

        p_kind = _char_part_kind(lbl)
        if p_kind is not None:
            stem, rev = _rev_rank_and_stem(lbl)
            wired_active = bool(out_targets.get(nid, set()) & active_consumers)
            if ntype == "remote-imageGenerationNode" and not wired_active and rev < unassigned_gen_stems.get(stem, 0):
                history_img_ids.append(nid)
            else:
                part_candidates.append((p_kind, stem, rev, nid))
            continue

        # Pure upstream reference image feeding only imageGenerationNode(s)
        targets = out_targets.get(nid, set())
        if (
            ntype == "remote-imageNode"
            and targets
            and all(card_nodes[t].get("type") == "remote-imageGenerationNode" for t in targets)
            and not any(lbl.startswith(pfx) for pfx in ("人物", "场景", "产品", "分镜", "AST-", "SUP-", "VS-", "1:1参考"))
            and "1×4" not in lbl
            and "1x4" not in low
            and "膜态" not in lbl
            and "面膜" not in lbl
        ):
            ref_ids.append(nid)
            continue

        if ntype == "remote-imageGenerationNode":
            stem, rev = _rev_rank_and_stem(lbl)
            wired_active = bool(targets & active_consumers)
            if not wired_active and rev < unassigned_gen_stems.get(stem, 0):
                history_img_ids.append(nid)
                continue

        if ntype == "remote-videoNode":
            extra_action_vids.append(nid)
            continue

        if "1×4" in lbl or "1x4" in low or "人物单图" in lbl or lbl.startswith(("人物·", "AST-CH-")):
            extra_char_ids.append(nid)
        elif (
            lbl.startswith(("场景·", "AST-ENV-", "AST-LOC-"))
            or any(tok in lbl for tok in ("长廊", "办公室", "客厅", "前厅", "卧室", "餐厅"))
            or (lbl.startswith("AST-") and ("16x9" in low or "16:9" in low))
        ):
            extra_scene_ids.append(nid)
        elif (
            (lbl.startswith(("分镜·", "SUP-", "VS-")) or any(tok in lbl for tok in ("故事板", "线稿", "轴线")))
            and "膜态" not in lbl
        ):
            extra_sb_ids.append(nid)
        elif (
            lbl.startswith(("产品·", "AST-", "SUP-", "1:1参考"))
            or any(tok in lbl for tok in ("膜态", "面膜", "披肩", "湿巾", "道具"))
            or bool(targets & (set(sb_ids) | set(d_ids)))
        ):
            extra_prop_stills.append(nid)
        else:
            history_img_ids.append(nid)

    tpl_ids.sort(key=lambda nid: (0 if ("头" in str(_label(card_nodes[nid]) or "") or "head" in str(_label(card_nodes[nid]) or "").lower()) else 1, str(_label(card_nodes[nid]) or nid)))
    head_part_ids = [nid for kind, _, _, nid in part_candidates if kind == "head"]
    outfit_part_ids = [nid for kind, _, _, nid in part_candidates if kind == "outfit"]
    char_part_rows = _pair_character_part_rows(head_part_ids, outfit_part_ids, card_nodes)

    all_char_ids = list(dict.fromkeys([*c_ids, *extra_char_ids]))
    all_char_ids.sort(
        key=lambda nid: (
            0 if ("1×4" in str(_label(card_nodes[nid]) or "") or "1x4" in str(_label(card_nodes[nid]) or "").lower() or card_wh(nid)[0] >= 450.0) else 1
        )
    )
    all_scene_ids = list(dict.fromkeys([*s_ids, *extra_scene_ids]))

    # Inside Box 6, put mask/state stills from sb_ids alongside prop/product stills, and storyboard/layout boards below action videos
    prop_and_state_ids: list[str] = []
    pure_sb_ids: list[str] = []
    for nid in [*p_ids, *extra_prop_stills]:
        if nid not in prop_and_state_ids:
            prop_and_state_ids.append(nid)
    for nid in [*sb_ids, *extra_sb_ids]:
        lbl = str(_label(card_nodes[nid]) or "")
        if "膜态" in lbl and nid not in prop_and_state_ids:
            prop_and_state_ids.append(nid)
        elif nid not in pure_sb_ids and nid not in prop_and_state_ids:
            pure_sb_ids.append(nid)
    all_action_vid_ids = list(dict.fromkeys([*v_ids, *extra_action_vids]))

    # Sub-split ordinary props vs product/mask stills for cleaner visual rows when both exist
    ordinary_props = [
        nid for nid in prop_and_state_ids
        if str(_label(card_nodes[nid]) or "").startswith("AST-")
        and "面膜" not in str(_label(card_nodes[nid]) or "")
        and "膜态" not in str(_label(card_nodes[nid]) or "")
    ]
    product_stills = [nid for nid in prop_and_state_ids if nid not in set(ordinary_props)]

    def pack_width_rows(ids: list[str], *, max_cols: int, max_row_w: float, gx: float) -> list[list[str]]:
        rows: list[list[str]] = []
        cur: list[str] = []
        cur_w = 0.0
        for nid in ids:
            w, _ = card_wh(nid)
            needed = w if not cur else (cur_w + gx + w)
            if cur and (len(cur) >= max_cols or needed > max_row_w):
                rows.append(cur)
                cur = [nid]
                cur_w = w
            else:
                cur.append(nid)
                cur_w = needed
        if cur:
            rows.append(cur)
        return rows

    def fixed_col_rows(ids: list[str], cols: int) -> list[list[str]]:
        cols = max(1, cols)
        return [ids[i:i + cols] for i in range(0, len(ids), cols)]

    def build_group_box(
        gid: str,
        title: str,
        rows: list[list[str]],
        gx: float,
        gy: float,
    ) -> dict | None:
        rows = [r for r in rows if r]
        if not rows:
            return None
        rel_pos: dict[str, tuple[float, float]] = {}
        cur_y = GROUP_PAD_TOP
        max_right = GROUP_PAD_LEFT
        for row in rows:
            cur_x = GROUP_PAD_LEFT
            row_h = 0.0
            for nid in row:
                w, h = card_wh(nid)
                rel_pos[nid] = (round(cur_x, 1), round(cur_y, 1))
                max_right = max(max_right, cur_x + w)
                cur_x += w + gx
                row_h = max(row_h, h)
            cur_y += row_h + gy
        content_bottom = cur_y - gy
        gw = round(max_right + GROUP_PAD_RIGHT, 1)
        gh = round(content_bottom + GROUP_PAD_BOTTOM, 1)
        return {
            "id": gid,
            "title": title,
            "width": gw,
            "height": gh,
            "rel_pos": rel_pos,
            "member_ids": [nid for r in rows for nid in r],
        }

    INTRA_X, INTRA_Y = 36.0, 48.0
    GROUP_GAP_X = 108.0
    VIDEO_GAP_Y = 240.0
    HISTORY_GAP_Y = 220.0

    main_specs = [
        build_group_box(
            "group-01-references",
            "对标与参考原图",
            pack_width_rows(ref_ids, max_cols=2, max_row_w=580.0, gx=32.0),
            32.0,
            44.0,
        ),
        build_group_box(
            "group-02-templates",
            "通用灰模",
            fixed_col_rows(tpl_ids, 1),
            32.0,
            44.0,
        ),
        build_group_box(
            "group-03-char-parts",
            "人物部件生成",
            char_part_rows,
            32.0,
            44.0,
        ),
        build_group_box(
            "group-04-characters",
            "人物资产",
            fixed_col_rows(all_char_ids, 2),
            INTRA_X,
            INTRA_Y,
        ),
        build_group_box(
            "group-05-scenes",
            "场景环境",
            fixed_col_rows(all_scene_ids, 2),
            INTRA_X,
            INTRA_Y,
        ),
        build_group_box(
            "group-06-props-storyboards",
            "产品道具与分镜补充",
            [
                *(pack_width_rows(ordinary_props, max_cols=3, max_row_w=880.0, gx=INTRA_X) if ordinary_props else []),
                *(pack_width_rows(product_stills, max_cols=3, max_row_w=880.0, gx=INTRA_X) if product_stills else []),
                *(fixed_col_rows(all_action_vid_ids, 3 if len(all_action_vid_ids) <= 6 else 4) if all_action_vid_ids else []),
                *(pack_width_rows(pure_sb_ids, max_cols=3, max_row_w=1200.0, gx=INTRA_X) if pure_sb_ids else []),
            ],
            INTRA_X,
            INTRA_Y,
        ),
    ]
    active_main_boxes = [b for b in main_specs if b is not None]

    draft_box = build_group_box(
        "group-07-video-drafts",
        "视频生成",
        fixed_col_rows(d_ids, draft_row_columns(len(d_ids))),
        44.0,
        78.0,
    )

    history_box = build_group_box(
        "group-08-history",
        "历史候选与试验留档",
        [
            *(pack_width_rows(history_img_ids, max_cols=4, max_row_w=1180.0, gx=40.0) if history_img_ids else []),
            *(fixed_col_rows(history_vid_ids, 5) if history_vid_ids else []),
        ],
        40.0,
        56.0,
    )

    world_positions: dict[str, tuple[float, float]] = {}
    relative_positions: dict[str, tuple[float, float]] = {}
    parent_by_node: dict[str, str] = {}
    group_nodes: list[dict] = list(anchors)
    managed_assets: list[str] = []
    all_card_ids: list[str] = []

    def finalize_box(box: dict, gx: float, gy: float, *, is_managed_asset: bool = False) -> None:
        gid = box["id"]
        while gid in anchored_ids:
            gid += "-active"
        gw, gh = box["width"], box["height"]
        group_nodes.append({
            "id": gid,
            "type": "canvasGroup",
            "initialized": False,
            "position": {"x": round(gx, 1), "y": round(gy, 1)},
            "style": {"width": f"{round(gw)}px", "height": f"{round(gh)}px"},
            "dimensions": {"width": round(gw), "height": round(gh)},
            "connectable": False,
            "expandParent": False,
            "data": {"label": box["title"]},
        })
        for nid in box["member_ids"]:
            rx, ry = box["rel_pos"][nid]
            relative_positions[nid] = (rx, ry)
            world_positions[nid] = (round(gx + rx, 1), round(gy + ry, 1))
            parent_by_node[nid] = gid
            all_card_ids.append(nid)
            if is_managed_asset:
                managed_assets.append(nid)

    cur_x = start_x
    main_bottom = top_y
    for box in active_main_boxes:
        finalize_box(box, cur_x, top_y, is_managed_asset=True)
        cur_x += box["width"] + GROUP_GAP_X
        main_bottom = max(main_bottom, top_y + box["height"])
    main_right = (cur_x - GROUP_GAP_X) if active_main_boxes else start_x

    if draft_box is not None:
        if active_main_boxes:
            dx = max(start_x, main_right - draft_box["width"])
            dy = top_y - draft_box["height"] - VIDEO_GAP_Y
        else:
            dx, dy = start_x, top_y
            main_bottom = max(main_bottom, dy + draft_box["height"])
            main_right = max(main_right, dx + draft_box["width"])
        finalize_box(draft_box, dx, dy, is_managed_asset=False)

    if history_box is not None:
        hx = max(start_x, main_right - history_box["width"]) if (active_main_boxes or draft_box) else start_x
        hy = (main_bottom + HISTORY_GAP_Y) if (active_main_boxes or draft_box) else top_y
        finalize_box(history_box, hx, hy, is_managed_asset=False)

    plan = GroupLayoutPlan(
        world_positions,
        groups=group_nodes,
        parent_by_node=parent_by_node,
        relative_positions=relative_positions,
        managed_assets=managed_assets,
        all_card_ids=all_card_ids,
    )
    return plan, managed_assets
