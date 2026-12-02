"""Offline graph and persisted receipt exercise. No Redframe service or browser."""
from contextlib import nullcontext
from copy import deepcopy
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import redframe_draft
from scripts.core import redframe_recreation as rf
from scripts.core.io import read_json, write_json
from scripts.core.recreation_segments import PLAN, PROMPTS
from scripts.core.redframe_draft_ui import _serialize


def node(ident, name, kind='remote-videoGenerationNode', **data):
    return dict(id=ident, type=kind, position={'x': 10, 'y': 15}, data={'label': name, **data})


class Workspace:
    def __init__(self, nodes):
        self.graph = {'nodes': nodes, 'edges': []}
        self.page = MagicMock()

    def read_canvas(self):
        return deepcopy(self.graph)

    def write_canvas(self, original, updated):
        assert self.graph == original
        self.graph = deepcopy(updated)

    def digest_slots(self, nodes):
        return {n['id']: [] for n in nodes}

    def digest_image_outputs(self, nodes):
        return [dict(node_id=n['id'], sha256=n['data']['hash']) for n in nodes]


def test_sync_claims_surviving_drafts_by_id_then_name_and_drops_deleted_nodes(tmp_path, monkeypatch):
    a, b, c = [dict(id=k, node_name='复刻｜' + k, reference_keys=['卡'], source_segment_ids=[k],
                    materials=[dict(reference='@卡', path='image.png', role='appearance', sha256='bytes',
                                    uses_by_source_segment=[k])], generate_duration_seconds=6) for k in 'ABC']
    canvas = dict(target_url='https://example.test/canvas', target_project_id='p')
    packet = dict(groups=[a, b, c], plan_sha256='plan', canvas=canvas)
    path = tmp_path / 'groups.json'
    write_json(path, packet)
    current = [node('old', '用户重命名'), node('kept', b['node_name'], outputs={'video': 'generated'}),
               node('image', '1:1参考｜卡', 'remote-imageNode', hash='bytes'), node('unrelated', '其他')]
    ws = Workspace(current)
    original_graph = ws.read_canvas()
    monkeypatch.setattr(rf, 'recreation_groups', lambda *_, **__: (packet, canvas))
    monkeypatch.setattr(rf, 'open_workspace', lambda *_: nullcontext(ws))
    receipt_path = tmp_path / rf.DELIVERY_RECEIPT
    write_json(receipt_path, {'target_project_id': 'p', 'recreation': {
        'nodes': {'A': 'old', 'C': 'gone'}, 'assets': {'卡': 'deleted-image'}, 'rows': [{'node_id': 'gone'}]},
        'segments': {'C': {'node_id': 'gone'}}, 'unrelated_field': 42})
    sync = lambda: rf.write_recreation(tmp_path, path, host_browser=None, sync_canvas=True)
    result = sync()
    assert result['nodes'] == {'A': 'old', 'B': 'kept'} and result['missing_groups'] == ['C']
    assert result['assets'] == {'卡': 'image'} and result['written_draft_count'] == 0
    saved = read_json(receipt_path)
    assert saved['recreation']['rows'] == [] and saved['segments'] == {}
    assert saved['unrelated_field'] == 42 and saved['phase'] == 'canvas_synced'
    assert ws.graph == original_graph
    assert sync() == result
    # Lost local receipt: same-name native source and draft are still adoptable.
    receipt_path.unlink()
    assert sync()['nodes'] == {'B': 'kept'}
    before = receipt_path.read_bytes()
    ws.graph['nodes'][2]['data']['hash'] = 'different'
    with pytest.raises(ValueError, match='字节'):
        sync()
    assert receipt_path.read_bytes() == before


def test_ambiguous_names_and_wrong_types_never_steal_a_node():
    kinds = {'remote-videoGenerationNode'}
    nodes = rf.canvas_nodes({'nodes': [node('a', '名字'), node('b', '名字｜重建-123456789abc'),
                                       node('c', '名字', 'remote-imageNode')]})
    with pytest.raises(ValueError, match='多个'):
        rf._match_canvas_ids(nodes, {'S': '名字'}, {}, kinds)
    assert rf._match_canvas_ids(nodes, {'S': '名字'}, {}, kinds, {'a'}) == {'S': 'b'}
    with pytest.raises(ValueError, match='类型'):
        rf._match_canvas_ids(nodes, {'S': '名字'}, {'S': 'c'}, kinds)


