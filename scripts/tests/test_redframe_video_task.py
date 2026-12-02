from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

from scripts import redframe_video_task as cli
from scripts.core.draft_delivery import DELIVERY_RECEIPT
from scripts.core.io import read_json, sha256_json, write_json
from scripts.core.manifest_store import MANIFEST_PATH, digest
from scripts.core.redframe_workspace import DEFAULT_CANVAS_FILE, REDFRAME_ORIGIN, RedframeWorkspace


@pytest.mark.parametrize('source,output,phase', [('job', 'good', 'output_observed'),
                                                ('other', 'good', 'submission_unknown'),
                                                ('job', 'other', 'submission_unknown')])
def test_completed_task_requires_node_output_and_draft_source_identity(source, output, phase):
    ws = RedframeWorkspace(None, 'project')
    data = {'draft': {'sourceTaskId': source, 'path': 'assets/node/good.mp4'},
            'outputs': {'video': {'value': {'url': 'assets/node/' + output + '.mp4'}}}}
    ws.read_canvas = lambda **_: {'nodes': [{'id': 'node', 'type': 'remote-videoGenerationNode', 'data': data}]}
    assert ws.read_video_submission({'node_id': 'node', 'task_id': 'job'}, include_result=True)['phase'] == phase


def test_submit_persists_click_intent_and_recovers_without_reclick(tmp_path, monkeypatch):
    args = SimpleNamespace(project=tmp_path, node_id='node', action='inspect', authorization_ref='fixture',
                           wait_seconds=0)
    data = {'prompt': 'word', 'promptModel': [[{'type': 'Text', 'text': 'word'}]], 'outputs': {}}
    graph = {'nodes': [{'id': 'node', 'type': 'remote-videoGenerationNode', 'data': data}], 'edges': []}
    ws = RedframeWorkspace(None, 'project')
    ws.read_canvas = lambda **_: graph
    url = f'{REDFRAME_ORIGIN}/#/workspace?canvasId=one'
    canvas = dict(platform='redframe', target_url=url, target_project_id='project')
    monkeypatch.setattr(cli, 'load_kickoff', lambda _: {'canvas': canvas})
    monkeypatch.setattr(cli, 'open_workspace', lambda *_: nullcontext(ws))
    monkeypatch.setattr(cli, 'require_production', lambda _: None)
    clicks = []

    def interrupted(*_, **kwargs):
        assert list(tmp_path.rglob('单节点生成/*.json'))
        clicks.append(kwargs)
        raise RuntimeError('connection lost')

    ui = SimpleNamespace(assert_target=lambda: None, _click=interrupted, timeout=1000, _unique=lambda *_: None)
    monkeypatch.setattr(cli, 'RedframeVideoDraftUI', lambda *_, **__: ui)
    button = SimpleNamespace(click=lambda **kwargs: None)
    monkeypatch.setattr(cli, '_editor_node', lambda *_: SimpleNamespace(get_by_role=lambda *_, **__: button))
    inspected = cli.run(args, None)
    assert inspected['canvas_file'] == DEFAULT_CANVAS_FILE
    args.action, args.review_sha256 = 'submit', 'wrong'
    with pytest.raises(ValueError, match='发生变化'):
        cli.run(args, None)
    assert not clicks
    args.review_sha256 = inspected['review_sha256']
    with pytest.raises(RuntimeError, match='connection lost'):
        cli.run(args, None)
    directory = tmp_path / '06_视频/单节点生成'
    receipt, = directory.glob('*.json')
    record = read_json(receipt)
    target = dict(target_url=url, target_project_id='project', node_id='node')
    assert receipt.stem == sha256_json({**target, 'canvas_file': DEFAULT_CANVAS_FILE})
    assert cli.run(args, None)['phase'] == 'submission_unknown'
    assert len(clicks) == 1

    # A pre-migration default-canvas receipt must block another click as well.
    receipt.unlink()
    record.pop('canvas_file')
    write_json(directory / (sha256_json(target) + '.json'), record)
    assert cli.run(args, None)['phase'] == 'submission_unknown'
    assert len(clicks) == 1

    canvas['canvas_file'] = '画布2.json'
    monkeypatch.setattr(cli, 'open_workspace', lambda *_, **__: nullcontext(ws))
    with pytest.raises(RuntimeError, match='connection lost'):
        cli.run(args, None)
    assert len(clicks) == 2
    assert (directory / (sha256_json({**target, 'canvas_file': '画布2.json'}) + '.json')).is_file()


