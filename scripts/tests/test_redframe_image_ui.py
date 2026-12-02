"""Offline action-protocol tests, not a live Redframe integration/visual test.

Native field/chip shapes are sanitized from the airport run's persisted node
readback (2026-11-17 17:06 UTC). Page objects below are explicit test doubles;
they do not claim that current production DOM or provider submission was tested.
"""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from scripts.core.redframe_image_ui import (
    ImageUIError, RedframeImageUI, _prompt_parts, image_browser_session,
)
from scripts.core.redframe_workspace import RedframeWorkspaceError

URL = 'https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=canvas'
MODEL = '["volcengineArkVideo","doubao-seedream-5-5-261028"]'
SETTINGS = dict(model=MODEL, ratio='9:16', size='1K', count=1)
SOURCE_HASH = 'a' * 64


def graph():
    # The Write/Custom nesting, imageReference class, percent-encoded identity,
    # data-value and model representation are the observed native format.
    chip = ('<span style="display: inline-block;"><span class="imageReference" '
            f'data-reference-id="{quote(json.dumps(["source", "image"]), safe="")}" '
            'data-value="{{ref 1}}">参考 1</span></span>')
    data = {**SETTINGS, 'label': 'image', 'prompt': '{{ref 1}} reference description',
            'promptModel': [[{'type': 'Write', 'text': ''}, {'type': 'Custom', 'html': chip},
                             {'type': 'Write', 'text': ' reference description'}]],
            'outputs': {'image': {'value': {'url': 'assets/target/old.png'}}}}
    return {'toonflowCanvas': True, 'nodes': [
        {'id': 'source', 'type': 'remote-imageNode', 'data': {
            'outputs': {'image': {'value': {'url': 'assets/source/original.png'}}}}},
        {'id': 'target', 'type': 'remote-imageGenerationNode', 'data': data}],
        'edges': [{'source': 'source', 'sourceHandle': 'image', 'target': 'target', 'targetHandle': 'in'}]}


class Workspace:
    read_budget = 30_000

    def __init__(self, value=None):
        self.graph = graph() if value is None else value
        self.hash = SOURCE_HASH
        self.waits = []
        self.on_digest = None

    def read_canvas(self, **_kwargs):
        return deepcopy(self.graph)

    def digest_image_outputs(self, nodes, *, budget_ms=None):
        if self.on_digest:
            self.on_digest()
        return [{'node_id': n['id'], 'status': 200, 'error': None, 'sha256': self.hash} for n in nodes]

    def wait_for_image_result(self, node_id, previous_output, *, timeout):
        self.waits.append((node_id, previous_output, timeout))
        return 'assets/target/new.png'


class Control:
    def __init__(self, page, name, *, count=1):
        self.page, self.name, self.matches = page, name, count

    def count(self):
        return self.matches

    def wait_for(self, **kwargs):
        assert kwargs == dict(state='attached', timeout=7000)
        self.page.waits.append(self.name)

    def get_attribute(self, attr, **kwargs):
        assert attr == 'title'
        assert kwargs['timeout'] == 7000
        return self.page.project_title

    def bounding_box(self, **kwargs):
        assert kwargs['timeout'] == 7000
        return self.page.box

    def click(self, **kwargs):
        self.page.clicks.append((self.name, kwargs))
        assert kwargs['timeout'] == 7000
        if self.name == self.page.fail_click:
            raise TimeoutError('test click outcome intentionally unknown')
        if self.name == '适应视图' and self.page.fit_box:
            self.page.box = self.page.fit_box

    def get_by_role(self, role, *, name, exact):
        return self.page.get_by_role(role, name=name, exact=exact)

    def locator(self, selector):
        return Control(self.page, selector)


class Page:
    def __init__(self):
        self.url, self.project_title = URL, '/app/data/workspaces/project'
        self.viewport_size = {'width': 3000, 'height': 2200}
        self.box = dict(x=100, y=100, width=300, height=300)
        self.fit_box = None
        self.fail_click = None
        self.clicks, self.timeouts, self.waits, self.closed = [], [], [], False
        self.duplicate_generate = False
        self.dialog_count = 0

    def set_default_timeout(self, value):
        self.timeouts.append(value)

    def set_default_navigation_timeout(self, value):
        self.timeouts.append(value)

    def set_viewport_size(self, value):
        self.viewport_size = value

    def get_by_label(self, name, *, exact):
        assert exact and name == '项目名称'
        return Control(self, name)

    def get_by_role(self, role, *, name, exact):
        assert exact
        count = self.dialog_count if name == '关闭对话' else 2 if name == '生成图片' and self.duplicate_generate else 1
        return Control(self, name, count=count)

    def locator(self, selector):
        return Control(self, selector)

    def goto(self, url, **kwargs):
        assert kwargs == dict(wait_until='domcontentloaded', timeout=30000)
        self.url = url

    def close(self):
        self.closed = True


