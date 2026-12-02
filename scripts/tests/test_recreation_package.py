import json
import shutil
import subprocess
from copy import deepcopy

import pytest

from scripts import recreation_package as package
from scripts import redframe_draft
from scripts.core.artifacts import digest
from scripts.core.depth_reference_review import DEPTH_REFERENCE_EXCLUSION
from scripts.core.io import read_json, write_json
from scripts.core.manifest_store import MANIFEST_PATH
from scripts.core.media_types import media_tool
from scripts.core.project_kickoff import REQUEST_PATH
from scripts.core.recreation_segments import PLAN, PROMPTS, require_action_chain, require_recreation_body
from scripts.core.redframe_recreation import recreation_groups, write_recreation
from scripts.core.revision_store import CONTROL_RELATIVE, CONTROL_SCHEMA_VERSION


@pytest.fixture
def project(tmp_path):
    narrative = {'story_paragraphs': [{'paragraph_id': 'p', 'text': '来客进门。'}],
                 'dialogues': [{'dialogue_id': 'd1', 'text': '来了。', 'source_paragraph_id': 'p'},
                               {'dialogue_id': 'd2', 'text': '坐吧。', 'source_paragraph_id': 'p'}]}
    write_json(tmp_path / 'narrative.json', narrative)
    write_json(tmp_path / MANIFEST_PATH, {'artifacts': [
        dict(artifact_id='n1', logical_id='narrative.package', revision='R01', user_approved=True,
             checksum=digest(tmp_path / 'narrative.json'), status='current', path_or_url='narrative.json')]})
    write_json(tmp_path / '00_项目管理/project_state.json',
               dict(current_artifacts=['n1'], user_confirmations=[dict(scope='artifact', artifact_ids=['n1'])]))
    write_json(tmp_path / REQUEST_PATH, {'kickoff': dict(decision_ref='fixture', product={'mode': 'none'},
        creation={'workflow': 'depth-guided-recreation'}, canvas=dict(platform='redframe', model='Seedance 2.5',
        target_url='https://example.test/canvas', target_project_id='p', aspect_ratio='9:16', resolution='480p'))})
    segments = [dict(id=sid, frames=frames, mode='text', reference_frames=[], paragraph_ids=['p'],
                     dialogue_ids=dids, motion=None, appearance=[], depth_omission_reason='画面被大字遮挡',
                     causal_action_chain=[dict(action='开门', observer='来客', dialogue_ids=dids)])
                for sid, frames, dids in [('SEG-01', [0, 30], ['d1']), ('SEG-02', [30, 121], ['d2']),
                                          ('SEG-03', [121, 241], [])]]
    write_json(tmp_path / PLAN, dict(first_frame=0, end_frame=241, fps=30, product_visible_frames=[],
                                     references={}, segments=segments))
    write_json(tmp_path / 'input.json', [dict(id=s['id'], prompt='### 素材职责\n' + line)
        for s, line in zip(segments, ['门开了。“来了。”', '抬手指向座位。“坐吧。”', '来客落座。'], strict=True)])
    return tmp_path


def run(project, cmd, *args):
    return package.main([cmd, '--project', str(project), *map(str, args)])


def pack(project):
    assert run(project, 'sync-plan') == 0
    assert run(project, 'put-prompt', '--input', project / 'input.json') == 0
    assert run(project, 'build-groups') == 0
    return project / package.GROUPS


