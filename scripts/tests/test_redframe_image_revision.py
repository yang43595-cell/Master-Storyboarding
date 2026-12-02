import base64
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts import redframe_image_revision as revision
from scripts.core.io import read_json, sha256_file, write_json


def inputs(tmp_path, monkeypatch, *, storyboard=False):
    source = tmp_path / '已确认.png'
    source.write_bytes(b'confirmed source bytes')
    target = 'SHOT-11' if storyboard else 'AST-HALL@BUSY'
    args = ['--project', str(tmp_path), '--request', '修订请求.json', '--previous', '上一版.json',
            '--receipt', '新候选.json']
    native = dict(model=json.dumps(['volcengineArkVideo', 'doubao-seedream-5-5-261028']),
                  count=1, ratio='16:9', size='2K')
    write_json(tmp_path / '上一版.json', dict(target='SHOT-11' if storyboard else 'AST-HALL@WIDE',
               image_submission=dict(node_id='old', canvas_id='hall', project_id='project1',
                                     settings=native, sources={'source': sha256_file(source)})))
    write_json(tmp_path / '修订请求.json', dict(image_targets=[target], previous_target='SHOT-11' if storyboard else 'AST-HALL@WIDE', brief='调近人物站位',
               image_output_kinds={target: '环境'}, source_files=[source.name]))
    monkeypatch.setattr(revision, 'load_kickoff', lambda _: dict(canvas=dict(platform='redframe',
                        target_url='https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=hall',
                        target_project_id='project1'), image_generation=dict(provider='redframe',
                        model='Doubao Seedream 5.5', scope='required_assets_and_supplements')))
    return args


@pytest.mark.parametrize('storyboard', [False, True])
def test_single_revision_preview_uses_approved_source_only(tmp_path, monkeypatch, storyboard):
    args = inputs(tmp_path, monkeypatch, storyboard=storyboard)
    original = set(tmp_path.iterdir())
    plan = revision.main(args)
    assert plan['submits'] == 0 and set(plan['sources']) == {'source'}
    assert set(tmp_path.iterdir()) == original
    (tmp_path / '已确认.png').write_bytes(b'replaced')
    with pytest.raises(ValueError, match='唯一复用'):
        revision.main(args)


def test_revision_grant_accepts_aliases_and_rejects_a_different_model(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch, storyboard=True)
    kickoff = revision.load_kickoff(tmp_path)
    monkeypatch.setattr(revision, 'load_kickoff', lambda _: kickoff)
    kickoff['image_generation']['model'] = 'Seedream 5.5'
    assert revision.main(args)['submits'] == 0
    kickoff['image_generation']['model'] = 'Seedream 5.0 Pro'
    with pytest.raises(ValueError, match='当前生图授权'):
        revision.main(args)


def test_gate_blocks_before_canvas_and_query_resumes_without_resubmission(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch, storyboard=True) + ['--apply', '--actor-id', 'editor', '--task-id', 'rev']
    calls = []
    output = 'assets/candidate/out.png'
    def write_attempt(node, *, receipt, save_receipt, **kwargs):
        calls.append('submit')
        receipt['image_submission'] = dict(node_id=node)
        save_receipt(receipt)
        raise RuntimeError('timeout after click')
    buf = BytesIO()
    Image.new('RGB', (32, 24)).save(buf, format='PNG')
    def query(r, *, timeout):
        calls.append('query')
        return dict(node_id='candidate', status='output_observed', output=output)
    ui = SimpleNamespace(
        resume_image_node=lambda r, save, x, y: r.setdefault('node_id', 'candidate'),
        rename=lambda *_: None, connect=lambda *_: None, write_prompt=lambda *_: 'prompt',
        submit_once=write_attempt, query=query,
        finish_asset_image=lambda p,r,s,output_kind:r['image_result'],
        assert_target=lambda:None, page=SimpleNamespace(reload=lambda **_:None,
            evaluate=lambda *_:base64.b64encode(buf.getvalue()).decode()),
        workspace=SimpleNamespace(directory='project1', read_canvas=lambda:{'nodes':[
            dict(type='remote-imageGenerationNode',id='candidate',data=dict(outputs={'image':{'value':{'url':output}}}))]}))
    @contextmanager
    def session(*args, **kwargs):
        calls.append('browser')
        yield ui
    monkeypatch.setattr(revision,'image_browser_session',session)
    monkeypatch.setattr(revision,'new_card_point',lambda *_:(10,20))
    monkeypatch.setattr(revision,'configure',lambda *_:None)
    monkeypatch.setattr(revision,'check_preparation',lambda *_:calls.append('gate'))
    with pytest.raises(RuntimeError,match='timeout after click'):
        revision.main(args,host_browser=True)
    result=revision.main(args,host_browser=True)
    assert result['next_step']=='review_local_file'
    assert read_json(tmp_path/'新候选.json')['canvas_verified_phase']=='after_refresh'
    other = list(args)
    other[other.index('新候选.json')] = '另一个回执.json'
    assert revision.main(other,host_browser=True)==result
    assert not (tmp_path / '另一个回执.json').exists()
    assert revision.main(args,host_browser=True)==result
    assert calls==['gate','browser','submit','browser','query']