@pytest.mark.parametrize(('created', 'history', 'expected'), [
    (1762387201000, {}, 'output_observed'),
    (1762387199000, {}, 'submission_unknown'),
    (1762387201000, {'other': {'sourceTaskId': 'another-job'}}, 'submission_unknown'),
])
def test_fast_completion_before_first_poll_needs_unambiguous_dated_original_output(created, history, expected):
    ws = RedframeWorkspace(None, 'project')
    output = 'assets/node/film.mp4'
    data = dict(draft={'sourceTaskId': 'job', 'path': output, 'createdAt': created}, draftHistory=history,
                outputs={'video': {'value': {'url': output}}})
    ws.read_canvas = lambda **_: {'nodes': [{'id': 'node', 'type': 'remote-videoGenerationNode', 'data': data}]}
    receipt = {'node_id': 'node', 'review_sha256': 'a' * 64, 'previous_task_id': None,
               'click_intent_at': '2025-11-06T00:00:00Z'}
    assert ws.read_video_submission(receipt, include_result=True)['phase'] == expected


def test_wrong_task_hint_never_pins_it_to_unknown_click_receipt():
    record = {'phase': 'submission_unknown'}
    ws = SimpleNamespace(read_budget=1000, read_video_submission=lambda *_, **__: {
        'task_id': 'observed-job', 'phase': 'task_observed'})
    with pytest.raises(ValueError, match='指定任务 ID 不符'):
        cli.poll(ws, record, 0, lambda: pytest.fail('incorrect receipt saved'), expected_task='other-job')
    assert record == {'phase': 'submission_unknown'}


