import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
import json
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from scripts.core.redframe_workspace import NativeTag, REDFRAME_ORIGIN, RedframeWorkspace, RedframeWorkspaceError, _WORKSPACE_REQUESTS


class PageReplies:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    def evaluate(self, _script, params):
        self.calls.append(params)
        return next(self.replies)


def native_node(node_id, filenames):
    return {'id': node_id, 'data': {'localReferences': {'in': [
        {'source': node_id, 'sourceHandle': f'ref-{i}', 'dataType': 'IMAGE',
         'value': {'url': f'assets/{node_id}/{filename}'}}
        for i, filename in enumerate(filenames)
    ]}}}


@pytest.mark.parametrize('editable', ['true', '', 'plaintext-only'])
def test_editable_native_reference_markup_is_rejected(editable):
    with pytest.raises(ValueError, match='原生提示词引用格式'):
        NativeTag(f'<span class="imageReference" data-reference-id="[]" data-value="x" contenteditable="{editable}"></span>')


@pytest.mark.parametrize(('task', 'known_task_id', 'phase', 'reason'), [
    ({'id': 'new-task', 'startedAt': 1762387201000, 'input': {'prompt': 'fixture'}}, None,
     'task_observed', None),
    ({'id': 'old-task', 'startedAt': 1762387201000}, None, 'submission_unknown', 'task_not_new'),
    ({'id': 'new-task', 'startedAt': 1762387199999}, None, 'submission_unknown', 'task_not_new'),
    ({'id': 'new-task'}, None, 'submission_unknown', 'task_not_new'),
    ({'id': 'new-task'}, 'new-task', 'task_observed', None),
    ({'id': 'other-task'}, 'new-task', 'submission_unknown', 'task_id_mismatch'),
    (None, None, 'submission_unknown', 'task_missing'),
])
def test_video_submission_resumes_original_workspace_node(task, known_task_id, phase, reason):
    nodes = [{'id': 'other-node', 'type': 'remote-videoGenerationNode',
              'data': {'videoTask': {'id': 'new-task', 'startedAt': 1762387201000}}},
             {'id': 'target-node', 'type': 'remote-videoGenerationNode',
              'data': {'videoTask': task, 'outputs': {'video': {'value': {'url': 'old-result.mp4'}}}}}]
    page = PageReplies({'results': [{'status': 200, 'error': None,
        'graph': {'toonflowCanvas': True, 'nodes': nodes, 'edges': []}}]})
    receipt = {'node_id': 'target-node', 'previous_task_id': 'old-task',
               'click_intent_at': '2025-11-06T00:00:00+00:00', 'task_id': known_task_id}
    result = RedframeWorkspace(page, 'project').read_video_submission(receipt)
    expected = {'node_id': 'target-node', 'phase': phase}
    expected.update({'reason': reason} if reason else {'task_id': 'new-task'})
    assert result == expected
    assert [call['operation'] for call in page.calls] == ['canvas']


def test_video_submission_without_known_id_or_before_click_baseline_remains_unknown():
    page = PageReplies()
    result = RedframeWorkspace(page, 'project').read_video_submission({'node_id': 'target-node'})
    assert result == {'node_id': 'target-node', 'phase': 'submission_unknown',
                      'reason': 'missing_submission_baseline'}
    assert not page.calls


def test_image_wait_requires_a_saved_body_native_references_and_fresh_result(monkeypatch):
    monkeypatch.setattr('scripts.core.redframe_workspace.time.sleep', lambda _delay: None)
    expected = {'model': 'seedream-fixture', 'size': '1K', 'ratio': '3:4', 'count': 1}
    sha = 'a' * 64
    native = native_node('image-node', ['head.png'])
    handle = quote(json.dumps(['image-node', 'ref-0']))
    chip = {'type': 'Custom', 'html': (
        f'<span class="imageReference" data-reference-id="{handle}" data-value="{{{{ref 1}}}}"></span>')}
    native['type'] = 'remote-imageGenerationNode'
    old = 'assets/image-node/old.png'
    new = 'assets/image-node/new.png'
    native['data'].update(expected, prompt='正面大头照 {{ref 1}}',
                          promptModel=[[{'type': 'Write', 'text': '正面大头照'}, chip]])

    def canvas(**data):
        node = {**native, 'data': {**native['data'], **data}}
        return {'results': [{'status': 200, 'error': None,
                             'graph': {'toonflowCanvas': True, 'nodes': [node], 'edges': []}}]}

    def output(path):
        return {'image': {'value': {'url': path}}}

    with pytest.raises(ValueError, match='尚未保存'):
        workspace = RedframeWorkspace(PageReplies(canvas(promptModel=[[chip]])), 'project')
        workspace.wait_for_image_request('image-node', '正面大头照', [sha], expected, timeout=0)
    with pytest.raises(ValueError, match='原件或顺序不符'):
        workspace = RedframeWorkspace(PageReplies(canvas(),
            {'results': [{'status': 200, 'error': None, 'sha256': 'b' * 64}]}), 'project')
        workspace.wait_for_image_request('image-node', '正面大头照', [sha], expected, timeout=0)

    page = PageReplies(canvas(prompt='{{ref 1}}'), canvas(outputs=output(old)),
                       {'results': [{'status': 200, 'error': None, 'sha256': sha}]},
                       canvas(outputs=output(old)), canvas(outputs=output(new)))
    workspace = RedframeWorkspace(page, 'project')
    previous = workspace.wait_for_image_request('image-node', '正面大头照', [sha], expected)
    assert previous == old
    assert workspace.wait_for_image_result('image-node', previous) == new