def test_existing_legacy_submission_with_wrong_binding_is_not_reused(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch, storyboard=True)
    previous = read_json(tmp_path / '上一版.json')
    write_json(tmp_path / '新候选.json', {
        'target': previous['target'], 'node_id': 'new',
        'request_sha256': sha256_file(tmp_path / '修订请求.json'),
        'image_submission': {**previous['image_submission'], 'node_id': 'new'}})
    assert revision.main(args)['next_step'] == 'query_original_submission'
    current = read_json(tmp_path / '新候选.json')
    current['image_submission']['sources'] = {'wrong-card': 'a' * 64}
    write_json(tmp_path / '新候选.json', current)
    with pytest.raises(ValueError, match='其他请求'):
        revision.main(args)


def test_prepare_request_patches_only_one_scene_and_keeps_original(tmp_path):
    p = tmp_path / '制作请求.json'
    images = [tmp_path / (name+'.png') for name in ('旧候机厅','旧客厅')]
    for path in images:
        path.write_bytes(path.name.encode())
    scenes = [dict(asset_id='AST-'+str(i), output_id='WIDE', prompt='早班旅客稀少。',
                   source={'path':path.name,'sha256':sha256_file(path)}) for i,path in enumerate(images)]
    old = dict(brief='两场景制作', image_targets=['AST-0@WIDE','AST-1@WIDE'],
               scenes=scenes, image_output_kinds=dict.fromkeys(['AST-0@WIDE','AST-1@WIDE'],'环境'),
               source_files=[p.name for p in images], decision_ref='previous approval')
    write_json(p, old)
    write_json(tmp_path/'上版.json', {'request_sha256':sha256_file(p),'target':'AST-0@WIDE'})
    args = ['prepare-request','--project',str(tmp_path),'--request','新制作请求.json','--previous','上版.json',
            '--replace','早班旅客稀少','大部分座位坐满']
    result = revision.main(args)
    new = read_json(Path(result['request']))
    assert new['image_targets']==['AST-0@WIDE'] and new['source_files']==['旧候机厅.png']
    assert new['scenes'][0]['prompt']=='大部分座位坐满。' and 'decision_ref' not in new
    assert read_json(p)==old
    with pytest.raises(ValueError, match='未唯一命中'):
        revision.main(args[:-2]+['不存在','换措辞'])


def test_prepare_request_uses_singular_create_target_and_separate_output(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch, storyboard=True)
    previous = tmp_path / "上一版.json"
    source = tmp_path / "首次生成.json"
    original = {"target": "SHOT-11", "prompt": "角色坐下。", "source_files": ["已确认.png"], "output_path": "旧图.png"}
    write_json(source, original)
    write_json(previous, {**read_json(previous), "request_sha256": sha256_file(source)})
    destination = "独立修订.json"
    prepared = revision.main(["prepare-request", "--project", str(tmp_path), "--previous", previous.name,
                              "--from-request", source.name, "--request", destination,
                              "--new-prompt", "角色站到左侧。"])
    assert prepared["target"] == "SHOT-11"
    result = read_json(tmp_path / destination)
    assert result["target"] == "SHOT-11" and "output_path" not in result
    args[args.index("修订请求.json")] = destination
    assert revision.main(args)["submits"] == 0
    assert read_json(source) == original