def token(identity, number):
    mark = '{{ref %s}}' % number
    html = f"""<span class="imageReference" data-reference-id='{json.dumps(identity)}' data-value="{mark}"></span>"""
    return mark, {'type': 'Custom', 'html': html}


def test_cli_sync_unready_plan_reconciles_live_ids_and_reports_all_conflicts(tmp_path, monkeypatch, capsys):
    canvas = dict(platform='redframe', target_url='https://example.test/canvas', target_project_id='p',
                  model='Seedance 2.5', aspect_ratio='9:16', resolution='480p')
    entry = dict(artifact_id='n', revision='R1', checksum='narrative')
    monkeypatch.setattr(rf, 'current_recreation_narrative', lambda _: (entry, {'dialogues': []}))
    monkeypatch.setattr(rf, 'load_kickoff', lambda _: dict(canvas=canvas, creation={'workflow': 'depth-guided-recreation'}))
    monkeypatch.setitem(sys.modules, 'headless_edge', SimpleNamespace(task_browser=object()))
    # Missing causal_action_chain and target_product_action, even with all file hashes up to date.
    write_json(tmp_path / PLAN, {'segments': [dict(id=k, mode='product', appearance=[], dialogue_ids=[])
                                              for k in 'ABC']})
    source = dict(narrative_id='n', narrative_sha256='narrative', plan_sha256=rf.digest(tmp_path / PLAN),
                  segments=[dict(id=k, prompt='### 素材职责\n她抬手。') for k in 'ABC'])
    write_json(tmp_path / PROMPTS, source)
    groups = [dict(id=k, node_name='复刻｜' + k, source_segment_ids=[k], materials=[], reference_keys=[],
                   generate_duration_seconds=6) for k in 'ABC']
    groups[0].update(reference_keys=['产品'], materials=[dict(reference='@产品', role='product', path='old.png',
                                                         sha256='bytes', uses_by_source_segment=['A'])])
    path = tmp_path / 'groups.json'
    write_json(path, dict(canvas=canvas, groups=groups, narrative_revision='R1', plan_path=str(PLAN),
                          source_prompt_path=str(PROMPTS), source_prompt_sha256=rf.digest(tmp_path / PROMPTS),
                          **{k: source[k] for k in ('narrative_id', 'narrative_sha256', 'plan_sha256')}))
    receipt = tmp_path / rf.DELIVERY_RECEIPT
    write_json(receipt, dict(target_project_id='p', target_url=canvas['target_url'], recreation=dict(
        group_path=path.name, nodes={'A': 'old', 'C': 'gone'}, rows=[dict(source_segment_id='A', node_id='kept')]),
        segments={'A': {'node_id': 'kept'}, 'C': {'node_id': 'gone'}}))

    mark, chip = token(('image', 'image'), 1)
    kept = node('kept', '网页上已改名', model=json.dumps(rf._SEEDANCE_MODEL), mode=json.dumps(rf._SEEDANCE_REFERENCE_MODES[0]),
                ratio='9:16', resolution='480p', duration=6, videoMode='reference', prompt=mark, promptModel=[[chip]],
                outputs={'video': 'result'})
    ws = Workspace([kept, node('old', '复刻｜A'), node('third', '复刻｜A'), node('b1', '复刻｜B'),
                    node('b2', '复刻｜B｜重建-123456789abc'), node('image', '1:1参考｜产品', 'remote-imageNode', hash='bytes')])
    ws.graph['edges'] = [dict(source='image', target='kept', sourceHandle='image', targetHandle='in')]
    opened = MagicMock(side_effect=lambda *_: nullcontext(ws))
    monkeypatch.setattr(rf, 'open_workspace', opened)

    def cli(*args):
        code = redframe_draft.write_recreation_cli(['--project', str(tmp_path), *args])
        return code, json.loads(capsys.readouterr().out)

    before = receipt.read_bytes()
    for args in [('--groups', path.name), ('--groups', path.name, '--preflight'), ('--sync-canvas', '--preflight'),
                 ('--rebuild-segment', 'A')]:
        code, result = cli(*args)
        assert code == 2 and 'causal_action_chain' in result['error']
    opened.assert_not_called()
    original = ws.read_canvas()
    code, result = cli('--sync-canvas')
    assert code == 2 and receipt.read_bytes() == before and ws.graph == original
    opened.assert_called_once_with(sys.modules['headless_edge'].task_browser, canvas['target_url'], 'p')
    assert [(c['name'], [n['id'] for n in c['candidates']]) for c in result['conflicts']] == [
        ('复刻｜A', ['kept', 'old', 'third']), ('复刻｜B', ['b1', 'b2'])]
    assert result['conflicts'][0]['candidates'][0] == dict(id='kept', name='网页上已改名',
        status='有生成记录', type='remote-videoGenerationNode')

    ws.graph['nodes'] = [n for n in ws.graph['nodes'] if n['id'] not in {'old', 'third', 'b1'}]
    original = ws.read_canvas()
    code, result = cli('--sync-canvas')
    assert code == 0 and result['nodes'] == {'A': 'kept', 'B': 'b2'} and result['missing_groups'] == ['C']
    saved = read_json(receipt)
    assert [(r['source_segment_id'], r['node_id']) for r in saved['recreation']['rows']] == [('A', 'kept')]
    assert saved['segments'].keys() == {'A'} and saved['segments']['A']['node_id'] == 'kept'
    assert saved['segments']['A']['verified_product_inputs'] == {'产品': 'bytes'}
    assert cli('--sync-canvas') == (0, result)
    monkeypatch.setattr(rf, 'verify_and_capture_layout', lambda page, **kwargs: {'drafts': sorted(kwargs['draft_ids'])})
    before = receipt.read_bytes()
    code, report = cli('--verify-only')
    assert code == 0 and report['drafts'] == ['b2', 'kept']
    assert receipt.read_bytes() == before and ws.graph == original


