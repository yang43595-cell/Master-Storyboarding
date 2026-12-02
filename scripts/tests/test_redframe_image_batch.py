"""Exercise the CLI and receipt files using a single in-memory canvas."""
import base64
import json
import subprocess
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from scripts import redframe_image_revision as cli
from scripts.core.io import read_json, sha256_file, write_json
from scripts.core.redframe_draft_ui import _read_images


def test_recreation_image_reads_are_bounded():
    ui = Mock(assert_target=Mock())
    ui.workspace.digest_image_outputs.side_effect = lambda ids: [
        dict(node_id=i, sha256=str(i)) for i in ids]
    assert _read_images(ui, list(range(31))) == {i: str(i) for i in range(31)}
    assert [len(c.args[0]) for c in ui.workspace.digest_image_outputs.call_args_list] == [12, 12, 7]


@pytest.fixture
def canvas(tmp_path, monkeypatch):
    kickoff = dict(canvas=dict(platform='redframe', target_url='https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=c1',
                               target_project_id='p1', canvas_title='进行中/分镜/无产品'),
                   image_generation=dict(provider='redframe', model='Seedream 5.0 Pro',
                                         scope='required_assets_and_supplements'))
    monkeypatch.setattr(cli, 'load_kickoff', lambda _: kickoff)
    monkeypatch.setattr(cli, 'viewport_empty_point', lambda *_, **kw: [550, 480])
    monkeypatch.setattr(cli, 'new_card_point', lambda *_: [550, 480])
    monkeypatch.setattr(cli, 'configure', lambda *_: None)
    out = BytesIO()
    Image.new('RGB', (4, 8)).save(out, format='PNG')
    data = out.getvalue()
    source = tmp_path / 'board.png'
    source.write_bytes(data)
    nodes, events = [], []
    ui = Mock(assert_target=Mock())
    ui.workspace = SimpleNamespace(directory='p1', read_canvas=lambda: {'nodes': nodes},
                                   digest_image_outputs=lambda batch: [dict(node_id=n['id'], status=200,
                                       sha256=sha256_file(source)) for n in batch])
    ui.write_prompt.side_effect = lambda node, parts: parts[0]
    ui.ensure_canvas_title.side_effect = lambda s: s
    ui.page.evaluate.side_effect = lambda *_: base64.b64encode(data).decode()
    ui.page.reload.side_effect = lambda **_: events.append('refresh')
    def add(ident, kind, ready):
        output = {'image': {'value': {'url': f'assets/{ident}/real.png'}}} if ready else {}
        nodes.append(dict(id=ident, type=kind, data=dict(outputs=output)))
        return ident
    def upload(*args):
        events.append('upload')
        return add('source', 'remote-imageNode', True)
    ui.upload_source.side_effect = upload
    def new(receipt, save, *args):
        ident = add(receipt['target'], 'remote-imageGenerationNode', False)
        receipt['node_id'] = ident
        save(receipt)
        return ident
    ui.resume_image_node.side_effect = new
    def submit(ident, *, receipt, save_receipt, settings, sources, prompt):
        events.append('submit:' + ident)
        receipt['image_submission'] = dict(node_id=ident, canvas_id='c1', project_id='p1', settings=settings,
                                           sources=sources, prompt=prompt)
        save_receipt(receipt)
        node = next(n for n in nodes if n['id'] == ident)
        node['data']['outputs'] = {'image': {'value': {'url': f'assets/{ident}/real.png'}}}
    ui.submit_once.side_effect = submit
    ui.finish_asset_image.side_effect = lambda project, receipt, save, **kw: receipt['image_result']
    def certify(ident, sha, attempts, save, *, expected_url):
        cert = dict(assetId='native', imageDigest=sha, sourceUrl=expected_url)
        next(n for n in nodes if n['id'] == ident)['data']['faceCertification'] = cert
        return dict(node_id=ident, faceCertification=cert)
    ui.ensure_face_certification.side_effect = certify

    @contextmanager
    def session(*args, **kwargs):
        events.append('session')
        yield ui
    monkeypatch.setattr(cli, 'image_browser_session', session)
    return ui, events, source, kickoff