def test_canvas_creation_only_is_serialized_across_requests(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    first_inside, second_attempting, second_inside = (threading.Event() for _ in range(3))
    def ui(label):
        def create(*args):
            if label=='first':
                first_inside.set()
                assert second_attempting.wait(2)
                assert not second_inside.wait(.1)
            else:
                second_inside.set()
            return label
        def end_before_submit(*args):
            if label=='first':
                assert second_inside.wait(2), '锁不应覆盖后续写词'
            raise ValueError('本测试停在建卡后')
        return SimpleNamespace(resume_image_node=create, rename=end_before_submit)
    plan = {'canvas_url':'https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=one','original_node':'source'}
    monkeypatch.setattr(revision,'new_card_point',lambda *args:(10,10))
    def run(label):
        if label=='second':
            assert first_inside.wait(2)
            second_attempting.set()
        with pytest.raises(ValueError, match='停在建卡后'):
            revision.run_revision(ui(label), tmp_path, plan, {}, lambda:None, tmp_path/label)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, ['first','second']))


def test_new_output_requires_explicit_parent_even_in_local_preview(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)
    request = tmp_path / '修订请求.json'
    spec = read_json(request)
    del spec['previous_target']
    write_json(request, spec)
    with pytest.raises(ValueError, match='previous_target'):
        revision.main(args)
    assert not (tmp_path / '新候选.json').exists()


@pytest.mark.parametrize('model_name,expected_code', [
    ('Doubao Seedream 5.5', '["volcengineArkVideo","doubao-seedream-5-5-261028"]'),
    ('Doubao Seedream 5.0 Pro', '["volcengineArkVideo","doubao-seedream-5-0-pro-260428"]'),
])
def test_create_preflight_resolves_models_and_checks_grant(tmp_path, monkeypatch, model_name, expected_code):
    src = tmp_path / '参考.png'
    src.write_bytes(b'src-bytes')
    write_json(tmp_path / '制作请求.json', {
        'target': 'SUP-01',
        'output_path': '04_资产/新补图.png',
        'prompt': '按参考构图生成清晰新图',
        'source_files': ['参考.png'],
        'settings': {'model': model_name, 'ratio': '9:16', 'size': '2K', 'count': 1},
    })
    kickoff = dict(
        canvas=dict(platform='redframe', target_url='https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=c1',
                    target_project_id='project1', aspect_ratio='9:16', canvas_title='进行中/测试开场/碳酸'),
        image_generation=dict(provider='redframe', model=model_name, scope='required_assets_and_supplements'),
    )
    monkeypatch.setattr(revision, 'load_kickoff', lambda _: kickoff)
    res = revision.main(['create', '--project', str(tmp_path), '--request', '制作请求.json', '--receipt', '回执.json'])
    assert res == {
        'ok': True, 'mode': 'preflight', 'target': 'SUP-01', 'output_path': '04_资产/新补图.png',
        'canvas_title': '进行中/测试开场/碳酸',
        'source_count': 1, 'settings': {'model': expected_code, 'ratio': '9:16', 'size': '2K', 'count': 1},
    }
    assert not (tmp_path / '回执.json').exists()
    kickoff['image_generation']['scope'] = 'required_asset_outputs'
    with pytest.raises(ValueError, match='未覆盖'):
        revision.main(['create', '--project', str(tmp_path), '--request', '制作请求.json', '--receipt', '回执.json'])