def test_attachment_reads_retry_only_transient_slots_and_preserve_order(monkeypatch):
    monkeypatch.setattr('scripts.core.redframe_workspace.time.sleep', lambda _delay: None)
    first_hash, retry_hash = 'a' * 64, 'b' * 64
    page = PageReplies(
        {'results': [{'status': 200, 'error': None, 'bytes': 42, 'sha256': first_hash},
                     {'status': 503, 'error': 'http'},
                     {'status': 200, 'error': 'timeout', 'phase': 'body'},
                     {'status': 403, 'error': 'http'}]},
        {'results': [{'status': 200, 'error': None, 'bytes': 43, 'sha256': retry_hash},
                     {'status': 200, 'error': None, 'bytes': 44, 'sha256': retry_hash}]},
    )
    workspace = RedframeWorkspace(page, 'newProjectExample')
    nodes = [native_node('first', ['start.png', '第二张.png']), native_node('second', ['stall.png', 'end.png'])]
    results = workspace.digest_slots(nodes)

    assert [s['sha256'] for s in results['first']] == [first_hash, retry_hash]
    assert [a['status'] for a in results['first'][1]['attempts']] == [503, 200]
    assert results['second'][0]['sha256'] == retry_hash
    assert results['second'][0]['attempts'][0]['phase'] == 'body'
    assert results['second'][1]['status'] == 403
    assert 'sha256' not in results['second'][1]
    assert [s['media_id'] for s in results['first']] == ['ref-0', 'ref-1']
    assert all(call['origin'] == REDFRAME_ORIGIN for call in page.calls)
    assert all(call['directory'] == '/app/data/workspaces/newProjectExample' for call in page.calls)
    assert page.calls[1]['payload']['slots'] == [
        {'path': 'assets/first/第二张.png', 'family': 'image'},
        {'path': 'assets/second/stall.png', 'family': 'image'},
    ]