def test_sync_from_receipt_without_group_manuscript(tmp_path, monkeypatch):
    path = tmp_path / rf.DELIVERY_RECEIPT
    write_json(path, dict(target_url='https://example.test/p', target_project_id='p', recreation=dict(
        group_path='missing.json', nodes={'SEG-01+02': 'gone'},
        assets={'卡': 'card'}, rows=[dict(source_segment_id='SEG-01+02', node_id='gone')]),
        segments={'SEG-02': {'node_id': 'kept'}}))
    ws = Workspace([node('kept', '用户改名'), node('card', '素材', 'remote-imageNode')])
    monkeypatch.setattr(rf, 'open_workspace', lambda *_: nullcontext(ws))
    result = rf.write_recreation(tmp_path, None, host_browser=None, sync_canvas=True)
    assert result['nodes'] == {'SEG-01+02': 'kept'} and result['assets'] == {'卡': 'card'}
    assert result['incomplete'].keys() == {'SEG-01+02'}
    assert read_json(path)['segments'] == {}


def test_sync_of_new_group_file_cannot_authorize_new_supplemental_motion(tmp_path, monkeypatch):
    canvas = dict(target_url='https://example.test/p', target_project_id='p')
    group = dict(id='S', source_segment_ids=['S'], materials=[], reference_keys=[])
    packet = dict(canvas=canvas, narrative_sha256='n', groups=[group])
    original = tmp_path / 'approved.json'
    write_json(original, packet)
    receipt = tmp_path / rf.DELIVERY_RECEIPT
    write_json(receipt, {'recreation': dict(phase='after_refresh', group_path=original.name,
                                             group_sha256=rf.digest(original), nodes={'S': 'live'})})
    new = tmp_path / 'new.json'
    packet['supplemental_product_motion'] = {'S': ['实操']}
    write_json(new, packet)
    ws = Workspace([node('live', 'S')])
    monkeypatch.setattr(rf, 'open_workspace', lambda *_: nullcontext(ws))
    for _ in range(2):
        assert rf.write_recreation(tmp_path, new, host_browser=None, sync_canvas=True)['nodes'] == {'S': 'live'}
        saved = read_json(receipt)['recreation']
        assert saved['group_path'] == new.name
        with pytest.raises(ValueError, match='新增或改版的产品参考'):
            rf._with_delivered_supplements(tmp_path, packet, {}, saved, {'product_usage': 'real_use'})