def test_pack_to_writer_preflight(project, capsys):
    assert run(project, 'outline') == 0
    assert 'depth-guided-recreation/SKILL.md' in capsys.readouterr().out
    path = pack(project)
    packet, _ = recreation_groups(project, path, for_write=True)
    first, last = packet['groups']
    assert first['id'] == 'SEG-01+02' and last['id'] == 'SEG-03'
    assert first['source_frames'] == [0, 121] and first['generate_duration_seconds'] == 5
    assert first['dialogue_ids'] == ['d1', 'd2']
    assert packet['source_prompt_sha256'] == digest(project / PROMPTS)
    capsys.readouterr()
    assert redframe_draft.write_recreation_cli(['--project', str(project), '--groups', package.GROUPS,
        '--preflight', '--rebuild-segment', 'SEG-01,SEG-02', '--rebuild-segment', 'SEG-03',
        '--use-canvas-prompt']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['rebuild_groups'] == ['SEG-01+02', 'SEG-03'] and report['canvas_observed'] is False


@pytest.mark.parametrize('fault', ['plan_hash', 'stale_narrative', 'duplicate', 'bad_body', 'omitted_depth_review'])
def test_invalid_package_preserves_previous_output(project, fault):
    path = pack(project)
    before = path.read_bytes()
    draft = read_json(project / PROMPTS)
    if fault == 'plan_hash':
        draft['plan_sha256'] = 'mismatch'
    elif fault == 'stale_narrative':
        (project / 'narrative.json').write_text('{}')
    elif fault == 'duplicate':
        draft['segments'].append(draft['segments'][0])
    elif fault == 'bad_body':
        draft['segments'][0]['prompt'] = '前言\n### 素材职责\n来了。'
    else:
        plan = read_json(project / PLAN)
        del plan['product_visible_frames']
        write_json(project / PLAN, plan)
        draft['plan_sha256'] = digest(project / PLAN)
    write_json(project / PROMPTS, draft)
    assert run(project, 'build-groups') == 2
    assert path.read_bytes() == before


def test_partial_update_reuses_only_unchanged_segment_bases(project):
    pack(project)
    plan = read_json(project / PLAN)
    plan['segments'][1]['causal_action_chain'][0]['observer'] = '主人'
    write_json(project / PLAN, plan)
    inputs = read_json(project / 'input.json')
    write_json(project / 'one.json', inputs[0])
    assert run(project, 'put-prompt', '--input', project / 'one.json') == 0
    assert [r['id'] for r in read_json(project / PROMPTS)['segments']] == ['SEG-01', 'SEG-03']
    assert run(project, 'build-groups') == 2


def test_previous_exit_invalidates_adjacent_written_segment(project):
    pack(project)
    plan = read_json(project / PLAN)
    plan['segments'][0]['exit_state'] = '来客停在门外。'
    write_json(project / PLAN, plan)
    inputs = read_json(project / 'input.json')
    write_json(project / 'one.json', inputs[0])
    assert run(project, 'put-prompt', '--input', project / 'one.json') == 0
    saved = read_json(project / PROMPTS)
    assert [row['id'] for row in saved['segments']] == ['SEG-01', 'SEG-03']
    assert saved['pending_segments'] == ['SEG-02']


def test_sync_plan_keeps_only_unchanged_segments_across_adopted_narrative_versions(project, capsys):
    narrative_path = project / 'narrative.json'
    original = read_json(narrative_path)
    original['story_paragraphs'][0]['text'] = '来客进门。\n来客（DLG-01）："来了。"\n主人（DLG-02）："坐吧。"'
    original['story_paragraphs'].append(dict(paragraph_id='r', text='主人站定。'))
    original['dialogues'][0].update(dialogue_id='DLG-01', speaker_id='guest')
    original['dialogues'][1].update(dialogue_id='DLG-02', speaker_id='host')
    write_json(narrative_path, original)
    manifest = read_json(project / MANIFEST_PATH)
    manifest['artifacts'][0]['checksum'] = digest(narrative_path)
    write_json(project / MANIFEST_PATH, manifest)
    plan = read_json(project / PLAN)
    for index, seg in enumerate(plan['segments'][:2]):
        seg['dialogue_ids'] = seg['causal_action_chain'][0]['dialogue_ids'] = [f'DLG-{index + 1:02d}']
    plan['segments'][2]['paragraph_ids'] = ['r']
    write_json(project / PLAN, plan)
    path = pack(project)
    original_group_hash = digest(path)
    old_prompt = read_json(project / PROMPTS)['segments'][0]

    revised = deepcopy(original)
    revised['dialogues'][1].update(text='先等等。', speaker_id='guest')
    revised['story_paragraphs'][0]['text'] = revised['story_paragraphs'][0]['text'].replace(
        '主人（DLG-02）："坐吧。"', '来客（DLG-02）："先等等。"')
    revised['story_paragraphs'][1]['text'] = '主人转身离开。'
    write_json(project / 'narrative-R02.json', revised)
    prior = manifest['artifacts'][0]
    prior['status'] = 'superseded'
    checksum = digest(project / 'narrative-R02.json')
    manifest['artifacts'].append({**prior, 'status': 'current', 'artifact_id': 'n2', 'revision': 'R02',
                                  'path_or_url': 'narrative-R02.json', 'checksum': checksum})
    write_json(project / MANIFEST_PATH, manifest)
    write_json(project / '00_项目管理/project_state.json', dict(current_artifacts=['n2'],
               user_confirmations=[dict(scope='artifact', artifact_ids=['n2'])]))
    capsys.readouterr()
    assert run(project, 'sync-plan') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['reused_prompt_segments'] == ['SEG-01']
    assert result['pending_prompt_segments'] == ['SEG-02', 'SEG-03']
    saved = read_json(project / PROMPTS)
    assert saved['narrative_id'] == 'n2' and saved['narrative_sha256'] == checksum
    preserved, = saved['segments']
    assert preserved['prompt'] == old_prompt['prompt']
    assert preserved['segment_sha256'] != old_prompt['segment_sha256']
    assert saved['pending_segments'] == result['pending_prompt_segments']
    assert saved['pending_previous_prompts']['SEG-02']['narrative_id'] == 'n1'
    assert '坐吧。' in saved['pending_previous_prompts']['SEG-02']['prompt']
    assert run(project, 'build-groups') == 2
    assert digest(path) == original_group_hash


def test_formal_assembly_and_writer_respect_active_change_scope(project, capsys):
    path = pack(project)
    old_hash = digest(path)
    control = {'schema_version': CONTROL_SCHEMA_VERSION, 'history': [], 'active_change': {
        'change_id': 'CH-01', 'status': 'awaiting_review', 'frozen_logical_ids': ['narrative.package']}}
    write_json(project / CONTROL_RELATIVE, control)

    assert run(project, 'build-groups') == 2
    assert '冻结分支' in capsys.readouterr().err
    assert digest(path) == old_hash
    with pytest.raises(ValueError, match='冻结分支'):
        write_recreation(project, path, host_browser=lambda: pytest.fail('应该在打开画布前拦截'))
    control['active_change']['frozen_logical_ids'] = ['unrelated.package']
    write_json(project / CONTROL_RELATIVE, control)
    assert run(project, 'build-groups') == 0


@pytest.mark.skipif(not all(shutil.which(media_tool(tool)) for tool in ('ffmpeg', 'ffprobe')), reason='需要 FFmpeg 工具链')
def test_formal_assembly_probes_actual_depth_subclip(project, capsys):
    clip = project / 'depth.mp4'

    def video(frames):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=s=24x24:r=30',
                        '-frames:v', str(frames), '-c:v', 'libx264', str(clip)], check=True)

    video(120)
    plan = read_json(project / PLAN)
    plan['references']['深度'] = dict(path=clip.name, sha256=digest(clip), role='depth',
                                     source_start_frame=121, frame_count=120)
    plan['segments'][2].update(mode='depth', motion='深度', reference_frames=[0, 120])
    write_json(project / PLAN, plan)
    prompts = read_json(project / 'input.json')
    prompts[2]['prompt'] += '\n@深度 负责坐下动作。' + DEPTH_REFERENCE_EXCLUSION
    write_json(project / 'input.json', prompts)
    path = pack(project)
    original = digest(path)
    video(240)
    assert run(project, 'sync-plan') == 0
    assert run(project, 'put-prompt', '--input', project / 'input.json') == 0
    assert run(project, 'build-groups') == 2
    error = capsys.readouterr().err
    assert '实际深度片为 240 帧' in error and 'prepare_depth_clips.py --segment-id SEG-03' in error
    assert digest(path) == original