def test_streaming_attachments_use_idle_timeout_and_fixed_batch_deadline():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js needed for an isolated JavaScript fetch simulation')
    harness = r"""
const {readFileSync} = require('node:fs');
globalThis.crypto = require('node:crypto').webcrypto;
const {script, origin} = JSON.parse(readFileSync(0, 'utf8'));
globalThis.location = {origin};
const run = eval('(' + script + ')');
const slot = (name) => ({path: `assets/draft/${name}.png`, family: 'image'});
globalThis.fetch = async (url, {signal}) => {
  const stalled = new URL(url, origin).searchParams.get('path').endsWith('/stall.png');
  const stream = new ReadableStream({start(controller) {
    let timer;
    signal.addEventListener('abort', () => {
      clearInterval(timer);
      controller.error(new DOMException('Aborted', 'AbortError'));
    }, {once: true});
    controller.enqueue(new Uint8Array([0]));
    if (stalled) return;
    let chunk = 1;
    timer = setInterval(() => {
      controller.enqueue(new Uint8Array([chunk++]));
      if (chunk === 6) {
        clearInterval(timer);
        controller.close();
      }
    }, 60);
  }});
  return new Response(stream, {status: 200, headers: {'content-type': 'image/png'}});
};
const params = {origin, directory: '/app/data/workspaces/project', operation: 'attachments', timeout: 200};
(async () => {
  const normal = await run({...params, budget: 1600, payload: {slots: [slot('progress'), slot('stall')]}});
  const short = await run({...params, budget: 260, payload: {slots: [slot('progress')]}});
  process.stdout.write(JSON.stringify([normal.results, short.results[0]]));
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
    result = subprocess.run([node, '-e', harness], input=json.dumps({'script': _WORKSPACE_REQUESTS,
        'origin': REDFRAME_ORIGIN}), text=True, capture_output=True, check=True, timeout=8)
    (progress, stalled), deadline = json.loads(result.stdout)
    assert progress['elapsed_ms'] > 200
    assert progress['sha256'] == hashlib.sha256(bytes(range(6))).hexdigest()
    assert progress['bytes'] == 6
    assert (stalled['status'], stalled['error'], stalled['phase']) == (200, 'timeout', 'body')
    assert (deadline['error'], deadline['phase']) == ('budget', 'body')
    assert 'sha256' not in stalled and 'sha256' not in deadline


@pytest.mark.parametrize('path', ('../first.png', 'assets/first/../first.png', 'assets/other/first.png',
                                  'https://other.invalid/first.png', 'assets/first/file.png?source=other'))
def test_attachment_requires_native_slot_path_in_its_own_node(path):
    node = native_node('first', ['head.png'])
    node['data']['localReferences']['in'][0]['value']['url'] = path
    page = PageReplies()
    with pytest.raises(ValueError, match='invalid native attachment identity'):
        RedframeWorkspace(page, 'project').digest_slots([node])
    assert page.calls == []


@pytest.mark.parametrize(('timeout', 'read_budget', 'write_budget'), [
    (1000, 8000, 30000), (4000, 8000, 32000), (1000, 60000, 60000),
])
def test_canvas_write_failure_is_not_replayed(timeout, read_budget, write_budget):
    canvas = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    page = PageReplies({'results': [{'status': 503, 'error': 'http', 'phase': 'write',
                                     'before_write': {'status': 200, 'error': None, 'phase': 'before_write'}}]})
    with pytest.raises(RedframeWorkspaceError, match='canvas save failed at write') as error:
        RedframeWorkspace(page, 'project', request_timeout_ms=timeout,
                          read_budget_ms=read_budget).write_canvas(canvas, canvas)
    assert error.value.status == 503
    assert [call['operation'] for call in page.calls] == ['write']
    assert page.calls[0]['timeout'] == page.calls[0]['budget'] == write_budget
    assert page.calls[0]['payload'] == {'path': '画布1.json', 'expected': canvas, 'graph': canvas}


@pytest.mark.parametrize('change', ['remove', 'replace', 'clear-history', 'copy'])
def test_canvas_write_preserves_existing_video_generation_records(change):
    old = {'id': 'old-video', 'type': 'remote-videoGenerationNode', 'data': {
        'draftHistory': {'assets/old-video/video.mp4': {'taskId': 'provider-task'}},
        'outputs': {},
    }}
    canvas = {'toonflowCanvas': True, 'nodes': [old], 'edges': []}
    modified = deepcopy(canvas)
    target = modified['nodes'][0]
    if change == 'remove':
        modified['nodes'] = []
    elif change == 'replace':
        target['type'] = 'remote-videoNode'
    elif change == 'clear-history':
        target['data']['draftHistory'] = {}
    else:
        modified['nodes'].append(dict(target, id='copied-video'))

    page = PageReplies()
    with pytest.raises(ValueError, match='生成记录'):
        RedframeWorkspace(page, 'project').write_canvas(canvas, modified)
    assert page.calls == []


def test_canvas_write_renames_and_moves_generated_video_without_changing_history():
    old = {'id': 'old-video', 'type': 'remote-videoGenerationNode', 'position': {'x': 0, 'y': 0},
           'data': {'label': 'V01', 'outputs': {'video': {'value': {'url': 'assets/old-video/video.mp4'}}}}}
    canvas = {'toonflowCanvas': True, 'nodes': [old], 'edges': []}
    modified = deepcopy(canvas)
    modified['nodes'][0]['position']['x'] = 200
    modified['nodes'][0]['data']['label'] = 'V01 历史'
    page = PageReplies({'results': [{'status': 200, 'error': None, 'phase': 'write'}]})
    RedframeWorkspace(page, 'project').write_canvas(canvas, modified)
    assert page.calls[0]['payload']['graph'] == modified


def test_canvas_read_requires_persisted_graph_and_exact_origin():
    page = PageReplies({'results': [{'status': 200, 'error': None, 'graph': {'message': 'login'}}]},
                       {'error': 'wrong_origin'})
    workspace = RedframeWorkspace(page, 'project')
    with pytest.raises(RedframeWorkspaceError, match='invalid_canvas'):
        workspace.read_canvas()
    with pytest.raises(RedframeWorkspaceError, match='wrong_origin'):
        workspace.read_canvas()


@pytest.mark.parametrize(('budget_ms', 'expected_budget'), [(None, 30_000), (60_000, 60_000)])
def test_image_source_card_download_uses_native_output_path_and_bounded_transport(budget_ms, expected_budget):
    page = PageReplies({'results': [{'status': 200, 'error': None, 'bytes': 42, 'sha256': 'a' * 64}]})
    source = {'id': 'source', 'type': 'remote-imageNode',
              'data': {'outputs': {'image': {'value': {'url': 'assets/source/original.png'}}}}}
    result, = RedframeWorkspace(page, 'project').digest_image_outputs([source], budget_ms=budget_ms)
    assert page.calls[0]['budget'] == expected_budget
    assert (result['node_id'], result['path'], result['sha256']) == ('source', 'assets/source/original.png', 'a' * 64)
    assert page.calls[0]['payload'] == {'slots': [{'path': 'assets/source/original.png', 'family': 'image'}]}


def test_video_source_card_download_uses_native_output_path_and_bounded_transport():
    page = PageReplies({'results': [{'status': 200, 'error': None, 'bytes': 84, 'sha256': 'b' * 64}]})
    source = {'id': 'vid-src', 'type': 'remote-videoNode',
              'data': {'outputs': {'video': {'value': {'url': 'assets/vid-src/action.mp4'}}}}}
    result, = RedframeWorkspace(page, 'project').digest_video_outputs([source])
    assert (result['node_id'], result['path'], result['sha256']) == ('vid-src', 'assets/vid-src/action.mp4', 'b' * 64)
    assert page.calls[0]['payload'] == {'slots': [{'path': 'assets/vid-src/action.mp4', 'family': 'video'}]}


def test_image_source_card_cannot_download_another_nodes_file():
    page = PageReplies()
    source = {'id': 'source', 'type': 'remote-imageNode',
              'data': {'outputs': {'image': {'value': {'url': 'assets/other/original.png'}}}}}
    with pytest.raises(ValueError, match='no native output'):
        RedframeWorkspace(page, 'project').digest_image_outputs([source])
    assert page.calls == []


def test_canvas_read_can_use_remaining_outer_budget():
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    page = PageReplies({'results': [{'status': 200, 'error': None, 'graph': graph}]})
    assert RedframeWorkspace(page, 'project').read_canvas(budget_ms=1500) == graph
    assert page.calls[0]['budget'] == 1500


def test_local_draft_patch_preserves_cards_and_concurrent_unrelated_edits(monkeypatch):
    draft = {"id": "draft", "type": "remote-videoGenerationNode", "data": {"prompt": "old"}}
    card = {"id": "card", "data": {"label": "产品参考"}}
    baseline = {"nodes": [draft, card], "edges": [], "toonflowCanvas": True}
    current = deepcopy(baseline)
    current["nodes"].append({"id": "another", "data": {"label": "另一个执行者的新卡"}})
    workspace = RedframeWorkspace(None, "project")
    monkeypatch.setattr(workspace, "read_canvas", lambda: current)
    saves = []
    monkeypatch.setattr(workspace, "write_canvas", lambda old, new: saves.append(deepcopy(new)))

    def apply():
        return workspace.save_draft_changes(baseline, {"draft": draft}, {"draft": {"prompt": "new"}},
                                            protected_ids=["card"], staged_edges=[])

    assert apply()["nodes"][1:] == current["nodes"][1:]
    assert saves[0]["nodes"][0]["data"]["prompt"] == "new"
    current["edges"].append({"id": "e", "source": "another", "target": "draft"})
    with pytest.raises(ValueError, match="连线"):
        apply()
    current["edges"].clear()
    current["nodes"].pop(1)
    with pytest.raises(ValueError, match="素材卡"):
        apply()
    assert len(saves) == 1


def test_write_conflict_keeps_phase_and_never_retries_stale_graph():
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    page = PageReplies({'results': [{'status': 409, 'error': 'http', 'phase': 'write'}]})
    with pytest.raises(RedframeWorkspaceError, match='409.*原节点') as exc:
        RedframeWorkspace(page, 'project').write_canvas(graph, graph)
    assert exc.value.status == 409 and exc.value.phase == 'write'
    assert len(page.calls) == 1


def test_custom_canvas_file_used_for_both_read_and_write():
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    page = PageReplies({'results': [{'status': 200, 'error': None, 'graph': graph}]},
                       {'results': [{'status': 200, 'error': None, 'phase': 'write'}]})
    workspace = RedframeWorkspace(page, 'project', canvas_file='画布2.json')
    workspace.write_canvas(workspace.read_canvas(), graph)
    assert [call['payload']['path'] for call in page.calls] == ['画布2.json', '画布2.json']


@pytest.mark.parametrize('metadata', [
    {'canvases': [{'canvasId': 'one', 'fileName': '画布1.json'},
                  {'canvasId': 'two', 'fileName': '画布2.json'}]},
    {'canvases': []},
    {'activeFile': {'canvasId': 'one', 'canvasFile': '画布1.json'}},
    {'activeFile': '画布1.json'},
])
def test_workspace_stops_before_put_on_canvas_id_file_mismatch(metadata):
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    page = PageReplies({'results': [{'status': 200, 'error': None, 'graph': graph, 'workspace': metadata}]})
    workspace = RedframeWorkspace(page, 'project', canvas_file='画布2.json',
                                  target_url=f'{REDFRAME_ORIGIN}/#/workspace?canvasId=one')
    with pytest.raises(ValueError, match='子画布映射不符'):
        workspace.write_canvas(graph, graph)
    assert [call['operation'] for call in page.calls] == ['canvas']


def test_bound_workspace_reads_and_saves_exact_canvas_file():
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    metadata = {'canvasFileMap': {'one': '画布1.json', 'two': '画布2.json'}}
    page = PageReplies({'results': [{'status': 200, 'error': None, 'graph': graph, 'workspace': metadata}]},
                       {'results': [{'status': 200, 'error': None, 'phase': 'write'}]})
    workspace = RedframeWorkspace(page, 'project', canvas_file='画布2.json',
                                  target_url=f'{REDFRAME_ORIGIN}/#/workspace?canvasId=two')
    workspace.write_canvas(graph, graph)
    assert page.calls[1]['payload']['expectedWorkspace'] == metadata
    assert {call['payload']['pageCanvasId'] for call in page.calls} == {'two'}


def test_workspace_transport_checks_mapping_again_before_put():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js needed for an isolated JavaScript fetch simulation')
    harness = """