def test_generated_prompt_rebinds_repeated_native_tokens_by_identity():
    group = dict(id='s', reference_keys=['脸', '动作'], materials=[
        dict(reference='@脸', path='face.png'), dict(reference='@动作', path='move.mp4', sha256='bytes')])
    group['prompt'] = '### 素材职责\n@动作 先停手，@脸 转头，再 @动作。'
    identities = [('face', 'image'), ('old', 'upload')]
    tokens = {ident: token(ident, n) for ident, n in zip(identities, [2, 1], strict=True)}
    body, rich = _serialize(group, identities, tokens)
    original = node('old', '源', outputs={'video': 'previous'}, prompt=body, promptModel=rich)
    graph = dict(nodes=[original], edges=[dict(source='face', target='old', sourceHandle='image', targetHandle='in')])
    slots = [dict(status=200, media_id='upload', sha256='bytes')]
    assert rf._source_body(group, original, graph, {'脸': 'face'}, slots) == group['prompt']
    original['data']['prompt'] += ' 尚未同步'
    with pytest.raises(ValueError, match='不同步'):
        rf._source_body(group, original, graph, {'脸': 'face'}, slots)
    original['data']['prompt'] = body
    slots[0]['sha256'] = 'other'
    with pytest.raises(ValueError, match='映射'):
        rf._source_body(group, original, graph, {'脸': 'face'}, slots)


def test_depth_replacement_restores_original_native_slot_after_group_file_is_overwritten(tmp_path):
    old_sha, new_sha, image_sha = 'a' * 64, 'b' * 64, 'c' * 64
    group = dict(id='A', node_name='A', source_segment_ids=['A'], generate_duration_seconds=4,
                 reference_keys=['房间', '新版深度'], materials=[
                     dict(reference='@房间', path='room.png', role='appearance', sha256=image_sha,
                          uses_by_source_segment=['A']),
                     dict(reference='@新版深度', path='depth.mp4', role='depth', sha256=new_sha,
                          uses_by_source_segment=['A']),
                 ])
    path = tmp_path / 'groups.json'
    write_json(path, {'groups': [group]})
    receipt = {'recreation': {'nodes': {'A': 'old'}, 'assets': {'房间': 'room'},
                              'group_path': path.name, 'group_sha256': 'previous-manuscript-checksum',
                              'rows': [{'source_segment_id': 'A', 'node_id': 'old', 'ordered_media': [
                                  dict(node_id='room', media_id='image', sha256=image_sha),
                                  dict(node_id='old', media_id='old-depth', sha256=old_sha),
                              ]}]}}
    identities = [('room', 'image'), ('old', 'old-depth')]
    original_body = '保留她的停顿，参考 @房间 和 @旧版深度。'
    native, rich = _serialize({**group, 'reference_keys': ['房间', '旧版深度'], 'prompt': original_body},
                              identities, {ident: token(ident, i) for i, ident in enumerate(identities, 1)})
    generated = node('old', 'A', outputs={'video': 'previous'}, prompt=native, promptModel=rich)
    ws = Workspace([generated, node('room', '1:1参考｜房间', 'remote-imageNode', hash=image_sha)])
    ws.graph['edges'] = [dict(source='room', sourceHandle='image', target='old', targetHandle='in')]
    slots = [dict(status=200, media_id='old-depth', sha256=old_sha)]
    ws.digest_slots = lambda nodes: {n['id']: slots for n in nodes}
    result = rf._sync_inventory(ws, receipt, {'groups': [group], 'canvas': {}},
                                {'group_path': path.name, 'group_sha256': rf.digest(path)}, set(),
                                project=tmp_path)
    assert result['incomplete'].keys() == {'A'}
    prior = rf._prior_depth_group(group, result['source_depth_by_node']['old'])
    assert rf._source_body(prior, generated, ws.graph, result['assets'], slots) == original_body.replace('旧版深度', '新版深度')
    assert group['materials'][1]['sha256'] == new_sha
    with pytest.raises(ValueError, match='映射'):
        rf._source_body(prior, generated, ws.graph, result['assets'], [{**slots[0], 'sha256': new_sha}])