def test_put_prompt_rejects_reversed_ids_and_duplicate_inputs_atomically(project):
    pack(project)
    path = project / PROMPTS
    before = path.read_bytes()
    row = read_json(project / 'input.json')[0]
    write_json(project / 'two.json', [row, row])
    assert run(project, 'put-prompt', '--input', project / 'two.json') == 2
    plan = read_json(project / PLAN)
    for seg, did in zip(plan['segments'], ['d2', 'd1']):
        seg['dialogue_ids'] = seg['causal_action_chain'][0]['dialogue_ids'] = [did]
    write_json(project / PLAN, plan)
    assert run(project, 'put-prompt', '--input', project / 'input.json') == 2
    assert path.read_bytes() == before


def test_product_action_and_observer_must_bind_real_operation_and_lines():
    seg = dict(id='a', mode='product', motion='刷涂', appearance=['演员膜态'], dialogue_ids=['D'],
               target_product_action='用刷子蘸取后刷涂', face_application=True, face_state_ref='演员膜态',
               causal_action_chain=[dict(action='拿起喷瓶', observer='女主', dialogue_ids=['D'])])
    plan = {'product_pack': {'operations': ['刷涂']}}
    require_action_chain(seg, plan)
    for field, value in [('face_state_ref', '真人照片'), ('motion', '原片喷瓶'), ('target_product_action', '')]:
        with pytest.raises(ValueError):
            require_action_chain({**seg, field: value}, plan)
    for field, value in [('observer', '  '), ('action', None), ('dialogue_ids', ['other'])]:
        invalid = deepcopy(seg)
        invalid['causal_action_chain'][0][field] = value
        with pytest.raises(ValueError):
            require_action_chain(invalid, plan)