@pytest.mark.parametrize('model_code,expected_text', [
    ('["volcengineArkVideo","doubao-seedream-5-0-pro-260428"]', 'Seedream 5.0'),
    ('["volcengineArkVideo","doubao-seedream-5-5-261028"]', 'Seedream 5.5'),
])
def test_configure_selects_seedream_variant_and_skips_matching_data(model_code, expected_text):
    clicks = []
    node_data = {'model': '["volcengineArkVideo","other"]', 'ratio': '9:16', 'size': '2K'}

    class Locator:
        def __init__(self, label):
            self.label = label
        def get_by_role(self, role, name=None, exact=False):
            return Locator(name or role)
        def filter(self, has_text):
            return Locator(has_text)
        def click(self):
            clicks.append(self.label)
            if self.label == expected_text:
                node_data['model'] = model_code

    ui = SimpleNamespace(
        workspace=SimpleNamespace(read_canvas=lambda: {'nodes': [{'id': 'gen1', 'type': 'remote-imageGenerationNode', 'data': node_data}]}),
        focus=lambda _: Locator('focus'),
        page=SimpleNamespace(get_by_role=lambda role, **kw: Locator(role), keyboard=SimpleNamespace(press=lambda *_: None)),
        _wait_canvas=lambda pred, *args, **kw: pred({'nodes': [{'id': 'gen1', 'type': 'remote-imageGenerationNode', 'data': node_data}]}),
    )
    settings = {'model': model_code, 'ratio': '9:16', 'size': '2K', 'count': 1}
    revision.configure(ui, 'gen1', settings)
    assert clicks == ['生成模型', expected_text]
    clicks.clear()
    revision.configure(ui, 'gen1', settings)
    assert clicks == []


def test_create_apply_fits_viewport_reuses_hashed_source_and_downloads_output(tmp_path, monkeypatch):
    from scripts.core import redframe_image_ui

    monkeypatch.setattr(redframe_image_ui, "_project_face_asset", lambda *_: False)
    reused_src, new_src = tmp_path / '旧参考.png', tmp_path / '新参考.png'
    reused_src.write_bytes(b'reused-bytes')
    new_src.write_bytes(b'new-bytes')
    write_json(tmp_path / '既有回执.json', {
        'canvas_id': 'c1',
        'image_submission': {'sources': {'node-reused': sha256_file(reused_src)}},
    })
    write_json(tmp_path / '制作请求.json', {
        'image_targets': ['AST-CH-01@WIDE'],
        'prompt': '生成角色广角图',
        'source_files': ['旧参考.png', '新参考.png'],
        'source_roles': ['角色参考', '道具参考'],
        'source_assets': {'新参考.png': ['AST-CH-01', '大头照']},
        'image_output_kinds': {'AST-CH-01@WIDE': '人物单图'},
    })
    monkeypatch.setattr(revision, 'load_kickoff', lambda _: dict(
        canvas=dict(platform='redframe', target_url='https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=c1',
                    target_project_id='project1', aspect_ratio='9:16', canvas_title='进行中/测试开场/碳酸'),
        image_generation=dict(provider='redframe', model='Doubao Seedream 5.0 Pro', scope='required_asset_outputs'),
    ))
    buf = BytesIO()
    Image.new('RGB', (48, 64)).save(buf, format='PNG')
    out_png = buf.getvalue()
    fit_calls, uploads, renames, ensured, connects = [], [], [], [], []
    eval_calls = [0]
    nodes = [
        {'id': 'node-reused', 'type': 'remote-imageNode', 'data': {}},
        {'id': 'gen-new', 'type': 'remote-imageGenerationNode', 'data': {'outputs': {'image': {'value': {'url': 'assets/gen-new/out.png'}}}}},
    ]

    def evaluate(script, arg=None):
        if isinstance(arg, dict) and 'directory' in arg:
            return base64.b64encode(out_png).decode()
        eval_calls[0] += 1
        return None if eval_calls[0] == 1 else [160, 220]

    def upload_source(path, x, y):
        assert 0 < x < 3000 and 0 < y < 2200
        uploads.append((Path(path).name, x, y))
        return 'node-uploaded'

    def submit_once(node, *, settings, sources, prompt, receipt, save_receipt):
        receipt['image_submission'] = dict(node_id=node, sources=sources, settings=settings)
        save_receipt(receipt)

    ui = SimpleNamespace(
        page=SimpleNamespace(viewport_size={'width': 3000, 'height': 2200}, evaluate=evaluate, reload=lambda **_: None),
        workspace=SimpleNamespace(directory='project1', read_canvas=lambda: {'nodes': nodes}),
        fit_view=lambda: fit_calls.append('fit'),
        ensure_canvas_title=lambda title: title,
        upload_source=upload_source,
        rename=lambda nid, label: renames.append((nid, label)),
        ensure_asset_card=lambda p, ast, kind, nid, sha, r, s: ensured.append((ast, kind, nid, sha)),
        resume_image_node=lambda r, save, x, y: r.setdefault('node_id', 'gen-new'),
        connect=lambda s, t: connects.append((s, t)),
        write_prompt=lambda nid, parts: 'prompt-body',
        submit_once=submit_once,
        query=lambda r, timeout: {'node_id': 'gen-new', 'status': 'output_observed', 'output': 'assets/gen-new/out.png'},
        finish_asset_image=lambda p, r, s, output_kind: r['image_result'],
        assert_target=lambda: None,
    )

    @contextmanager
    def session(*args, **kwargs):
        yield ui

    monkeypatch.setattr(revision, 'image_browser_session', session)
    monkeypatch.setattr(revision, 'new_card_point', lambda *_: (_ for _ in ()).throw(ValueError('viewport full')))
    monkeypatch.setattr(revision, 'configure', lambda *_: None)

    res = revision.main(['create', '--project', str(tmp_path), '--request', '制作请求.json',
                         '--receipt', '新回执.json', '--output', '04_资产/新成图.png', '--apply'], host_browser=True)
    assert res['ok'] is True and res['file']['path'] == '04_资产/新成图.png'
    assert res['file']['dimensions'] == [48, 64]
    assert (tmp_path / '04_资产/新成图.png').read_bytes() == out_png
    assert fit_calls == ['fit']
    assert uploads == [('新参考.png', 160, 220)]
    assert renames == [('node-uploaded', '新参考'), ('gen-new', '新成图')]
    assert ensured == [('AST-CH-01', '大头照', 'node-uploaded', sha256_file(new_src))]
    assert connects == [('node-reused', 'gen-new'), ('node-uploaded', 'gen-new')]
    assert read_json(tmp_path / '新回执.json')['file'] == res['file']
    second = revision.main(['create', '--project', str(tmp_path), '--request', '制作请求.json',
                            '--receipt', '另一本回执.json', '--output', '另一成图.png', '--apply'], host_browser=True)
    assert second == res
    assert not (tmp_path / '另一本回执.json').exists()