const assert = require('node:assert/strict');
const {script, origin} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const run = eval('(' + script + ')');
const graph = {toonflowCanvas:true, nodes:[], edges:[]};
globalThis.location = {origin, hash:'#/workspace?canvasId=two'};
let file = '画布1.json';
const calls = [];
globalThis.fetch = async (url, options) => {
  calls.push(options.method || 'GET');
  return options.method === 'PUT' ? new Response(null, {status:200})
    : Response.json({graph, workspace:{activeFile:file}, trace:'changes-per-request'});
};
const args = {origin, directory:'/app/data/workspaces/project', operation:'write', timeout:1000, budget:2000,
  payload:{path:'画布2.json', pageCanvasId:'two', mappingFields:['activeFile'],
    expected:graph, graph, expectedWorkspace:{workspace:{activeFile:'画布2.json'}}}};
(async () => {
  const changed = await run(args);
  assert.equal(changed.results[0].error, 'canvas_changed');
  assert.deepEqual(calls, ['GET']);
  file = '画布2.json';
  const saved = await run(args);
  assert.equal(saved.results[0].error, null);
  assert.deepEqual(calls, ['GET', 'GET', 'PUT']);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, '-e', harness], input=json.dumps({'script': _WORKSPACE_REQUESTS, 'origin': REDFRAME_ORIGIN}),
                   text=True, check=True, timeout=10)