def test_batch_all_submitted_before_refresh_and_individual_receipts_resume(tmp_path, canvas):
    ui, events, source, _ = canvas
    rows = [dict(target='SUP-' + str(i), output_path=f'{i}.png', receipt=f'{i}.json') for i in range(3)]
    rows[0]['requires_face_certification'] = True
    write_json(tmp_path / 'one.json', dict(prompt='拼板', source_files=[source.name], targets=rows[:2]))
    alias = tmp_path / 'copy.png'
    alias.write_bytes(source.read_bytes())
    write_json(tmp_path / 'two.json', dict(prompt='空间', source_files=[alias.name], **rows[2]))
    args = ['batch-create', '--project', str(tmp_path), '--requests', 'one.json', 'two.json']
    assert cli.main(args)['ok'] and not events
    assert cli.main(args + ['--apply'], host_browser=True)['ok']
    assert events == ['session', 'upload', 'submit:SUP-0', 'submit:SUP-1', 'submit:SUP-2', 'refresh']
    for i, row in enumerate(rows):
        receipt = read_json(tmp_path / row['receipt'])
        assert receipt['canvas_verified_phase'] == 'after_refresh'
        assert receipt['image_submission']['sources'] == {'source': sha256_file(source)}
        assert receipt['file'] == dict(sha256=sha256_file(source), dimensions=[4, 8], path=f'{i}.png')
        assert receipt['request_sha256'] == sha256_file(tmp_path / ('two.json' if i == 2 else 'one.json'))
        assert cli.image_resume_step(tmp_path, receipt) == 'review_local_file'
    assert ui.ensure_face_certification.call_count == 1
    assert cli.main(args + ['--apply'], host_browser=True)['ok']
    single = cli.main(['create', '--project', str(tmp_path), '--request', 'two.json', '--receipt', 'alt.json',
                       '--apply'], host_browser=True)
    assert single['receipt'] == str(tmp_path / '2.json')
    assert events.count('session') == 1


def test_failed_result_leaves_other_file_and_retries_without_click(tmp_path, canvas):
    ui, events, _, _ = canvas
    rows = [dict(target=name, output_path=name+'.png', receipt=name+'.json') for name in ['good', 'bad']]
    write_json(tmp_path / 'job.json', dict(targets=rows, prompt='图'))
    args = ['batch-create', '--project', str(tmp_path), '--requests', 'job.json', '--apply']
    def finish(_, receipt, save, **kwargs):
        if receipt['target'] == 'bad':
            raise ValueError('download failed')
        return receipt['image_result']
    ui.finish_asset_image.side_effect = finish
    result = cli.main(args, host_browser=True)
    assert not result['ok'] and result['items'][1]['error'] == 'download failed'
    assert (tmp_path / 'good.png').is_file() and read_json(tmp_path/'bad.json')['image_submission']
    ui.finish_asset_image.side_effect = lambda _, receipt, save, **kw: receipt['image_result']
    assert cli.main(args, host_browser=True)['ok'] and (tmp_path / 'bad.png').is_file()
    assert events.count('submit:bad') == events.count('submit:good') == 1


def test_upload_sources_reuses_native_bytes_and_keeps_certification(tmp_path, canvas):
    ui, events, source, kickoff = canvas
    del kickoff['image_generation']
    write_json(tmp_path / 'cards.json', dict(targets=[
        dict(target='board', output_path=source.name, requires_face_certification=True, receipt='board.json'),
        dict(target='space', output_path=source.name, receipt='space.json')]))
    args = ['upload-sources', '--project', str(tmp_path), '--requests', 'cards.json', '--apply']
    assert cli.main(args, host_browser=True)['ok']
    for target in ('board', 'space'):
        receipt = read_json(tmp_path / (target + '.json'))
        assert receipt['mode'] == 'upload-sources' and receipt['node_id'] == 'source'
        assert receipt['file']['sha256'] == sha256_file(source)
        assert 'image_submission' not in receipt
    assert read_json(tmp_path/'board.json')['face_certifications']['source']['faceCertification']['assetId'] == 'native'
    assert cli.main(args, host_browser=True)['ok']
    assert events == ['session', 'upload', 'refresh', 'session', 'refresh']
    ui.submit_once.assert_not_called()


def test_colliding_output_paths_rejected_before_session(tmp_path, canvas):
    write_json(tmp_path/'request.json', dict(targets=['A', 'B'], prompt='图', output_path='same.png'))
    with pytest.raises(ValueError, match='output_path'):
        cli.main(['batch-create', '--project', str(tmp_path), '--requests', 'request.json', '--apply'])
    assert not canvas[1]