def adapter():
    page, workspace = Page(), Workspace()
    return RedframeImageUI(page, 'project', URL, workspace=workspace), page, workspace


def kwargs():
    return dict(settings=SETTINGS, sources={'source': SOURCE_HASH}, prompt='{{ref 1}} reference description')


@pytest.mark.parametrize('fault', ['missing', 'empty', 'invalid', 'unreadable', 'wrong_format', 'truncated'])
def test_local_source_image_is_checked_before_canvas_upload(tmp_path, monkeypatch, fault):
    from PIL import Image

    ui, _, _ = adapter()
    path = tmp_path / ('source.jpg' if fault == 'truncated' else 'source.png')
    if fault == 'empty':
        path.touch()
    elif fault == 'invalid':
        path.write_bytes(b'not a reference image')
    elif fault == 'wrong_format':
        Image.new('RGB', (8, 8)).save(path, format='GIF')
    elif fault == 'truncated':
        Image.new('RGB', (8, 8)).save(path)
        path.write_bytes(path.read_bytes()[:-12])
    elif fault == 'unreadable':
        path.touch()

        def open_unreadable(*_args, **_kwargs):
            raise PermissionError(path)

        monkeypatch.setattr(Image, 'open', open_unreadable)

    def no_upload(*_args, **_kwargs):
        pytest.fail('invalid image reached the canvas upload action')

    monkeypatch.setattr(ui, '_new_node', no_upload)
    with pytest.raises(ValueError, match='local reference image'):
        ui.upload_source(path, 10, 10)


@pytest.mark.parametrize(('name', 'image_format'), [
    ('source.png', None), ('source.JPG', None), ('source.jpeg', None), ('source.webp', None),
    ('renamed.png', 'JPEG'),
])
def test_supported_local_source_image_reaches_canvas_upload(tmp_path, monkeypatch, name, image_format):
    from PIL import Image

    ui, _, _ = adapter()
    path = tmp_path / name
    Image.new('RGB', (8, 8)).save(path, format=image_format)

    def upload(x, y, *, path):
        assert (x, y, path) == (10, 20, (tmp_path / name).resolve())
        return 'image-node'

    monkeypatch.setattr(ui, '_new_node', upload)
    assert ui.upload_source(path, 10, 20) == 'image-node'