def test_rebuild_reads_latest_body_and_resumes_same_new_node_after_interruption(tmp_path, monkeypatch):
    canvas = dict(target_url='https://example.test/canvas', target_project_id='p', model='Seedance 2.5',
                  aspect_ratio='9:16', resolution='480p')
    plan = dict(first_frame=0, end_frame=240, product_visible_frames=[], fps=30, segments=[
        dict(id=k, mode='text', frames=frames, appearance=[], dialogue_ids=[], depth_omission_reason='遮挡',
             causal_action_chain=[dict(action='转头', observer='同伴', dialogue_ids=[])])
        for k, frames in [('A', [0, 120]), ('B', [120, 240])]])
    src = tmp_path / 'scene.png'
    src.write_bytes(b'isolated image bytes')
    plan['references'] = {'场景': dict(path=src.name, sha256=rf.digest(src), role='appearance')}
    plan['segments'][0]['appearance'] = ['场景']
    write_json(tmp_path / PLAN, plan)
    write_json(tmp_path / 'narrative.json', {'dialogues': []})
    groups = [dict(id=r['id'], node_name=r['id'], source_segment_ids=[r['id']], source_frames=r['frames'],
                   reference_keys=[], materials=[], dialogue_ids=[], generate_duration_seconds=4,
                   prompt='### 素材职责\n纸灯亮起。') for r in plan['segments']]
    groups[0].update(reference_keys=['场景'], prompt='### 素材职责\n@场景 纸灯亮起。', materials=[
        dict(reference='@场景', uses_by_source_segment=['A'], **plan['references']['场景'])])
    packet = dict(canvas=canvas, groups=groups, plan_sha256=rf.digest(tmp_path / PLAN), fps=30,
                  narrative_id='n', narrative_sha256=rf.digest(tmp_path / 'narrative.json'))
    path = tmp_path / 'groups.json'
    write_json(path, packet)
    manual = '### 素材职责\n灯亮后，她才抬头。'
    data = dict(model=json.dumps(rf._SEEDANCE_MODEL), mode=json.dumps(rf._SEEDANCE_REFERENCE_MODES[0]),
                videoMode='reference', ratio='9:16', resolution='480p', duration=4,
                outputs={}, prompt=manual, promptModel=[[{'type': 'Write', 'text': manual}]])
    chip = token(('card', 'image'), 1)
    native, rich = _serialize({**groups[0], 'prompt': manual + '看向 @场景。'}, [('card', 'image')],
                              {('card', 'image'): chip})
    ws = Workspace([node('old', 'A', **{**data, 'outputs': {'video': 'already-generated'},
                                          'prompt': native, 'promptModel': rich}),
                    node('other', 'B', **{**data, 'prompt': '', 'promptModel': []}),
                    node('card', '1:1参考｜场景', 'remote-imageNode', hash=rf.digest(src))])
    ws.graph['nodes'][0].update(parentNode='inner', position={'x': 10, 'y': 12})
    ws.graph['nodes'].extend([
        dict(id='inner', type='canvasGroup', data={}, parentNode='outer', position={'x': 20, 'y': 42}),
        dict(id='outer', type='canvasGroup', data={}, position={'x': 100, 'y': 300}),
    ])
    ws.graph['edges'] = [dict(id='existing', source='card', sourceHandle='image', target='old', targetHandle='in')]
    ws.page.locator.return_value.count.return_value = 1
    monkeypatch.setattr(rf, 'recreation_groups', lambda *_, **__: (packet, canvas))
    monkeypatch.setattr(rf, 'current_recreation_narrative', lambda _: (
        {'checksum': packet['narrative_sha256']}, read_json(tmp_path / 'narrative.json')))
    monkeypatch.setattr(rf, 'load_kickoff', lambda _: {})
    from contextlib import contextmanager
    suspended = []

    @contextmanager
    def open_mock(*args, image_preload_scope, **kwargs):
        with image_preload_scope:
            suspended.append(True)
            image_preload_scope.callback(suspended.pop)
            yield ws

    monkeypatch.setattr(rf, 'open_workspace', open_mock)
    created = []

    def create(*_, **__):
        ident = 'new' + str(len(created))
        created.append(ident)
        ws.graph['nodes'].append(node(ident, '视频', **{**data, 'prompt': '', 'promptModel': []}))
        return ident

    ui = SimpleNamespace(workspace=ws, page=ws.page, close_dialog=lambda: None, _new_node=create,
                         _wait_canvas=lambda predicate, *_, **__: predicate(ws.graph))
    monkeypatch.setattr(rf, 'RedframeVideoDraftUI', lambda *_, **__: ui)
    from scripts.core import redframe_draft_ui as draft_ui
    monkeypatch.setattr(draft_ui, '_empty_point', lambda _: (100, 200))
    monkeypatch.setattr(draft_ui, '_reload', lambda _: None)
    def insert(_, ident, labels):
        assert ident == 'new0' and labels == ['图片1']
        fresh = rf.canvas_nodes(ws.graph)[ident]['data']
        fresh.update(prompt=chip[0], promptModel=[[chip[1]]])
    monkeypatch.setattr(draft_ui, '_insert_references', insert)
    for name in ['_reload', '_fit']:
        monkeypatch.setattr(rf, name, lambda *_: None)
    def capture(*args, **kwargs):
        assert not suspended
        return dict(screenshots={}, min_gap_px=10)
    monkeypatch.setattr(rf, 'verify_and_capture_layout', capture)
    positions = []
    monkeypatch.setattr(rf, '_position', lambda _, p: positions.append(p))
    with pytest.raises(ValueError, match='已生成'):
        rf.write_recreation(tmp_path, path, host_browser=None, rebuild_segments=['A'])
    assert not created and not suspended
    original = deepcopy(ws.graph['nodes'])
    def stop(*args):
        raise RuntimeError('interrupted after creation')
    monkeypatch.setattr(rf, '_configure', stop)
    rebuild = lambda: rf.write_recreation(tmp_path, path, host_browser=None, rebuild_segments=['A'], use_canvas_prompt=True)
    with pytest.raises(RuntimeError, match='interrupted'):
        rebuild()
    receipt = read_json(tmp_path / rf.DELIVERY_RECEIPT)
    assert receipt['recreation']['nodes']['A'] == 'old'
    assert receipt['recreation_pending']['nodes'] == {'A': 'new0'}
    monkeypatch.setattr(rf, '_configure', draft_ui._configure)
    assert rebuild()['written_draft_count'] == 1
    receipt = read_json(tmp_path / rf.DELIVERY_RECEIPT)
    assert created == ['new0'] and ws.graph['nodes'][:len(original)] == original
    fresh = rf.canvas_nodes(ws.graph)['new0']['data']
    assert fresh['prompt'] == native and fresh['promptModel'] == rich and not fresh['outputs']
    assert [(e['source'], e['target']) for e in ws.graph['edges']] == [('card', 'old'), ('card', 'new0')]
    assert receipt['recreation']['nodes'] == {'A': 'new0', 'B': 'other'}
    assert receipt['recreation']['retired_nodes'] == ['old'] and 'recreation_pending' not in receipt
    assert positions[-1]['new0'][1] == 354
    assert positions[-1]['new0'][0] > original[0]['position']['x']
    assert rf.write_recreation(tmp_path, path, host_browser=None)['written_draft_count'] == 1
    assert created == ['new0']
    assert rf.canvas_nodes(ws.graph)['other']['data']['prompt'] == groups[1]['prompt']
    assert read_json(tmp_path / rf.DELIVERY_RECEIPT)['recreation']['nodes'] == {'A': 'new0', 'B': 'other'}


def test_sync_recovers_interrupted_revision_only_after_unambiguous_manual_choice():
    group = dict(id='S', source_segment_ids=['S'], node_name='S', materials=[], reference_keys=[],
                 generate_duration_seconds=4)
    packet = dict(groups=[group], canvas={}, plan_sha256='hash')
    receipt = dict(recreation={'nodes': {'S': 'old'}},
                   recreation_pending=dict(nodes={'S': 'new'}, assets={}))
    ws = Workspace([node('old', 'S'), node('new', 'S｜重建-123456789abc')])
    before = deepcopy(receipt)
    with pytest.raises(ValueError, match='明确删留'):
        rf._sync_inventory(ws, receipt, packet, {}, set(), manual=True)
    assert receipt == before
    ws.graph['nodes'].pop(0)
    state = rf._sync_inventory(ws, receipt, packet, {}, set(), manual=True)
    assert state['nodes'] == {'S': 'new'} and 'recreation_pending' not in receipt
    assert state['incomplete'].keys() == {'S'} and state['rows'] == []
    assert state['resumable'] == {'S': 'new'}
