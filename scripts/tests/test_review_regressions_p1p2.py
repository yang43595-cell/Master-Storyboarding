"""Offline recovery, graph-layout and native-slot regression cases."""
from unittest.mock import Mock

import pytest

from scripts import redframe_video_task as audit
from scripts.core import io, redframe_draft_ui as layout
from scripts.core.quality_rules import scan_segment_craft_warnings


def test_nested_generated_card_preserves_ancestors_and_avoids_root():
    video = dict(id='saved', type='remote-videoGenerationNode', parentNode='inner',
                 data={'outputs': {'video': 'generated'}}, position={'x': 4, 'y': 7})
    inner = dict(id='inner', type='canvasGroup', parentNode='outer', position={'x': 2, 'y': 3})
    outer = dict(id='outer', type='canvasGroup', position={'x': 800, 'y': -100}, dimensions={'width': 1000})
    graph = dict(nodes=[video, inner, outer, dict(id='ref', type='remote-imageNode', data={})])
    plan, _ = layout.plan_template_canvas_layout(graph, protect_generated=True)
    result = layout.apply_group_layout_to_graph(graph, plan)
    ids = [n['id'] for n in result['nodes']]
    assert ids.index('outer') < ids.index('inner') < ids.index('saved')
    assert all(row in result['nodes'] for row in [video, inner, outer])
    assert all(group['position']['x'] >= 1800 for group in plan.groups if group['id'] not in ('inner', 'outer'))
    assert layout.world_position(layout.canvas_nodes(result), 'saved') == (806, -90)
    for parent in ['absent', 'inner']:
        inner['parentNode'] = parent
        with pytest.raises(ValueError, match='缺失或循环'):
            layout.apply_group_layout_to_graph(graph, {})


def test_preview_lock_recovers_only_unpublished_atomic_writes(tmp_path):
    directory = tmp_path / io._REVISION_PREVIEW
    directory.mkdir(parents=True)
    temp = io._atomic_temp_path(directory / 'outputs.json')
    temp.write_bytes(b'{"')
    formal = directory / 'output-0'
    formal.write_bytes(b'owned')
    with pytest.raises(ValueError, match='未登记文件'), io.project_lock(tmp_path):
        pytest.fail('unexpected acquisition')
    assert temp.exists() and formal.read_bytes() == b'owned'
    formal.unlink()
    with io.project_lock(tmp_path):
        assert not directory.exists()


def test_obsolete_drafts_keep_external_consumers_and_their_inputs():
    ids = ['upstream', 'used', 'unused', 'unused-child', 'external', 'generated']
    nodes = [dict(id=n, type='remote-videoGenerationNode', data={}) for n in ids]
    nodes[-1]['data']['outputs'] = {'video': 'rendered'}
    graph = dict(nodes=nodes, edges=[dict(source=a, target=b) for a, b in
                 [('upstream', 'used'), ('used', 'external'), ('unused', 'unused-child')]])
    assert layout.removable_drafts(graph, set(ids) - {'external'}) == {'unused', 'unused-child'}


@pytest.mark.parametrize('term', ['左右分屏', '上下分屏', '双画面分屏'])
def test_split_screen_needs_positive_director_instruction(term):
    prompt = f'[分镜正文]\n{term}展示两人。'
    def warns(action):
        return any('双画面分屏' in w for w in scan_segment_craft_warnings(prompt, director_shots=[{'action': action}]))
    assert not warns('采用' + term)
    assert all(warns(prefix + term) for prefix in ['禁止', '不要', '严禁', '避免出现', '不采用', '非'])
    assert warns('不要分屏')
    assert warns('禁止将画面做成左右分屏或上下分屏')
    assert not warns('不要分屏展示街景，后半段采用' + term)


def test_native_marks_use_actual_media_identity_and_keep_explicit_tail():
    ordered = [dict(node_id='image', media_id='image'), dict(node_id='draft', media_id='clip', path='a.mp4')]
    def token(identity, n):
        return dict(type='Custom', html=f"""<span class="imageReference" data-reference-id='{identity}' data-value="{{{{ref {n}}}}}"></span>""")
    data = dict(promptModel=[[token('["draft","clip"]', 1), token('["image","image"]', 2)]])
    mapping = audit._audit_native_slots(data, ordered, audit._audit_media_labels(ordered))
    assert mapping == {2: '@图片1', 1: '@视频1'}
    expected = '参照 @图片1'
    assert audit._prompts_match('参照 {{ref 2}}', expected, native_slots=mapping)
    assert audit._prompts_match('参照 {{ref 2}} {{ref 1}}', expected, native_slots=mapping)
    assert not audit._prompts_match('参照 {{ref 1}}', expected, native_slots=mapping)
    assert not audit._prompts_match('{{ref 2}} 看 {{ref 1}}', '@视频1 看 @图片1', native_slots=mapping)
    assert not audit._prompts_match('参照 {{ref 2}} {{ref 2}}', expected, native_slots=mapping)


def test_only_delivery_inputs_require_decoding():
    images = [dict(id=n, type='remote-imageNode', data={'outputs': {'image': {'value': {'url': f'assets/{n}/i.png'}}}})
              for n in ['core', 'history']]
    graph = dict(nodes=images, edges=[dict(source='core', target='current', sourceHandle='image'),
                                     dict(source='history', target='older', sourceHandle='image')])
    assert layout.layout_image_ids(graph, {'current'}) == ({'core'}, {'history'})


def test_optional_image_timeout_and_parent_bounds(monkeypatch):
    page = Mock()
    page.get_by_role.return_value.count.return_value = 0
    def wait(_, *, arg, timeout):
        if arg == ['broken', 'ready']:
            assert timeout == 5000
            raise TimeoutError()
        if arg == ['core'] and timeout >= 90000 and fail_core:
            raise TimeoutError()
    page.wait_for_function.side_effect = wait
    page.evaluate.side_effect = lambda _, ids: [{'id': ids[0]}]
    frame = {'left': 0, 'top': 0, 'right': 50, 'bottom': 50}
    rect = {**frame, 'right': 56}
    dom = [dict(id='core', rect=rect), dict(id='group', rect=frame, isGroup=True)]
    monkeypatch.setattr(layout, '_dom_node_state', lambda *_: {'nodes': dom})
    monkeypatch.setattr(layout, '_frame_target_nodes', lambda *_: None)
    def verify():
        return layout.verify_and_capture_layout(
            page, asset_ids=['core'], draft_ids=[], required_image_ids=['core'], optional_image_ids=['broken', 'ready'],
            canvas_nodes_by_id={'core': {'parentNode': 'group'}, 'group': {'type': 'canvasGroup'}})
    fail_core = False
    report = verify()
    assert report['ok'] and report['degraded_optional_image_ids'] == ['broken'] and report['layout_warnings']
    rect['right'] = 57
    with pytest.raises(ValueError, match='core 越出父框 group'):
        verify()
    fail_core = True
    with pytest.raises(TimeoutError, match='core'):
        verify()