def test_body_validates_distinct_utterances_and_reference_order_prefixes():
    lines = {'a': '来来', 'b': '来'}
    require_recreation_body('S', '### 素材职责\n@场景图 @场景 来来 来', ['场景', '场景图'], list(lines), lines)
    for body in ['@场景图 @场景 来来', '@场景图 @冒名 来来 来', '@场景图 来来 来', '@场景图 @场景 来来 来 AST-AA']:
        with pytest.raises(ValueError):
            require_recreation_body('S', '### 素材职责\n' + body, ['场景', '场景图'], list(lines), lines)


def test_bound_group_revision_preserves_receipt_source_and_accepts_explicit_new_path(project):
    from scripts.core.draft_delivery import DELIVERY_RECEIPT

    path = pack(project)
    before = digest(path)
    write_json(project / DELIVERY_RECEIPT, {'recreation': dict(group_path=package.GROUPS, group_sha256=before)})
    inputs = read_json(project / 'input.json')
    inputs[2]['prompt'] += '坐定后再转过身。'
    write_json(project / 'input.json', inputs)
    assert run(project, 'put-prompt', '--input', project / 'input.json') == 0
    assert run(project, 'build-groups') == 2
    assert digest(path) == before
    assert run(project, 'build-groups', '--output', '06_视频/R02.json') == 0
    assert digest(project / '06_视频/R02.json') != before


def test_source_structure_cannot_be_bypassed_by_updating_packet_hash(project):
    path = pack(project)
    source = read_json(project / PROMPTS)
    source['segments'].pop()
    write_json(project / PROMPTS, source)
    packet = read_json(path)
    packet['source_prompt_sha256'] = digest(project / PROMPTS)
    write_json(path, packet)
    with pytest.raises(ValueError, match='完整覆盖'):
        recreation_groups(project, path)


def test_redframe_sync_accepts_old_draft_for_inventory_only(project):
    path = pack(project)
    plan = read_json(project / PLAN)
    del plan['segments'][0]['causal_action_chain']
    write_json(project / PLAN, plan)
    draft = read_json(project / PROMPTS)
    draft['plan_sha256'] = digest(project / PLAN)
    draft['segments'][0]['prompt'] = '门开了。“来了。”'
    write_json(project / PROMPTS, draft)
    packet = read_json(path)
    packet.update(plan_sha256=digest(project / PLAN), source_prompt_sha256=digest(project / PROMPTS))
    write_json(path, packet)
    recreation_groups(project, path, inventory_only=True)
    with pytest.raises(ValueError, match='素材职责'):
        recreation_groups(project, path, for_write=True)


def test_sync_plan_validates_confirmed_asset_bytes_and_publishes_project_relative_path(project, monkeypatch):
    path = project / 'confirmed.png'
    path.write_bytes(b'fixture')
    plan = read_json(project / PLAN)
    plan['references'] = {'门': dict(asset_id='AST', output_id='door', role='appearance', path='old', sha256='old')}
    write_json(project / PLAN, plan)
    def resolve(root, bindings):
        assert root == project and bindings == ['AST@door']
        return {'AST@door': dict(path=path, sha256=expected_hash)}
    monkeypatch.setattr(package, 'resolve_final_images', resolve)
    before = (project / PLAN).read_bytes()
    expected_hash = 'wrong'
    assert run(project, 'sync-plan') == 2 and (project / PLAN).read_bytes() == before
    expected_hash = digest(path)
    assert run(project, 'sync-plan') == 0
    ref = read_json(project / PLAN)['references']['门']
    assert (ref['path'], ref['sha256']) == (path.name, expected_hash)


def test_alias_with_longer_unknown_slot_number_is_rejected():
    with pytest.raises(ValueError, match='引用'):
        require_recreation_body('S', '### 素材职责\n@图12', ['图1'], [], {})