def test_image_upload_waits_for_persisted_output_path(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from PIL import Image

    ui, page, workspace = adapter()
    path = tmp_path / 'SUP-04-R03.png'
    Image.new('RGB', (8, 8)).save(path)
    menu = MagicMock()
    menu.get_by_text.return_value.count.return_value = 1
    chooser = MagicMock()
    monkeypatch.setattr(page, 'locator', lambda _: menu)
    monkeypatch.setattr(page, 'mouse', MagicMock(), raising=False)
    monkeypatch.setattr(page, 'expect_file_chooser', lambda **_: chooser, raising=False)

    def observe(created, operation, *, timeout):
        assert operation == 'create image node' and timeout == 60
        snapshot = workspace.read_canvas()
        assert created(snapshot) is None
        node = {'id': 'uploaded', 'type': 'remote-imageNode', 'data': {}}
        snapshot['nodes'].append(node)
        assert created(snapshot) is None
        node['data']['outputs'] = {'image': {'value': {'url': 'assets/uploaded/source.png'}}}
        return created(snapshot)

    monkeypatch.setattr(ui, '_wait_canvas', observe)
    assert ui.upload_source(path, 10, 20) == 'uploaded'
    chooser.__enter__.return_value.value.set_files.assert_called_once_with(str(path.resolve()), timeout=ui.timeout)


def test_preflight_reads_native_chip_edge_settings_and_original_bytes():
    ui, page, _ = adapter()
    result = ui.preflight('target', **kwargs())
    assert result['previous_output'] == 'assets/target/old.png'
    assert result['canvas_id'] == 'canvas' and result['project_id'] == 'project'
    assert len(result['input_sha256']) == 64
    assert page.clicks == []


@pytest.mark.parametrize('fault', ['wrong_source_bytes', 'wrong_ratio', 'wrong_port', 'extra_edge',
                                  'fake_plain_reference', 'unknown_chip', 'changed_while_reading'])
def test_preflight_rejects_real_input_conflicts_without_clicking(fault):
    ui, page, workspace = adapter()
    data = workspace.graph['nodes'][1]['data']
    if fault == 'wrong_source_bytes':
        workspace.hash = 'b' * 64
    elif fault == 'wrong_ratio':
        data['ratio'] = 'adaptive'
    elif fault == 'wrong_port':
        workspace.graph['edges'][0]['sourceHandle'] = 'text'
    elif fault == 'extra_edge':
        workspace.graph['edges'].append(dict(workspace.graph['edges'][0]))
    elif fault == 'fake_plain_reference':
        data['promptModel'] = [[dict(type='Write', text=data['prompt'])]]
    elif fault == 'unknown_chip':
        data['promptModel'][0][1]['html'] = '<span>reference</span>'
    else:
        workspace.on_digest = lambda: data.update(ratio='16:9')
    with pytest.raises((ImageUIError, ValueError)):
        ui.preflight('target', **kwargs())
    assert page.clicks == []


def test_recorded_native_prompt_format_preserves_text_and_identity():
    data = graph()['nodes'][1]['data']
    text, mentions = _prompt_parts(data)
    assert (text, mentions) == ('{{ref 1}} reference description', [('source', '{{ref 1}}')])
    data['promptModel'][0].append(dict(type='Write', text='\n\ufeff '))
    assert _prompt_parts(data)[0].endswith('\n\ufeff ')


def test_preflight_rejects_swapped_native_ref_numbers_even_with_same_source_set():
    ui, page, workspace = adapter()
    workspace.graph['nodes'].insert(1, {'id': 'second', 'type': 'remote-imageNode', 'data': {
        'outputs': {'image': {'value': {'url': 'assets/second/other.png'}}}}})
    workspace.graph['edges'].append(dict(source='second', sourceHandle='image', target='target', targetHandle='in'))
    data = workspace.graph['nodes'][-1]['data']
    first_chip = data['promptModel'][0][1]['html']
    wrong_first = first_chip.replace(quote(json.dumps(['source', 'image']), safe=''), quote(json.dumps(['second', 'image']), safe=''))
    wrong_second = first_chip.replace('{{ref 1}}', '{{ref 2}}')
    data['promptModel'] = [[dict(type='Custom', html=wrong_first), dict(type='Custom', html=wrong_second)]]
    data['prompt'] = '{{ref 1}}{{ref 2}}'
    with pytest.raises(ImageUIError, match='slot order'):
        ui.preflight('target', settings=SETTINGS, sources={'source': SOURCE_HASH, 'second': SOURCE_HASH}, prompt=data['prompt'])
    assert page.clicks == []


def test_project_identity_waits_for_the_spa_control_before_inspection():
    ui, page, _ = adapter()
    ui.assert_target()
    assert page.waits == ['项目名称']


def test_timeout_after_generate_never_replays_even_in_a_new_adapter():
    ui, page, workspace = adapter()
    page.fail_click = '生成图片'
    receipt, saved = {}, []
    with pytest.raises(ImageUIError) as error:
        ui.submit_once('target', **kwargs(), receipt=receipt, save_receipt=lambda r: saved.append(deepcopy(r)))
    assert error.value.mutation_unknown
    assert saved[0]['image_submission']['status'] == 'unknown'
    # Reading the original receipt in a new process/session still blocks replay.
    recovered = RedframeImageUI(page, 'project', URL, workspace=workspace)
    with pytest.raises(ImageUIError, match='already recorded'):
        recovered.submit_once('target', **kwargs(), receipt=deepcopy(saved[0]), save_receipt=lambda _: None)
    assert sum(name == '生成图片' for name, _ in page.clicks) == 1
    result = recovered.query(saved[0], timeout=12)
    assert result['status'] == 'output_observed' and not result['visual_quality_verified']
    assert workspace.waits == [('target', 'assets/target/old.png', 12)]


def test_failed_receipt_save_prevents_provider_click():
    ui, page, _ = adapter()
    def fail_save(_receipt):
        raise OSError('read-only test destination')
    with pytest.raises(OSError):
        ui.submit_once('target', **kwargs(), receipt={}, save_receipt=fail_save)
    assert not any(name == '生成图片' for name, _ in page.clicks)


def test_duplicate_generate_control_is_not_resolved_with_first_or_last():
    ui, page, _ = adapter()
    page.duplicate_generate = True
    with pytest.raises(ImageUIError):
        ui.submit_once('target', **kwargs(), receipt={}, save_receipt=lambda _: None)
    assert not any(name == '生成图片' for name, _ in page.clicks)


@pytest.mark.parametrize('fault', ['canvas', 'project'])
def test_target_guard_blocks_other_canvas_and_project(fault):
    ui, page, _ = adapter()
    if fault == 'canvas':
        page.url = URL.replace('canvasId=canvas', 'canvasId=other')
    else:
        page.project_title = '/app/data/workspaces/other'
    with pytest.raises(ImageUIError):
        ui.preflight('target', **kwargs())
    assert page.clicks == []


def test_focus_fits_once_then_returns_actionable_failure():
    ui, page, _ = adapter()
    page.box = dict(x=-100, y=100, width=300, height=300)
    with pytest.raises(ImageUIError, match='outside the task viewport'):
        ui.focus('target')
    assert [name for name, _ in page.clicks] == ['适应视图']


def test_already_saved_edge_does_not_draw_again():
    ui, page, _ = adapter()
    ui.connect('source', 'target')
    assert page.clicks == []


def test_saved_state_poll_retries_transient_read_without_repeating_ui_action(monkeypatch):
    ui, page, workspace = adapter()
    calls = []

    def read(**kwargs):
        calls.append(kwargs['budget_ms'])
        if len(calls) == 1:
            raise RedframeWorkspaceError('canvas read', [{'status': None, 'error': 'budget'}])
        return graph()

    monkeypatch.setattr(workspace, 'read_canvas', read)
    assert ui._wait_canvas(lambda snapshot: snapshot['edges'], 'wire reference') == graph()['edges']
    assert len(calls) == 2
    assert page.clicks == []


def test_unknown_dialogue_selector_is_not_blindly_dismissed():
    ui, page, _ = adapter()
    page.dialog_count = 2
    with pytest.raises(ImageUIError, match='exactly one'):
        ui.close_dialog()
    assert page.clicks == []


def test_browser_scope_closes_page_and_owned_context_on_interrupt():
    page, events = Page(), []
    @contextmanager
    def task_browser(**options):
        assert options == {'redframe': True}
        class Context:
            def new_page(self):
                return page
        try:
            yield Context()
        finally:
            events.append('context_closed')
    with pytest.raises(KeyboardInterrupt):
        with image_browser_session(task_browser, project_id='project', canvas_url=URL):
            raise KeyboardInterrupt()
    assert page.closed and events == ['context_closed']


def test_query_rejects_other_canvas_receipt():
    ui, _, workspace = adapter()
    receipt = {'image_submission': {'node_id': 'target', 'canvas_id': 'other', 'project_id': 'project'}}
    with pytest.raises(ImageUIError, match='another project/canvas'):
        ui.query(receipt)
    assert workspace.waits == []


def test_local_editor_keeps_multiline_text_and_recovers_focus_after_menu_selection():
    """Local contenteditable behavior only; this HTML is NOT captured Redframe DOM."""
    playwright = pytest.importorskip('playwright.sync_api')
    edge = Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
    if not edge.is_file():
        pytest.skip('local headless Edge required for the isolated editor behavior test')
    html = '''<div id="node"><div contenteditable="true" aria-label="生成提示词"></div>
      <button id="refs" aria-label="引用参考素材">引用参考素材</button></div>
      <button id="item" style="display:none">图片1</button><input id="other">
      <script>
      const ed = document.querySelector('[contenteditable]');
      document.querySelector('#refs').onclick = () => document.querySelector('#item').style.display = 'block';
      document.querySelector('#item').onclick = () => {
        const chip = document.createElement('span');
        chip.className = 'imageReference'; chip.contentEditable = 'false';
        chip.setAttribute('data-reference-id', encodeURIComponent(JSON.stringify(['source', 'image'])));
        chip.setAttribute('data-value', '{{ref 1}}'); chip.textContent = '参考 1';
        (ed.lastElementChild || ed).appendChild(chip);
        document.querySelector('#item').style.display = 'none';
        document.querySelector('#other').focus();
      };
      </script>'''
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(executable_path=str(edge), headless=True)
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            page.set_content(html)
            ui = RedframeImageUI(page, 'project', URL, workspace=Workspace())
            # Only exercise editor writes. No target/site identity or persistence is
            # certified by this local behavior test; those use recorded-field tests.
            ui.assert_target = lambda: None
            ui.focus = lambda _node_id: page.locator('#node')
            ui._wait_canvas = lambda _predicate, _operation: None
            prompt = ui.write_prompt('target', ['first line\nsecond line',
                {'index': 1, 'source_id': 'source', 'text': '：description'}, '\nfinal line'])
            actual = page.get_by_label('生成提示词').evaluate('''element => {
              const clone = element.cloneNode(true);
              clone.querySelectorAll('.imageReference').forEach(chip => chip.replaceWith(document.createTextNode(chip.dataset.value)));
              document.body.appendChild(clone);
              const text = clone.innerText; clone.remove(); return text;
            }''')
            assert actual == prompt == 'first line\nsecond line{{ref 1}}：description\nfinal line'
            assert page.locator('#other').input_value() == ''
            assert page.get_by_label('生成提示词').locator('.imageReference').count() == 1
        finally:
            browser.close()


def test_resume_image_node_checkpoints_creation_and_reuses_exact_node(monkeypatch):
    ui, _, _ = adapter()
    saved = []
    receipt = {'target': 'scene'}
    def create(x, y, *, save_baseline):
        save_baseline(['source'])
        assert saved[-1]['previous_node_ids'] == ['source']
        return 'target'
    monkeypatch.setattr(ui, '_new_node', create)
    save = lambda value: saved.append(deepcopy(value))
    assert ui.resume_image_node(receipt, save, 10, 10) == 'target'
    assert ui.resume_image_node(saved[-1], save, 10, 10) == 'target'
    assert len(saved) == 2
    with pytest.raises(ImageUIError, match='find_new_nodes'):
        ui.resume_image_node(saved[0], save, 10, 10)
    with pytest.raises(ImageUIError, match='another canvas'):
        ui.resume_image_node(dict(receipt, canvas_id='other'), save, 10, 10)


def test_fixed_face_replacement_requires_current_card_certification(monkeypatch):
    ui, page, workspace = adapter()
    source = workspace.graph['nodes'][0]
    url = source['data']['outputs']['image']['value']['url']
    cert = dict(assetId='asset-valid', sourceUrl=url, imageDigest=SOURCE_HASH)
    source['data']['faceCertification'] = {'characterId': 'person', 'imageDigest': 'old'}
    monkeypatch.setattr(Control, 'and_', lambda self, _: self, raising=False)
    import sys
    from types import ModuleType

    readiness = []
    class CertificationButtonExpectation:
        def to_be_enabled(self, *, timeout):
            readiness.append(timeout)
            assert not any(name == '人脸认证' for name, _ in page.clicks)

    sync_api = ModuleType('playwright.sync_api')
    sync_api.expect = lambda button: CertificationButtonExpectation()
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', sync_api)
    def observe(check, operation, *, timeout):
        assert check(workspace.graph) is None
        source['data']['faceCertification'] = cert
        return check(workspace.graph)
    monkeypatch.setattr(ui, '_wait_canvas', observe)
    attempts = {}
    saved = []
    for _ in range(2):
        result = ui.ensure_face_certification('source', SOURCE_HASH, attempts, lambda: saved.append(dict(attempts)))
        assert result['faceCertification'] == cert
    assert readiness == [25_000]
    assert saved == [{'source': SOURCE_HASH}]
    assert sum(name == '人脸认证' for name, _ in page.clicks) == 1
    with pytest.raises(ImageUIError, match='bytes differ'):
        ui.ensure_face_certification('source', 'b' * 64, attempts, lambda: None)


def test_supplemental_image_finishes_on_its_own_card(tmp_path, monkeypatch):
    import hashlib
    from scripts.core import redframe_image_ui as image_ui
    from scripts.core.character_assets import requires_face_certification

    ui, _, workspace = adapter()
    photo = tmp_path / '补图.png'
    photo.write_bytes(b'supplemental image')
    sha = workspace.hash = hashlib.sha256(photo.read_bytes()).hexdigest()
    node = workspace.graph['nodes'][0]
    url = node['data']['outputs']['image']['value']['url']
    cert = dict(assetId='new-asset', sourceUrl=url, imageDigest=sha)
    monkeypatch.setattr(image_ui, '_project_face_asset', lambda project, asset, kind:
                        requires_face_certification({'category': 'CHARACTER'}, kind))
    receipt = dict(target='AST-HERO@PHOTO2', file=dict(path=photo.name, sha256=sha),
                   image_result=dict(node_id='source', output=url, status='output_observed'),
                   face_certifications={'old-card': dict(node_id='old-card', faceCertification=cert)})
    assert image_ui.image_resume_step(tmp_path, receipt) == 'certify_original_card'
    node['data']['faceCertification'] = cert
    ui.finish_asset_image(tmp_path, receipt, lambda: None, output_kind='大头照')
    assert image_ui.image_resume_step(tmp_path, receipt) == 'review_local_file'
    receipt['image_result']['output'] = url + '-stale'
    with pytest.raises(ImageUIError, match='original output changed'):
        ui.finish_asset_image(tmp_path, receipt, lambda: None, output_kind='大头照')
    assert not requires_face_certification({'category': 'CHARACTER'}, '服装')
    assert not requires_face_certification({'category': 'LOCATION'}, '环境')


def test_write_creative_certifies_from_active_image_check_before_layout(tmp_path, monkeypatch):
    from scripts.core import redframe_creative as creative

    ui, _, ws = adapter()
    source = ws.graph['nodes'][0]
    ws.graph['nodes'] = [source]
    url = source['data']['outputs']['image']['value']['url']
    source['data']['faceCertification'] = dict(assetId='asset', sourceUrl=url, imageDigest=SOURCE_HASH)
    material = dict(reference='@hero', path='hero.png', abs_path=tmp_path / 'hero.png', sha256=SOURCE_HASH)
    packet = dict(artifact_id='prompt', revision=1, prompt_path='prompt.json', prompt_sha256='abc',
                  groups=[dict(id='g', materials=[material])])
    canvas = dict(target_url=URL, target_project_id='project', canvas_title='test')
    plan = dict(canvas_file='canvas.json', drafts=[dict(references=[
        dict(key='hero', requires_face_certification=True)])])
    receipt = {creative._creative_state_key(packet): dict(assets={'hero': 'source'}, nodes={})}
    ws.page = Mock()
    events = []
    ws.on_digest = lambda: events.append('digest')
    draft_ui = Mock(workspace=ws)

    def certify(*args, **kwargs):
        assert kwargs['verified_source'] == (url, SOURCE_HASH)
        result = ui.ensure_face_certification(*args, **kwargs)
        events.append('certified')
        return result

    class LayoutReached(Exception):
        pass

    def fit(_ui):
        events.append('fit')
        raise LayoutReached

    draft_ui.ensure_face_certification.side_effect = certify
    monkeypatch.setattr(creative, 'draft_delivery_lock', lambda _: nullcontext())
    monkeypatch.setattr(creative, 'creative_packet', lambda _: (packet, canvas, {}))
    monkeypatch.setattr(creative, 'creative_creation_plan', lambda *_: plan)
    monkeypatch.setattr(creative, 'plan_bindings', lambda *_: {})
    monkeypatch.setattr(creative, 'load_draft_receipt', lambda _: receipt)
    monkeypatch.setattr(creative, 'read_draft_delivery', lambda *_: {})
    monkeypatch.setattr(creative, 'open_workspace', lambda *a, **kw: nullcontext(ws))
    monkeypatch.setattr(creative, 'RedframeVideoDraftUI', lambda *a, **kw: draft_ui)
    monkeypatch.setattr(creative, '_layout_five_zones', lambda *a, **kw: ({'source': (0, 0)}, {}))
    monkeypatch.setattr(creative, '_position', lambda *_: events.append('position'))
    monkeypatch.setattr(creative, '_fit', fit)
    with pytest.raises(LayoutReached):
        creative.write_creative(tmp_path, host_browser=None)
    assert events == ['digest', 'digest', 'certified', 'position', 'fit']


@pytest.mark.parametrize('cached', [
    ('assets/source/previous.png', SOURCE_HASH),
    ('assets/source/original.png', 'b' * 64),
    ('assets/source/original.png', 'invalid'),
    ('', SOURCE_HASH),
])
def test_face_certification_checks_bytes_when_verified_source_does_not_match(cached):
    ui, page, ws = adapter()
    ws.hash = 'c' * 64
    ws.digest_image_outputs = Mock(wraps=ws.digest_image_outputs)
    with pytest.raises(ImageUIError, match='bytes differ'):
        ui.ensure_face_certification('source', SOURCE_HASH, {}, lambda: pytest.fail('unexpected save'),
                                     verified_source=cached)
    ws.digest_image_outputs.assert_called_once_with([ws.graph['nodes'][0]], budget_ms=60_000)
    assert page.clicks == []


def test_face_digest_retries_transient_budget_before_accepting_existing_certificate():
    ui, page, ws = adapter()
    source = ws.graph['nodes'][0]
    url = source['data']['outputs']['image']['value']['url']
    cert = dict(assetId='asset', sourceUrl=url, imageDigest=SOURCE_HASH)
    source['data']['faceCertification'] = cert
    ws.digest_image_outputs = Mock(side_effect=[
        [{'status': 200, 'error': 'budget'}],
        [{'status': 200, 'sha256': SOURCE_HASH}],
    ])
    result = ui.ensure_face_certification('source', SOURCE_HASH, {}, lambda: pytest.fail('unexpected save'))
    assert result['faceCertification'] == cert
    assert [args.kwargs['budget_ms'] for args in ws.digest_image_outputs.call_args_list] == [60_000, 60_000]
    assert page.clicks == []


def test_face_digest_timeout_preserves_unknown_without_certification_click():
    ui, page, ws = adapter()
    ws.digest_image_outputs = Mock(return_value=[{'status': 200, 'error': 'budget'}])
    with pytest.raises(ImageUIError, match='source digest unavailable.*budget'):
        ui.ensure_face_certification('source', SOURCE_HASH, {}, lambda: pytest.fail('unexpected save'))
    assert ws.digest_image_outputs.call_count == 2
    assert page.clicks == []


def test_image_session_blocks_media_before_navigation_and_preserves_file_fetches():
    from contextlib import nullcontext
    from types import SimpleNamespace
    page = Page()
    routes = []
    page.route = lambda pattern, callback: routes.append(callback)
    goto = page.goto

    def navigate(*args, **kwargs):
        assert routes
        goto(*args, **kwargs)

    page.goto = navigate
    with image_browser_session(lambda **_: nullcontext(SimpleNamespace(new_page=lambda: page)),
                               project_id='project', canvas_url=URL):
        for method, kind, expected in [('GET', 'media', 'abort'), ('GET', 'fetch', 'pass'), ('PUT', 'fetch', 'pass')]:
            events = []
            req = SimpleNamespace(method=method, resource_type=kind, url=URL + '/api/workspaces/files/read')
            routes[0](SimpleNamespace(request=req, abort=lambda: events.append('abort'),
                                      continue_=lambda: events.append('pass')))
            assert events == [expected]


def test_image_readiness_requires_mounted_decoded_images_and_visible_spinner_to_clear():
    import subprocess
    from types import SimpleNamespace
    from scripts.core.redframe_draft_ui import wait_for_images_loaded

    def run_predicate(expression, *, arg, timeout):
        assert arg == ['image']
        program = """
        let images = [], spinners = [];
        const node = {dataset:{id:'image'}, querySelectorAll: s => s === 'img' ? images : spinners};
        global.document = {querySelectorAll: () => [node]};
        global.getComputedStyle = el => ({visibility:'visible'});
        const ready = """ + expression + """;
        if (ready(['image'])) process.exit(1);
        images = [{complete:false, naturalWidth:0}];
        if (ready(['image'])) process.exit(2);
        images = [{complete:true, naturalWidth:40}, {complete:true, naturalWidth:0}];
        spinners = [{getClientRects:() => [1]}];
        if (ready(['image'])) process.exit(3);
        spinners = [{getClientRects:() => []}];
        if (!ready(['image'])) process.exit(4);
        """
        subprocess.run(['node', '-e', program], check=True)

    wait_for_images_loaded(SimpleNamespace(wait_for_function=run_predicate, wait_for_timeout=lambda _: None), {'image'})