def test_native_canvas_write_lock_is_shared_by_workspaces(tmp_path, monkeypatch):
    monkeypatch.setattr('scripts.core.redframe_workspace.Path.home', lambda: tmp_path)
    graph = {'toonflowCanvas': True, 'nodes': [], 'edges': []}
    entered, release, waiting, same_entered = Event(), Event(), Event(), Event()

    class BlockedPage:
        def evaluate(self, *_):
            entered.set()
            assert release.wait(3)
            return {'results': [{'status': 200, 'error': None}]}

    class SecondPage:
        def evaluate(self, *_):
            same_entered.set()
            return {'results': [{'status': 200, 'error': None}]}

    first = RedframeWorkspace(BlockedPage(), 'project')
    second = RedframeWorkspace(SecondPage(), 'project')
    other = RedframeWorkspace(PageReplies({'results': [{'status': 200, 'error': None}]}),
                              'project', canvas_file='画布2.json')

    def concurrent_write():
        waiting.set()
        second.write_canvas(graph, graph)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_write = pool.submit(first.write_canvas, graph, graph)
        try:
            assert entered.wait(3)
            second_write = pool.submit(concurrent_write)
            assert waiting.wait(3)
            assert not same_entered.wait(0.15)
            other.write_canvas(graph, graph)
            assert not same_entered.is_set()
        finally:
            release.set()
        first_write.result(timeout=3)
        second_write.result(timeout=3)


def test_decoded_scene_image_rows_have_clearance(tmp_path):
    from PIL import Image
    from scripts.core import redframe_creative as creative

    path = tmp_path / "scene.png"
    Image.new("RGB", (3, 4)).save(path)
    hints = creative._image_card_sizes({"scene": {"abs_path": path}}, {"scene": "first"})
    assert hints["first"][1] == 412.0

    ids = ["first", "second", "third"]
    graph = {"nodes": [{"id": nid, "type": "remote-imageNode"} for nid in ids]}
    positions, _ = creative._layout_five_zones(
        graph, char_ids=[], scene_ids=ids, prop_image_ids=[], action_video_ids=[],
        storyboard_ids=[], draft_ids=[],
    )
    x1, y1 = positions["first"]
    x2, y2 = positions["third"]
    assert x1 == x2
    assert y2 - y1 == 460.0
    assert y2 - (y1 + 401.6) > 40.0