@pytest.mark.parametrize(("kind", "expected"), [("大头照", "3:4"), ("服装三视图", "4:3")])
def test_create_uses_asset_ratios_and_checks_the_model_grant(tmp_path, monkeypatch, kind, expected):
    inputs(tmp_path, monkeypatch)
    kickoff = revision.load_kickoff(tmp_path)
    kickoff["canvas"]["canvas_title"] = "进行中/测试开场/碳酸"
    kickoff["canvas"]["aspect_ratio"] = "9:16"
    monkeypatch.setattr(revision, "load_kickoff", lambda _: kickoff)
    request = tmp_path / "first.json"
    spec = {"target": "AST-HALL@FIRST", "output_kind": kind, "prompt": "具体画面", "output_path": "成图.png"}
    write_json(request, spec)
    assert revision.create_plan(tmp_path, request)["settings"]["ratio"] == expected
    write_json(request, {**spec, "settings": {"model": "Seedream 5.0"}})
    with pytest.raises(ValueError, match="授权"):
        revision.create_plan(tmp_path, request)


def test_creation_and_revision_share_production_isolation(tmp_path, monkeypatch):
    from test_candidate_test_mode import setup

    setup(tmp_path)
    revise = inputs(tmp_path, monkeypatch, storyboard=True)
    create = ['create', '--project', str(tmp_path), '--request', '修订请求.json',
              '--receipt', 'first.json', '--output', 'candidate.png']
    for args in (create, revise):
        with pytest.raises(ValueError, match="候选测试"):
            revision.main([*args, '--apply'], host_browser=True)
    assert not (tmp_path / "first.json").exists()
    assert not (tmp_path / "新候选.json").exists()