@pytest.mark.parametrize(('adopted', 'actual', 'matches'), [
    ('近景：看向 @图片1 手背。 确认留膜。', ' 近景：看向 {{ref 1}} 手背。\n 确认留膜。 {{ref 2}} {{ref 3}} ', True),
    ('依次参照 @图片1 和 @图片2', '依次参照 {{ref 1}} 和 {{ref 2}} {{ref 3}}', True),
    ('依次参照 @图片1 和 @图片2', '依次参照 {{ref 2}} 和 {{ref 1}} {{ref 3}}', False),
])
def test_audit_canvas_compares_registered_variant_and_reads_outputs(tmp_path, monkeypatch, capsys,
                                                                   adopted, actual, matches):
    target = {'target_url': f'{REDFRAME_ORIGIN}/#/workspace?canvasId=variant',
              'target_project_id': 'project', 'canvas_file': '画布2.json'}
    monkeypatch.setattr(cli, 'load_kickoff', lambda _: {'canvas': {**target, 'platform': 'redframe'}})
    current_path = tmp_path / '06_视频/VID-R07.json'
    write_json(current_path, {'generation_segments': [
        {'segment_id': 'SEG-01', 'prompt': adopted, 'materials': [{'kind': 'image'}] * 3 if adopted.startswith('依次') else []},
        {'segment_id': 'SEG-02', 'prompt': '中景：推门入室。'},
    ]})
    source = {'artifact_id': 'VID-R07', 'revision': 'R07', 'sha256': digest(current_path)}
    old = {'artifact_id': 'VID-R06', 'revision': 'R06', 'sha256': 'a' * 64}
    write_json(tmp_path / MANIFEST_PATH, {'artifacts': [
        {'status': 'current', 'logical_id': 'video.prompt', 'artifact_id': 'VID-R07', 'revision': 'R07',
         'checksum': source['sha256'], 'path_or_url': '06_视频/VID-R07.json'},
        {'status': 'superseded', 'logical_id': 'video.prompt', 'artifact_id': 'VID-R06'},
    ]})
    readbacks = {
        'R07': [
            ('current', 'SEG-01', adopted + (' @图片3' if adopted.startswith('依次') else '')),
            ('overwritten', 'SEG-02', '中景：推门入室。'),
        ],
        'R06': [('historical', 'SEG-02', '旧版：留在走廊。')],
    }
    receipts = {}
    for version, rows in readbacks.items():
        directory = f'06_视频/草稿回读/{version}'
        drafts = []
        for node_id, segment, prompt in rows:
            binding = {**target, 'source': source if version == 'R07' else old, 'segment_id': segment}
            receipts[sha256_json(binding)] = {'binding': binding, 'node_id': node_id,
                                             'phase': 'readback_complete', 'readback_path': directory}
            drafts.append({'node_id': node_id, 'source_segment_id': segment, 'prompt': prompt})
        frozen = {**target, 'revision': version, 'source_artifacts': [source if version == 'R07' else old],
                  'drafts': drafts}
        observed = {**target, 'revision': version, 'phase': 'after_refresh', 'drafts': drafts}
        write_json(tmp_path / directory / 'frozen.json', frozen)
        write_json(tmp_path / directory / 'observed.json', observed)
        write_json(tmp_path / directory / 'formal_readback.json',
                   {'ok': True, 'native_refresh_binding': 'selected_fields_match',
                    'frozen_sha256': sha256_json(frozen), 'observed_sha256': sha256_json(observed)})
    external = {**target, 'canvas_file': DEFAULT_CANVAS_FILE, 'source': source, 'segment_id': 'SEG-02'}
    receipts[sha256_json(external)] = {'binding': external, 'node_id': 'untracked', 'phase': 'node_observed'}
    write_json(tmp_path / DELIVERY_RECEIPT, {'draft_receipts': receipts})

    def video(node_id, prompt, **data):
        return {'id': node_id, 'type': 'remote-videoGenerationNode',
                'data': {'label': node_id, 'prompt': prompt, **data}}

    graph = {'nodes': [
        video('current', actual),
        video('overwritten', '旧版：留在走廊。', videoTask={'id': 'running', 'startedAt': 400},
              draft={'sourceTaskId': 'done', 'createdAt': 300, 'path': 'assets/overwritten/out.mp4'},
              outputs={'video': {'value': {'url': 'assets/overwritten/out.mp4'}}}),
        video('historical', '旧版：留在走廊。', draftHistory={'assets/historical/old.mp4': {'taskId': 'old'}}),
        video('untracked', '其他内容', videoTask={'id': 'pending'}),
        {'id': 'image', 'type': 'remote-imageGenerationNode'},
    ]}

    def workspace(browser, url, project_id, **kw):
        assert (browser, url, project_id, kw) == (sentinel, target['target_url'], 'project',
                                                 {'canvas_file': target['canvas_file']})
        return nullcontext(SimpleNamespace(read_canvas=lambda: graph))

    sentinel = object()
    monkeypatch.setattr(cli, 'open_workspace', workspace)
    before = {path: path.read_bytes() for path in tmp_path.rglob('*.json')}
    assert cli.main(['audit-canvas', '--project', str(tmp_path)], task_browser=sentinel) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['current_artifact'] == source
    rows = {row['node_id']: row for row in report['nodes']}
    assert list(rows) == ['current', 'overwritten', 'historical', 'untracked']
    assert rows['current']['label'] == 'current'
    assert [(row['matches_current_artifact'], row['matches_delivery_receipt'], row['stale_overwrite_detected'])
            for row in rows.values()] == [(matches, matches, not matches), (False, False, True),
                                         (False, True, False), (False, None, False)]
    assert [(row['has_video_output'], row['taskId'], row['output_path']) for row in rows.values()] == [
        (False, None, None), (True, 'running', 'assets/overwritten/out.mp4'),
        (True, 'old', 'assets/historical/old.mp4'), (False, 'pending', None),
    ]
    assert rows['overwritten']['output_task_id'] == 'done'
    assert {path: path.read_bytes() for path in tmp_path.rglob('*.json')} == before