@pytest.mark.parametrize(("key", "mat"), [
    ("AST-LOC-01", {}),
    ("BG-01", {"role": "scene_background"}),
    ("BG-02", {"roles": ["scene_background"]}),
])
def test_scene_assets_use_scene_bucket_and_title(key, mat):
    from scripts.core import redframe_creative as creative

    assert creative._asset_bucket(key, mat) == "scene"
    assert creative._card_display_name(key, mat) == f"场景·{key}"


def test_layout_decodes_in_batches_before_fit_and_captures(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from scripts.core import redframe_draft_ui as ui

    events = []
    page = Mock()
    def button(_, *, name, exact):
        btn = Mock()
        btn.count.return_value = int(name != "关闭对话")
        btn.click.side_effect = lambda: events.append(name)
        return btn
    page.get_by_role.side_effect = button
    monkeypatch.setattr(ui, "_frame_target_nodes", lambda _, ids: events.append(("frame", ids)))
    monkeypatch.setattr(ui, "wait_for_images_loaded", lambda _, ids: events.append(("wait", ids)))
    def dom_state(_, ids):
        return {"nodes": [{"id": nid, "rect": {"left": i*2, "right": i*2+1, "top": 0, "bottom": 1}}
                          for i, nid in enumerate(sorted(ids))]}
    monkeypatch.setattr(ui, "_dom_node_state", dom_state)
    active = {f"img{i:02}" for i in range(25)}
    assets, drafts = active | {"historical"}, {"draft"}
    report = ui.verify_and_capture_layout(page, asset_ids=assets, image_ids=active, draft_ids=drafts, capture_dir=tmp_path)
    expected = ["切换抓手/移动工具"]
    for i in range(0, 25, 12):
        batch = set(sorted(active)[i:i+12])
        expected.extend([("frame", batch), ("wait", batch)])
    assert events == [*expected, "适应视图", ("frame", assets), ("wait", active), ("frame", drafts)]
    assert len(report["screenshots"]) == page.screenshot.call_count == 3


def test_image_timeout_reports_pending_card_details():
    from unittest.mock import Mock
    from scripts.core.redframe_draft_ui import wait_for_images_loaded
    page = Mock()
    page.wait_for_function.side_effect = TimeoutError("timeout")
    page.evaluate.return_value = [{"id": "img01", "scale": 0.08, "imgCount": 1, "naturalWidths": [0]}]
    with pytest.raises(TimeoutError, match=r"img01.*scale.*imgCount.*naturalWidths"):
        wait_for_images_loaded(page, ["img01"])


def test_structured_checkpoint_can_resume_without_formal_screenshots(tmp_path):
    from pathlib import Path
    from scripts.core.redframe_creative import _checkpoint_structured_readback
    from scripts.core.draft_delivery import _binding, load_draft_receipt, read_draft_delivery
    from scripts.core.io import read_json, sha256_json
    source = {"artifact_id": "VID-05", "revision": "R05", "checksum": "a"*64}
    canvas = {"target_url": "https://example.org/", "target_project_id": "fixture"}
    rows = [{"node_id": f"node-{i}", "source_segment_id": f"SEG-{i:02}"} for i in range(1, 20)]
    frozen = {"drafts": rows}
    observed = {"phase": "after_refresh", "drafts": rows, "frozen_sha256": sha256_json(frozen)}
    directory = Path("06_视频/草稿回读/test")
    state = {"nodes": {r["source_segment_id"]: r["node_id"] for r in rows}}
    receipt = {"creative_R05_aaaaaaaa": state, "draft_receipts": {}}
    bindings = {segment: _binding(canvas, source, segment) for segment in state["nodes"]}
    _checkpoint_structured_readback(tmp_path, directory, receipt, state, bindings, frozen, observed)
    saved = load_draft_receipt(tmp_path)
    assert len(saved["draft_receipts"]) == 19
    assert all(r["structured_readback_verified"] for r in saved["draft_receipts"].values())
    assert read_json(tmp_path / directory / "frozen.json") == frozen
    assert read_json(tmp_path / directory / "observed.json") == observed
    assert not (tmp_path / directory / "formal_readback.json").exists()
    status = read_draft_delivery(tmp_path, canvas, source, list(state["nodes"]))
    assert len(status) == 19 and all(r["status"] == "resume" for r in status.values())


class RoutingPage:
    def __init__(self):
        self.handlers = []
        self.get_by_role = Mock()
        self.set_viewport_size = Mock()

    def route(self, pattern, handler):
        assert pattern == '**/*'
        self.handlers.append(handler)

    def unroute(self, pattern, handler):
        assert pattern == '**/*'
        self.handlers.remove(handler)

    def request(self, kind='image', url=REDFRAME_ORIGIN + '/canvas.png', method='GET'):
        handlers = iter(reversed(self.handlers))
        result = []
        route = SimpleNamespace(request=SimpleNamespace(resource_type=kind, url=url, method=method),
                                abort=lambda: result.append('abort'), continue_=lambda: result.append('load'))

        def fallback():
            handler = next(handlers, None)
            if handler is None:
                route.continue_()
            else:
                handler(route)

        route.fallback = fallback
        fallback()
        outcome, = result
        return outcome


def test_suspend_dom_image_preloads_restores_previous_routes_on_error():
    from scripts.core.redframe_workspace import block_media_preloads, suspend_dom_image_preloads

    page = RoutingPage()
    block_media_preloads(page)
    original = page.handlers.copy()
    with pytest.raises(RuntimeError, match='interrupted'):
        with suspend_dom_image_preloads(page):
            assert page.request() == page.request(url='https://cdn.example/other') == 'abort'
            assert page.request('fetch') == page.request(method='POST') == 'load'
            assert page.request(url='blob:https://example/id') == page.request(url='data:image/png,abc') == 'load'
            assert page.request('media') == 'abort'
            raise RuntimeError('interrupted')
    assert page.handlers == original
    assert page.request() == 'load'


def test_write_creative_restores_images_and_reloads_before_capture(tmp_path, monkeypatch):
    from scripts.core import redframe_creative as creative

    page = RoutingPage()
    events = []

    def observe(event):
        events.append((event, page.request()))

    page.goto = lambda *a, **kw: observe('navigate')
    page.reload = lambda *, wait_until, **kw: observe(wait_until)
    host = lambda **kw: nullcontext(SimpleNamespace(new_page=lambda: page))
    canvas = dict(target_url=REDFRAME_ORIGIN + '/#/workspace?canvasId=c', target_project_id='p', canvas_title='c')
    group = dict(id='g', materials=[], node_name='draft')
    packet = dict(groups=[group], revision=1, artifact_id='a', prompt_path='p', prompt_sha256='abc')
    plan = dict(canvas_file='画布1.json', mode='creative', drafts=[dict(references=[])])
    graph = dict(nodes=[], edges=[])

    def create_draft(ui, state, field, key, *args, **kwargs):
        observe('create')
        graph['nodes'].append(dict(id='draft', type='remote-videoGenerationNode', data={}))
        state[field][key] = 'draft'
        return 'draft'

    monkeypatch.setattr(creative, 'draft_delivery_lock', lambda _: nullcontext())
    monkeypatch.setattr(creative, 'creative_packet', lambda _: (packet, canvas, dict(revision=1)))
    monkeypatch.setattr(creative, 'creative_creation_plan', lambda *_: plan)
    monkeypatch.setattr(creative, 'plan_bindings', lambda *_: {})
    monkeypatch.setattr(creative, 'load_draft_receipt', lambda _: {})
    monkeypatch.setattr(creative, 'read_draft_delivery', lambda *_: {})
    monkeypatch.setattr(creative, 'RedframeVideoDraftUI', lambda *a, **kw: Mock(page=page, assert_target=Mock()))
    monkeypatch.setattr(RedframeWorkspace, 'read_canvas', lambda self: graph)
    monkeypatch.setattr(RedframeWorkspace, 'write_canvas', lambda *_: observe('write'))
    monkeypatch.setattr(creative, '_reuse_or_create', create_draft)
    monkeypatch.setattr(creative, '_position', lambda *_: None)
    monkeypatch.setattr(creative, '_configure_creative', lambda *_: None)
    monkeypatch.setattr(creative, '_digest_slots_batched', lambda *_: {'draft': []})
    monkeypatch.setattr(creative, '_collect', lambda *_, **kw: (None, [], [], None))
    monkeypatch.setattr(creative, '_freeze_creative_row', lambda *_: dict(node_id='draft'))
    monkeypatch.setattr(creative, '_serialize_creative', lambda *_: ('prompt', []))
    monkeypatch.setattr(creative, '_observed_creative_row', lambda *_, **kw: {})
    monkeypatch.setattr(creative, 'compare_creative_readback', lambda *_: dict(ok=True))
    monkeypatch.setattr(creative, '_checkpoint_structured_readback', lambda *_: observe('readback'))

    class CaptureReached(Exception):
        pass

    def capture(current_page, **kw):
        assert current_page is page
        observe('capture')
        raise CaptureReached

    monkeypatch.setattr(creative, 'verify_and_capture_layout', capture)
    with pytest.raises(CaptureReached):
        creative.write_creative(tmp_path, host_browser=host)
    assert events[0] == ('navigate', 'abort')
    assert ('write', 'abort') in events
    assert all(result == 'abort' for _, result in events[:-2])
    assert events[-3:] == [('readback', 'abort'), ('domcontentloaded', 'load'), ('capture', 'load')]


def test_seven_group_template_builds_native_canvas_groups_and_variant_prunes_empty_video_group():
    from scripts.core.project_variant import prune_canvas_for_variant
    from scripts.core.redframe_draft_ui import apply_group_layout_to_graph, plan_template_canvas_layout

    raw_graph = {
        "toonflowCanvas": True,
        "nodes": [
            {"id": "ref1", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "01_男一_脸部对标"}},
            {"id": "ref2", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "03_女二_穿搭对标"}},
            {"id": "tpl_h", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "大头照_通用灰模_3x4_R01"}},
            {"id": "tpl_o", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "服装三视图_通用灰模_4x3_R02"}},
            {"id": "f1_h", "type": "remote-imageGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "AST-02_女一_大头照"}},
            {"id": "f1_o", "type": "remote-imageGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "AST-02_女一_服装三视图_R03"}},
            {"id": "c1", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "dfc33b65c2_人物1×4.png"}},
            {"id": "s1", "type": "remote-imageGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "AST-05_集团前厅长廊_16x9", "ratio": "16:9"}},
            {"id": "p1", "type": "remote-imageGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "AST-07_浅燕麦色羊绒披肩"}},
            {"id": "m1", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "手持透明碗_面膜"}},
            {"id": "v1", "type": "remote-videoNode", "position": {"x": 0, "y": 0}, "data": {"label": "动作·ACTION-07"}},
            {"id": "sb1", "type": "remote-imageNode", "position": {"x": 0, "y": 0}, "data": {"label": "分镜·SUP-AXIS-01"}},
            {"id": "seg1", "type": "remote-videoGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "R08｜SEG-01｜开场", "ratio": "9:16"}},
            {"id": "seg2", "type": "remote-videoGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "R08｜SEG-02｜展开", "ratio": "9:16"}},
            {"id": "old_seg", "type": "remote-videoGenerationNode", "position": {"x": 0, "y": 0}, "data": {"label": "R05｜SEG-01｜旧稿", "ratio": "9:16"}},
        ],
        "edges": [],
    }
    plan, managed = plan_template_canvas_layout(
        raw_graph,
        char_ids=["c1"],
        scene_ids=["s1"],
        prop_image_ids=["m1"],
        action_video_ids=["v1"],
        storyboard_ids=["sb1"],
        draft_ids=["seg1", "seg2"],
    )
    group_ids = [g["id"] for g in plan.groups]
    assert group_ids == [
        "group-01-references",
        "group-02-templates",
        "group-03-char-parts",
        "group-04-characters",
        "group-05-scenes",
        "group-06-props-storyboards",
        "group-07-video-drafts",
        "group-08-history",
    ]
    gmap = {g["id"]: g for g in plan.groups}
    # Video drafts box sits right-aligned ABOVE Box 6 (props/storyboards)
    g6, g7 = gmap["group-06-props-storyboards"], gmap["group-07-video-drafts"]
    assert round(g7["position"]["x"] + g7["dimensions"]["width"], 1) == round(g6["position"]["x"] + g6["dimensions"]["width"], 1)
    assert g7["position"]["y"] + g7["dimensions"]["height"] <= g6["position"]["y"] - 150.0
    # Paired character parts sit on the same row: [head, outfit]
    assert plan.relative_positions["f1_h"][1] == plan.relative_positions["f1_o"][1] == 56.0
    assert plan.relative_positions["f1_h"][0] < plan.relative_positions["f1_o"][0]
    assert "old_seg" not in managed and plan.parent_by_node["old_seg"] == "group-08-history"

    applied = apply_group_layout_to_graph(raw_graph, plan)
    # Parent canvasGroup nodes must precede all child card nodes for VueFlow
    types = [n["type"] for n in applied["nodes"]]
    assert types[:8] == ["canvasGroup"] * 8
    assert "canvasGroup" not in types[8:]
    by_id = {n["id"]: n for n in applied["nodes"]}
    assert by_id["c1"]["parentNode"] == "group-04-characters"
    assert by_id["c1"]["position"] == {"x": 28.0, "y": 56.0}
    assert by_id["c1"]["expandParent"] is False

    pruned, _ = prune_canvas_for_variant(applied)
    pruned_ids = {n["id"] for n in pruned["nodes"]}
    assert "group-07-video-drafts" not in pruned_ids
    assert "group-08-history" not in pruned_ids
    assert {"group-01-references", "group-02-templates", "group-03-char-parts", "group-04-characters", "group-05-scenes", "group-06-props-storyboards"} <= pruned_ids

