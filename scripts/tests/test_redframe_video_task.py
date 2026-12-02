from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from scripts import redframe_video_task as cli
from scripts.core.io import read_json, sha256_json, write_json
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