def test_poll_batch_times_out_only_pending_card(tmp_path, canvas, monkeypatch):
    ui, _, _, _ = canvas
    original = ui.submit_once.side_effect
    def submit(node, **kwargs):
        original(node, **kwargs)
        if node == 'pending':
            ui.workspace.read_canvas()['nodes'][-1]['data']['outputs'] = {}
    ui.submit_once.side_effect = submit
    ticks = iter([0, 181])
    monkeypatch.setattr(cli, 'time', SimpleNamespace(monotonic=lambda: next(ticks)))
    write_json(tmp_path/'jobs.json', dict(prompt='图', targets=['pending', 'ready'],
                                         output_paths={'pending': 'a.png', 'ready': 'b.png'}))
    result = cli.main(['batch-create', '--project', str(tmp_path), '--requests', 'jobs.json', '--apply'],
                      host_browser=True)
    assert not result['ok'] and 'pending' in result['items'][0]['error']
    assert result['items'][1]['file']['path'] == 'b.png'
    assert ui.submit_once.call_count == 2


def test_scan_reserves_finished_size_for_an_empty_generation_card():
    def evaluate(script, args):
        # Half zoom, a pending card at (80,80), and a DOM box only 40px wide.
        fixture = """
        const innerWidth=1000, innerHeight=800;
        class DOMMatrix { constructor() { this.a=0.5; } }
        const getComputedStyle=()=>({transform:'matrix(0.5,0,0,0.5,0,0)'});
        const card={getBoundingClientRect:()=>({left:80,top:80,right:120,bottom:120}),
                    classList:{contains:key=>key==='vue-flow__node-remote-imageGenerationNode'}};
        const document={querySelector:()=>({}),querySelectorAll:()=>[card],
                        elementFromPoint:()=>({classList:{contains:()=>true}})};
        """
        code = fixture + 'console.log(JSON.stringify((' + script + ')(' + json.dumps(args) + ')));'
        return json.loads(subprocess.check_output(['node', '-e', code], text=True))
    page = SimpleNamespace(viewport_size=dict(width=1000, height=800), evaluate=evaluate)
    x, y = cli._scan_empty_point(SimpleNamespace(page=page))
    assert x >= 80 + 540/2 or y >= 80 + 480/2


def test_batch_claims_only_verified_interrupted_targets(tmp_path, canvas):
    ui, events, _, _ = canvas
    rows = [dict(target=t, target_id=key, asset_id=asset, output_path=f'{t}.png')
            for t, key, asset in [('left', 'T1', 'A1'), ('right', 'T2', 'A2')]]
    write_json(tmp_path / 'job.json', dict(request_id='REQ', targets=rows, prompt='图'))
    args = ['batch-create', '--project', str(tmp_path), '--requests', 'job.json', '--apply']
    nodes = ui.workspace.read_canvas()['nodes']

    def interrupt(receipt, save, *_):
        receipt['previous_node_ids'] = [node['id'] for node in nodes]
        save(receipt)
        nodes.append(dict(id=receipt['target'], type='remote-imageGenerationNode', data={}))
        raise RuntimeError('crash before node_id checkpoint')

    ui.resume_image_node.side_effect = interrupt
    assert not cli.main(args, host_browser=True)['ok']
    ui.find_new_nodes.side_effect = lambda before, generation: [n for n in nodes if n['id'] not in before]
    ui.resume_image_node.side_effect = lambda receipt, *_: receipt['node_id']
    nodes[0]['data']['prompt'] = '其他用户'
    invalid = cli.main(args + ['--recover-node', 'T1=left', '--recover-node', 'REQ:A2=missing'], host_browser=True)
    assert not invalid['ok'] and all('error' in item for item in invalid['items'])
    assert not ui.submit_once.called
    nodes[0]['data'].clear()
    with pytest.raises(ValueError, match='唯一'):
        cli.main(args + ['--recover-node', 'REQ:T1=left', '--recover-node', 'A2=left'], host_browser=True)
    result = cli.main(args + ['--recover-node', 'T1=left', '--recover-node', 'REQ:A2=right'], host_browser=True)
    assert result['ok'] and [read_json(Path(item['receipt']))['node_id'] for item in result['items']] == ['left', 'right']
    assert [e for e in events if e.startswith('submit:')] == ['submit:left', 'submit:right']
