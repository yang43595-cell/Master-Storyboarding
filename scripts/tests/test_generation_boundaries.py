"""Synthetic declarations only; no real model capability or project approval."""
import copy
import hashlib
import json
import re

import pytest

from scripts.core.generation_boundaries import (
    main, validate_delivery_cutpoints, validate_delivery_parameters, validate_director_body, validate_generation_boundaries,
)
from scripts.core.project_kickoff import REQUEST_PATH
from scripts.core.quality_evidence import required_visuals, validate_required_visuals, validate_scene_source_mapping


def director_body_sample(shot_id):
    action = '她松开右手，银钥匙落到桌上。'
    reaction = '她低头看向钥匙。'
    movement = '镜头固定。'
    cut = '钥匙落桌响起时切到她的近景。'
    shot = dict(shot_id=shot_id, take={'process': action + reaction},
                camera={'movement': movement}, cut={'trigger': cut})
    coverage = dict(shot_id=shot_id,
                    action=dict(field='take.process', quote=action, prompt_quote=action),
                    reaction=dict(field='take.process', quote=reaction, prompt_quote=reaction),
                    movement=dict(field='camera.movement', quote=movement, prompt_quote=movement),
                    cut=dict(field='cut.trigger', quote=cut, prompt_quote=cut))
    return shot, movement + action + reaction + cut, coverage


@pytest.mark.parametrize(('mutation', 'expected'), [
    (None, None),
    ('generic', '独立泛词'),
    ('omit_reaction', 'V01/S1 reaction.*未出现在实际提交正文'),
    ('reaction_after_cut', 'V01/S1 reaction.*正文顺序与出镜切点冲突'),
    ('omit_coverage', 'V01.*director_coverage'),
    ('pending_movement', 'V01/S1 movement.*退回导演'),
    ('blocked', 'V01 尚有导演或制作缺口'),
])
def test_author_cli_checks_director_decisions_in_actual_body(tmp_path, capsys, mutation, expected):
    shot, body, coverage = director_body_sample('S1')
    row = dict(segment_id='V01', source_shot_ids=['S1'], prompt=body, director_coverage=[coverage])
    if mutation == 'generic':
        row['prompt'] = '动作自然，画质真实。'
    elif mutation == 'omit_reaction':
        row['prompt'] = body.replace(coverage['reaction']['prompt_quote'], '')
    elif mutation == 'reaction_after_cut':
        reaction = coverage['reaction']['prompt_quote']
        row['prompt'] = body.replace(reaction, '') + reaction
    elif mutation == 'omit_coverage':
        row.pop('director_coverage')
    elif mutation == 'pending_movement':
        shot['camera']['movement'] = coverage['movement']['quote'] = '运镜待定'
    elif mutation == 'blocked':
        row['blockers'] = ['导演未定拍摄侧']
    (tmp_path / 'director.json').write_text(json.dumps({'schema_version': '4.0',
        'scenes': [{'scene_id': 'SCENE', 'shots': [shot]}]}))
    (tmp_path / 'prompt.json').write_text(json.dumps({'generation_segments': [row]}))
    result = main(['--project', str(tmp_path), '--prompt', 'prompt.json', '--storyboard', 'director.json'])
    report = json.loads(capsys.readouterr().out)
    if expected:
        assert result == 1 and re.search(expected, report['error'])
    else:
        assert result == 0 and report['director_body_shots_checked'] == 1


@pytest.mark.parametrize(('field', 'cut', 'body_end', 'valid'), [
    ('exit', '她低头看向钥匙后切走。', '她低头看向钥匙后切走。', True),
    ('exit', '切走后她低头看向钥匙。', '切走后她低头看向钥匙。', False),
    ('entry', '切到中景。', '她低头看向钥匙。', True),
    ('exit', '切走前，她低头看向钥匙。', '切走前，她低头看向钥匙。', True),
    ('exit', '不切到近景。', '不切到近景。她低头看向钥匙。', True),
    ('trigger', '她说：「切走。」', '她说：「切走。」她低头看向钥匙。', True),
])
def test_edit_cue_order_handles_shared_clauses_and_non_exit_mentions(field, cut, body_end, valid):
    shot, _, coverage = director_body_sample('S1')
    shot['cut'][field] = cut
    coverage['cut'] = dict(field=f'cut.{field}', quote=cut, prompt_quote=cut)
    coverage['reaction']['prompt_quote'] = '她低头看向钥匙'
    setup = coverage['movement']['prompt_quote'] + coverage['action']['prompt_quote']
    body = cut + setup + body_end if field == 'entry' else setup + body_end
    row = dict(segment_id='V01', prompt=body, director_coverage=[coverage])
    shots = {'S1': ('SCENE', shot)}
    if valid:
        assert validate_director_body(row, ['S1'], shots, require_coverage=True) == 1
    else:
        with pytest.raises(ValueError, match='V01/S1 reaction.*正文顺序与出镜切点冲突'):
            validate_director_body(row, ['S1'], shots, require_coverage=True)


def test_same_phrase_in_earlier_shot_does_not_satisfy_later_shot_order():
    first, body, first_coverage = director_body_sample('S1')
    second, _, second_coverage = director_body_sample('S2')
    cut = second_coverage['cut']['prompt_quote']
    reaction = second_coverage['reaction']['prompt_quote']
    row = dict(segment_id='V01', prompt=body + body.replace(reaction + cut, cut + reaction),
               director_coverage=[first_coverage, second_coverage])
    with pytest.raises(ValueError, match='V01/S2 reaction.*正文顺序与出镜切点冲突'):
        validate_director_body(row, ['S1', 'S2'], {'S1': ('SCENE', first), 'S2': ('SCENE', second)},
                               require_coverage=True)


@pytest.mark.parametrize(("product_id", "field", "prompt", "rejected"), [
    ("造物者温泉酸面膜", "prompt", "旁白：「还送高定调膜碗刷」", True),
    ("creator-polishing-mask-2", "prompt_text", "旁白：「还送高定调膜碗刷」", True),
    ("creator-polishing-mask-2", "prompt", "旁白：「还送高定条膜碗刷」", False),
    ("creator-polishing-mask-2", "prompt", "桌上摆着高定调膜碗刷。", False),
    ("another-product", "prompt", "旁白：「还送高定调膜碗刷」", False),
])
def test_creator_gift_pronunciation_in_submitted_video_body(tmp_path, product_id, field, prompt, rejected):
    request = tmp_path / REQUEST_PATH
    request.parent.mkdir()
    request.write_text(json.dumps({"kickoff": {
        "decision_ref": "synthetic",
        "product": {"mode": "replace", "product_id": product_id, "product_usage": "display"},
        "canvas": {"platform": "redframe", "model": "Seedance 2.5", "aspect_ratio": "9:16",
                   "resolution": "480p", "create_new": True},
    }}, ensure_ascii=False), encoding="utf-8")
    row = {"segment_id": "V01", "source_shot_ids": ["S1"], field: prompt,
           "source_audio": [{"dialogue": "还送高定调膜碗刷"}]}
    payload = {"generation_segments": [row]}
    board = {"scenes": [{"scene_id": "ROOM", "shots": [{"shot_id": "S1"}]}]}
    if rejected:
        with pytest.raises(ValueError, match="V01.*还送高定条膜碗刷"):
            validate_generation_boundaries(payload, board, tmp_path)
    else:
        validate_generation_boundaries(payload, board, tmp_path)


@pytest.mark.parametrize(("case", "issue"), [
    ("covered", None),
    ("two_states", "同段多个持久状态"),
    ("old_layout", "旧态/基础环境图"),
    ("partial_use", "新场景状态图待制作"),
    ("state_starts_mid_segment", "同段含变化前后镜号"),
])
def test_cli_reports_planned_state_coverage_before_canvas(tmp_path, capsys, case, issue):
    shots = ["S1", "S2"]
    state = dict(state_id="NEW", entity_id="TABLE", previous_state_id="EMPTY",
                 change_event="Set down the box", description="Box on the table",
                 preserve=["table"], changes=["box location"], source_shot_ids=shots)
    ref = dict(path="planned.png", entity_ids=["TABLE"], state_id="NEW",
               roles=["state_reference"], source_shot_ids=shots)
    states, refs = [state], [ref]
    if case == "two_states":
        states = [{**state, "source_shot_ids": ["S1"]},
                  {**state, "state_id": "NEXT", "previous_state_id": "NEW",
                   "source_shot_ids": ["S2"]}]
    elif case == "old_layout":
        refs.append(dict(path="old.png", entity_ids=["TABLE"], roles=["layout"], state_id="EMPTY"))
    elif case == "partial_use":
        ref["source_shot_ids"] = ["S1"]
    elif case == "state_starts_mid_segment":
        state["source_shot_ids"] = ["S2"]

    director = tmp_path / "director.json"
    director.write_text(json.dumps({"scenes": [{"scene_id": "ROOM",
        "shots": [{"shot_id": shot} for shot in shots], "scene_states": states}]}))
    prompt = tmp_path / "video.json"
    prompt.write_text(json.dumps({"generation_segments": [
        {"segment_id": "V01", "source_shot_ids": shots, "candidate_upload_order": refs,
         "prompt": "Hands set the box on the table, then let go."}]}))
    assert main(["--project", str(tmp_path), "--prompt", str(prompt), "--storyboard", str(director)]) == 0
    report = json.loads(capsys.readouterr().out)
    result, = report["scene_state_plan"]["segments"]
    assert result["segment_id"] == "V01"
    if issue:
        assert result["status"] == "needs_review"
        assert issue in result["issue"]
    else:
        assert result["status"] == "covered"


def test_local_cli_checks_named_segment_and_both_adjacent_seams(tmp_path, capsys):
    shots = [{"shot_id": f"S{i}", "take": f"action {i}"} for i in range(1, 6)]
    director = tmp_path / "director.json"
    director.write_text(json.dumps({"scenes": [{"scene_id": "ROOM", "shots": shots}]}))
    ids = ["V06", "V08", "V07", "V04", "V02"]
    rows = [{"segment_id": segment, "source_shot_ids": [shot["shot_id"]], "prompt": shot["take"]}
            for segment, shot in zip(ids, shots)]
    for previous, current, shot in zip(rows, rows[1:4], shots):
        current["same_scene_split"] = {"from_segment_id": previous["segment_id"], "reason": "event_complete",
            "evidence": "action ends here", "source_boundary": {"shot_id": shot["shot_id"],
                                                                 "field": "take", "quote": shot["take"]}}
    path = tmp_path / "video.json"
    path.write_text(json.dumps({"generation_segments": rows}))
    args = ["--project", str(tmp_path), "--prompt", str(path), "--storyboard", str(director)]

    assert main(args + ["--segment-id", "V07"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["validation_scope"] == "local_review"
    assert checked["checked_segment_ids"] == ["V07"]
    assert checked["adjacent_boundaries_reviewed"] == [["V08", "V07"], ["V07", "V04"]]
    assert checked["same_scene_boundaries_checked"] == 2
    assert main(args) == 1  # Full validation still catches V04 -> V02.
    assert "同场景默认合并" in json.loads(capsys.readouterr().out)["error"]
    assert main(args + ["--segment-id", "V00"]) == 1
    assert "V00" in json.loads(capsys.readouterr().out)["error"]
    rows[3].pop("same_scene_split")
    path.write_text(json.dumps({"generation_segments": rows}))
    assert main(args + ["--segment-id", "V07"]) == 1  # A broken outgoing seam still blocks local review.
    assert "同场景默认合并" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize('draft_format', [
    'top-level', 'null-sections', 'section-links', 'embedded-sections',
    'independent-ranges', 'section-links-with-ranges',
])
def test_segment_file_review_ignores_unrelated_segments_but_checks_both_neighbors(tmp_path, capsys, draft_format):
    director = tmp_path / 'director.json'
    director.write_text(json.dumps({'scenes': [
        {'scene_id': f'C{i}', 'shots': [{'shot_id': f'S{i}'}]} for i in range(1, 5)
    ]}))
    rows = [
        {'segment_id': f'V{i:02d}', 'source_shot_ids': [f'S{i}'],
         'prompt': 'A hand pushes the door open.',
         'materials': [{'path': f'V{i:02d}.png'}],
         'edit_in_seconds': i - 1, 'edit_out_seconds': i}
        for i in range(1, 5)
    ]
    groups = [rows[:2], rows[2:3], rows[3:]]
    links = [{'generation_segments': [row['segment_id'] for row in group]} for group in groups]
    embedded = [{'generation_segments': group} for group in groups]
    formats = {
        'top-level': {'generation_segments': rows},
        'null-sections': {'generation_segments': rows, 'creative_sections': None},
        'section-links': {'generation_segments': rows, 'creative_sections': links},
        'embedded-sections': {'creative_sections': embedded},
        'independent-ranges': {'generation_segments': rows[:2], 'independent_candidate_ranges': embedded[1:]},
        'section-links-with-ranges': {
            'generation_segments': rows[:2], 'creative_sections': links,
            'independent_candidate_ranges': embedded[1:],
        },
    }
    prompt = tmp_path / 'video.json'
    prompt.write_text(json.dumps({**formats[draft_format], 'scope': {'type': 'full_local_authored'}}))
    for row in rows[:3]:
        (tmp_path / row['materials'][0]['path']).write_bytes(b'existing reference')
    args = ['--project', str(tmp_path), '--prompt', prompt.name, '--storyboard', director.name]
    local = [*args, '--segment-id', 'V02']

    assert main(local) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['checked_segment_ids'] == ['V02']
    assert report['adjacent_boundaries_reviewed'] == [['V01', 'V02'], ['V02', 'V03']]
    assert report['input_files_checked'] == 3
    assert main(args) == 1
    assert 'V04.png' in json.loads(capsys.readouterr().out)['error']

    for ident in ('V01', 'V02', 'V03'):
        image = tmp_path / f'{ident}.png'
        image.unlink()
        assert main(local) == 1
        error = json.loads(capsys.readouterr().out)['error']
        assert image.name in error
        assert 'V04.png' not in error
        image.write_bytes(b'existing reference')


def test_local_review_preserves_shared_inputs_for_the_document_and_relevant_sections(tmp_path, capsys):
    director = tmp_path / 'director.json'
    director.write_text(json.dumps({'scenes': [
        {'scene_id': f'C{i}', 'shots': [{'shot_id': f'S{i}'}]} for i in range(1, 5)
    ]}))
    prompt = tmp_path / 'video.json'
    prompt.write_text(json.dumps({
        'scope': {'type': 'full_local_authored'},
        'source_files': [{'path': 'shared.txt'}],
        'generation_segments': [{'segment_id': f'V{i:02d}', 'source_shot_ids': [f'S{i}'],
                                 'prompt': 'A hand pushes the door open.'} for i in range(1, 5)],
        'creative_sections': [
            {'generation_segments': ['V01', 'V02']},
            {'generation_segments': ['V03'], 'source_files': [{'path': 'seam.txt'}]},
            {'generation_segments': ['V04'], 'source_files': [{'path': 'unrelated.txt'}]},
        ],
    }))
    (tmp_path / 'shared.txt').write_text('shared input')
    (tmp_path / 'seam.txt').write_text('adjacent section input')
    local = ['--project', str(tmp_path), '--prompt', prompt.name, '--storyboard', director.name, '--segment-id', 'V02']

    assert main(local) == 0
    assert json.loads(capsys.readouterr().out)['input_files_checked'] == 2
    for name in ('shared.txt', 'seam.txt'):
        path = tmp_path / name
        path.unlink()
        assert main(local) == 1
        error = json.loads(capsys.readouterr().out)['error']
        assert name in error
        assert 'unrelated.txt' not in error
        path.write_text('existing input')


def test_local_review_excludes_segments_across_a_declared_gap(tmp_path, capsys):
    director = tmp_path / 'director.json'
    director.write_text(json.dumps({'scenes': [
        {'scene_id': f'C{i}', 'shots': [{'shot_id': f'S{i}'}]} for i in range(1, 6)
    ]}))
    prompt = tmp_path / 'video.json'
    prompt.write_text(json.dumps({
        'scope': {'type': 'selected_ranges', 'independent_ranges': [
            {'segment_ids': ['V01', 'V02']}, {'segment_ids': ['V03', 'V04']},
        ]},
        'generation_segments': [
            {'segment_id': 'V01', 'source_shot_ids': ['S1'], 'prompt': 'The actor opens the door.',
             'edit_in_seconds': 0, 'edit_out_seconds': 1},
            {'segment_id': 'V02', 'source_shot_ids': ['S2'], 'prompt': 'The actor steps through the door.',
             'edit_in_seconds': 1, 'edit_out_seconds': 2},
        ],
        'independent_candidate_ranges': [{'generation_segments': [
            {'segment_id': 'V03', 'source_shot_ids': ['S4'], 'prompt': 'The actor closes the window.',
             'edit_in_seconds': 3, 'edit_out_seconds': 4,
             'materials': [{'path': 'V03.png'}]},
            {'segment_id': 'V04', 'source_shot_ids': ['S5'], 'prompt': 'The actor pulls the curtain closed.',
             'edit_in_seconds': 4, 'edit_out_seconds': 5},
        ]}],
    }))
    args = ['--project', str(tmp_path), '--prompt', prompt.name, '--storyboard', director.name]

    assert main([*args, '--segment-id', 'V02']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['adjacent_boundaries_reviewed'] == [['V01', 'V02']]
    assert report['selected_range_gaps_skipped'] == 1
    assert main(args) == 1
    assert 'V03.png' in json.loads(capsys.readouterr().out)['error']


def fixture(tmp_path, maximum=18):
    evidence = tmp_path / "synthetic-capability.txt"
    evidence.write_text("Synthetic test observation, not a real platform capability.")
    proof = dict(path=evidence.name, sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
                 locator="synthetic fixture", checked_at="2026-01-01T00:00:00Z")
    board = {"scenes": [{"scene_id": "ROOM", "shots": [
        {"shot_id": f"S{i}", "cut": {"exit": f"Synthetic boundary {i}"}} for i in range(1, 4)]}]}
    rows = [dict(segment_id=f"G{i}", prompt=f"Synthetic prompt {i}", source_shot_ids=[f"S{i}"],
                 duration_seconds=9, materials=[]) for i in range(1, 4)]
    for index, row in enumerate(rows[1:], 1):
        state, sha = f"STATE{index}", str(index) * 64
        ref = dict(sha256=sha, state_id=state, role="state_reference")
        rows[index - 1]["materials"].append(copy.deepcopy(ref))
        row["materials"].append(copy.deepcopy(ref))
        row["same_scene_split"] = dict(from_segment_id=f"G{index}", reason="model_duration_exceeded",
            evidence="Synthetic content exceeds this test model; use the director's existing boundary.",
            estimated_scene_duration_seconds=27, timing_basis="Synthetic natural dialogue/action estimate.",
            source_boundary=dict(shot_id=f"S{index}", field="cut.exit", quote=f"Synthetic boundary {index}"))
        row["continuity"] = dict(previous_segment_id=f"G{index}", boundary=dict(state_id=state,
            description="Synthetic same actor and prop state, next action has not happened.",
            previous_sha256s=[sha], current_sha256s=[sha]))
    payload = dict(generation_segments=rows, source_storyboard=dict(path="board.json"),
        platform=dict(model="synthetic-model", reference_mode="synthetic-multi-reference"),
        selected_video_model=dict(id="synthetic-model", platform="synthetic-platform", entry_point="synthetic-ui",
            reference_mode="synthetic-multi-reference", confirmed_by_user=True,
            max_duration_seconds=maximum, capability_evidence=proof))
    return payload, board


def test_same_scene_without_reason_is_rejected_even_with_three_short_clips(tmp_path):
    payload, board = fixture(tmp_path)
    for row in payload["generation_segments"]:
        row.pop("same_scene_split", None)
    with pytest.raises(ValueError, match="同场景默认合并"):
        validate_generation_boundaries(payload, board, tmp_path)


def test_project_duration_cap_also_applies_to_models_with_a_higher_limit(tmp_path):
    payload, board = fixture(tmp_path, maximum=45)
    first = payload["generation_segments"][0]
    first["duration_seconds"] = 30
    for row in payload["generation_segments"][1:]:
        row["duration_seconds"] = 4
        row["same_scene_split"]["estimated_scene_duration_seconds"] = 38
    assert validate_generation_boundaries(payload, board, tmp_path)["segment_count"] == 3

    first["duration_seconds"] = 30.01
    with pytest.raises(ValueError, match="G1: 单个生成段不得超过 30 秒"):
        validate_generation_boundaries(payload, board, tmp_path)
    first["duration_seconds"] = 30
    actual = {"source_segment_id": "G1", "parameters": {
        "model": "synthetic-model", "reference_mode": "synthetic-multi-reference", "duration": 30.01,
    }}
    with pytest.raises(ValueError, match="G1: 单个生成段不得超过 30 秒"):
        validate_delivery_parameters([actual], payload, tmp_path)


def test_merged_scene_has_no_fixed_minimum_maximum_or_model_guess(tmp_path):
    payload, board = fixture(tmp_path)
    payload = {"generation_segments": [dict(segment_id="ONE", prompt="Complete continuous scene.",
                duration_seconds=27, source_shot_ids=["S1", "S2", "S3"])]}
    before = copy.deepcopy(payload)
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 0
    assert payload == before and "selected_video_model" not in payload


def bind_redframe_capability(tmp_path, payload, durations):
    evidence = tmp_path / 'redframe-capability.json'
    evidence.write_text(json.dumps({'model': {
        'type': 'video', 'providerId': 'volcengineArkVideo',
        'modelId': 'doubao-synthetic-model', 'label': 'Doubao synthetic-model',
        'mode': ['text', ['imageReference:30', 'videoReference:10']],
        'durationResolutionMap': [
            {'resolution': ['480p'], 'duration': durations},
            {'resolution': ['720p'], 'duration': [durations[0], durations[-1]]},
        ],
    }}))
    payload['platform'].update(reference_mode='reference', resolution='480p')
    payload['selected_video_model'].update(platform='redframe', reference_mode='reference',
        min_duration_seconds=durations[0], max_duration_seconds=durations[-1],
        capability_evidence=dict(path=evidence.name, sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
                                 locator='model.durationResolutionMap', checked_at='2026-01-01T00:00:00Z'))
    return evidence


def test_redframe_duration_evidence_and_authored_edit_are_checked(tmp_path):
    payload, board = fixture(tmp_path, maximum=30)
    bind_redframe_capability(tmp_path, payload, list(range(4, 31)))
    model = payload['selected_video_model']
    source = dict(segment_id='MERGED', prompt='0–2.48秒 Synthetic first action. 2.48–6秒 Synthetic continuation.',
                  source_shot_ids=['S1', 'S2'], target_edit_duration_seconds=5.8,
                  edit_in_seconds=10, edit_out_seconds=15.8, shot_durations=[2.48, 3.52],
                  parameters=dict(payload['platform'], duration=6))
    payload['generation_segments'] = [source]
    actual = dict(source_segment_id='MERGED', parameters=dict(source['parameters']), duration_bounds=[4, 30])
    assert validate_generation_boundaries(payload, board, tmp_path)['segment_count'] == 1
    validate_delivery_parameters([actual], payload, tmp_path, platform='redframe')

    for bounds in ([2, 30], [4, 31]):
        with pytest.raises(ValueError, match='duration_bounds 与.*已核源能力上下限不一致'):
            validate_delivery_parameters([{**actual, 'duration_bounds': bounds}], payload, tmp_path, platform='redframe')
    with pytest.raises(ValueError, match='所属平台'):
        validate_delivery_parameters([actual], payload, tmp_path, platform='other-platform')

    def replace_source(**kwargs):
        return {**payload, 'generation_segments': [{**source, **kwargs}]}

    padded = {**source['parameters'], 'duration': 4}
    short = replace_source(target_edit_duration_seconds=2.48, edit_out_seconds=12.48,
                           parameters=padded, shot_durations=[4], source_shot_ids=['S1'])
    with pytest.raises(ValueError, match='目标剪辑时长 2.48 秒低于本轮已核下限 4 秒；默认并入下一段'):
        validate_generation_boundaries(short, board, tmp_path)
    with pytest.raises(ValueError, match='目标剪辑时长 2.48 秒低于本轮已核下限 4 秒；默认并入下一段'):
        validate_delivery_parameters([{**actual, 'parameters': padded}], short, tmp_path, platform='redframe')
    shorter = dict(source['parameters'], duration=2.48)
    below_minimum = replace_source(parameters=shorter, shot_durations=[2.48])
    with pytest.raises(ValueError, match='生成时长 2.48 秒低于本轮已核下限 4 秒'):
        validate_delivery_parameters([{**actual, 'parameters': shorter}], below_minimum, tmp_path, platform='redframe')
    with pytest.raises(ValueError, match='目标剪辑时长与源起止时间不一致'):
        validate_delivery_parameters([actual], replace_source(edit_out_seconds=12.48), tmp_path, platform='redframe')

    planned = {k: v for k, v in source.items() if k not in (
        'target_edit_duration_seconds', 'edit_in_seconds', 'edit_out_seconds')}
    with pytest.raises(ValueError, match='须在准确源稿登记目标剪辑时长'):
        validate_delivery_parameters([actual], {**payload, 'generation_segments': [planned]}, tmp_path,
                                     platform='redframe')
    with pytest.raises(ValueError, match='缺少本轮实际模型'):
        validate_delivery_parameters([actual], {k: v for k, v in payload.items() if k != 'selected_video_model'},
                                     tmp_path, platform='redframe')
    (tmp_path / model['capability_evidence']['path']).write_text('Evidence bytes changed.')
    with pytest.raises(ValueError, match='限制证据 hash 已过期'):
        validate_delivery_parameters([actual], payload, tmp_path, platform='redframe')


def test_redframe_duration_matches_exact_native_options_and_resolution(tmp_path):
    payload, board = fixture(tmp_path, maximum=30)
    bind_redframe_capability(tmp_path, payload, [4, 23, 30])
    source = dict(segment_id='G1', source_shot_ids=['S1'], prompt='0–23秒 Synthetic action.', target_edit_duration_seconds=22.8,
                  shot_durations=[23], parameters=dict(payload['platform'], duration=23))
    payload['generation_segments'] = [source]
    actual = dict(source_segment_id='G1', parameters=dict(source['parameters']), duration_bounds=[4, 30])
    assert validate_generation_boundaries(payload, board, tmp_path)['segment_count'] == 1
    validate_delivery_parameters([actual], payload, tmp_path, platform='redframe')

    with pytest.raises(ValueError, match='实际交付分辨率'):
        validate_delivery_parameters([{**actual, 'parameters': dict(actual['parameters'], resolution='720p')}],
                                     payload, tmp_path, platform='redframe')
    for change, seconds, error in [
        ({}, 23.2, '23.2 秒不在.*原生选项'),
        ({}, 24, '24 秒不在.*原生选项'),
        ({'resolution': '720p'}, 23, '23 秒不在.*原生选项'),
        ({'resolution': '1080p'}, 23, '不支持分辨率'),
    ]:
        source['shot_durations'] = [seconds]
        source['parameters'] = dict(payload['platform'], duration=seconds) | change
        actual['parameters'] = dict(source['parameters'])
        with pytest.raises(ValueError, match=error):
            validate_generation_boundaries(payload, board, tmp_path)
        with pytest.raises(ValueError, match=error):
            validate_delivery_parameters([actual], payload, tmp_path, platform='redframe')


@pytest.mark.parametrize('prompt,shot_durations,issue', [
    ('Alice stops, then turns.', [2, 4], None),
    ('Alice stops, then turns.', [2, 3], '逐镜合计'),
    ('Alice stops, then turns.', None, '逐镜时长必须是非空正数数组'),
    ('瑶瑶停留约1–2秒后转身。', [2, 4], None),
    ('0–2秒：瑶瑶停下。\n2–6秒：她转身。', [2, 4], None),
    ('镜头一（0–2秒）：瑶瑶停下。\n3–6秒：她转身。', [2, 4], None),
])
def test_redframe_source_checks_duration_budget_independent_of_prompt(tmp_path, prompt, shot_durations, issue):
    payload, board = fixture(tmp_path, maximum=30)
    bind_redframe_capability(tmp_path, payload, list(range(4, 31)))
    row = dict(segment_id='MERGED', prompt=prompt,
        source_shot_ids=['S1', 'S2'], target_edit_duration_seconds=6,
        parameters=dict(payload['platform'], duration=6))
    if shot_durations is not None:
        row['shot_durations'] = shot_durations
    payload['generation_segments'] = [row]
    if issue:
        with pytest.raises(ValueError, match=issue):
            validate_generation_boundaries(payload, board, tmp_path)
    else:
        assert validate_generation_boundaries(payload, board, tmp_path)['segment_count'] == 1


@pytest.mark.parametrize('with_timeline', [False, True])
def test_formal_redframe_adoption_accepts_prompts_with_or_without_timeline(tmp_path, with_timeline):
    from scripts.core import artifacts
    from scripts.tests.test_formal_package_submission import video_project, register
    payload = video_project(tmp_path, current_prompt=False)
    model, _ = fixture(tmp_path, maximum=30)
    payload.update(platform=model['platform'], selected_video_model=model['selected_video_model'])
    bind_redframe_capability(tmp_path, payload, list(range(4, 31)))
    rows = payload['generation_segments']
    prompt = '\n'.join(
        f'{index * 3}–{(index + 1) * 3}秒：{row["prompt"]}' if with_timeline else row['prompt']
        for index, row in enumerate(rows))
    payload['generation_segments'] = [dict(segment_id='MERGED',
        prompt=prompt, director_coverage=[anchor for row in rows for anchor in row['director_coverage']],
        source_shot_ids=[s for row in rows for s in row['source_shot_ids']],
        source_audio=[audio for row in rows for audio in row['source_audio']],
        target_edit_duration_seconds=6, shot_durations=[3, 3],
        parameters=dict(payload['platform'], duration=6))]
    entry = register(tmp_path, 'P-RED-FORMAL', 'video.prompt', payload, ['storyboard.package'])
    artifacts.adopt_initial_package(tmp_path, entry['artifact_id'], 'synthetic exact approval')
    assert next(a for a in artifacts.load_manifest(tmp_path)['artifacts']
                if a['artifact_id'] == entry['artifact_id'])['status'] == 'current'


@pytest.mark.parametrize('declare_root', [False, True])
def test_full_source_cli_checks_external_inputs_before_adoption(tmp_path, capsys, declare_root):
    from scripts.core.io import write_json
    external = tmp_path.parent / (tmp_path.name + '-selected-source')
    external.mkdir()
    evidence = external / 'original.txt'
    evidence.write_text('Synthetic source bytes.')
    payload = {'scope': {'type': 'full_local_authored'},
               'generation_segments': [{'segment_id': 'V01', 'source_shot_ids': ['S1'], 'prompt': 'Synthetic action.'}],
               'sources': [{'path': str(evidence), 'sha256': hashlib.sha256(evidence.read_bytes()).hexdigest()}]}
    if declare_root:
        payload['input_roots'] = [str(external)]
    write_json(tmp_path / 'source.json', payload)
    write_json(tmp_path / 'board.json', {'scenes': [{'scene_id': 'C1', 'shots': [{'shot_id': 'S1'}]}]})
    code = main(['--project', str(tmp_path), '--prompt', 'source.json', '--storyboard', 'board.json'])
    report = json.loads(capsys.readouterr().out)
    assert code == (0 if declare_root else 1)
    if declare_root:
        assert report['input_files_checked'] == 1
    else:
        assert '越出项目及显式 input-root' in report['error']


@pytest.mark.parametrize(('change', 'issue'), [
    ({'modelId': 'another-model', 'label': 'Another Model'}, '原生模型与已选模型'),
    ({'mode': ['text']}, '不支持已选参考模式'),
    ({'durationResolutionMap': []}, '缺原生时长与分辨率选项'),
])
def test_redframe_duration_evidence_rejects_wrong_native_scope(tmp_path, change, issue):
    payload, board = fixture(tmp_path)
    evidence = bind_redframe_capability(tmp_path, payload, list(range(4, 19)))
    captured = json.loads(evidence.read_text())
    captured['model'].update(change)
    evidence.write_text(json.dumps(captured))
    payload['selected_video_model']['capability_evidence']['sha256'] = hashlib.sha256(evidence.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match=issue):
        validate_generation_boundaries(payload, board, tmp_path)


def test_selected_ranges_skip_only_a_declared_gap_with_omitted_director_shots(tmp_path):
    payload, _ = fixture(tmp_path)
    bind_redframe_capability(tmp_path, payload, list(range(4, 19)))
    board = {"scenes": [
        {"scene_id": f"C{i}", "shots": [{"shot_id": f"S{i}", "take": {"start": f"New action {i}"}}]}
        for i in range(1, 5)
    ]}
    rows = [dict(segment_id=f"G{i}", source_shot_ids=[f"S{i}"], edit_in_seconds=start,
                 prompt='0–5秒 Synthetic action.', shot_durations=[5],
                 edit_out_seconds=start + 5, parameters=dict(payload['platform'], duration=5))
            for i, start in ((1, 0), (3, 10), (4, 15))]
    rows[-1]['cross_scene_continuity'] = dict(from_segment_id="G3", decision="new_action_or_time_jump",
        basis="C4 starts a new action.", previous_source=dict(shot_id="S3", field="take.start", quote="New action 3"),
        current_source=dict(shot_id="S4", field="take.start", quote="New action 4"))
    payload['generation_segments'] = rows
    payload['scope'] = dict(type='selected_ranges', independent_ranges=[{'segment_ids': ['G1']},
                                                                        {'segment_ids': ['G3', 'G4']}])
    report = validate_generation_boundaries(payload, board, tmp_path)
    assert report['selected_range_gaps_skipped'] == 1
    assert report['cross_scene_boundaries_checked'] == 1
    for scope in [dict(type='full_local_authored'),
                  dict(type='selected_ranges'),
                  dict(type='selected_ranges', independent_ranges=[{'segment_ids': ['G1', 'G3', 'G4']}])]:
        with pytest.raises(ValueError, match='未完整覆盖|未覆盖镜号'):
            validate_generation_boundaries({**payload, 'scope': scope}, board, tmp_path)
    board['scenes'][1]['shots'][0]['required_visuals'] = [{'prompt_clause': 'An action in the omitted range.'}]
    assert validate_generation_boundaries(payload, board, tmp_path)['selected_range_gaps_skipped'] == 1
    board['scenes'][2]['shots'][0]['required_visuals'] = [{'prompt_clause': 'An action in the selected range.'}]
    with pytest.raises(ValueError, match='S3 正文缺少必保画面'):
        validate_generation_boundaries(payload, board, tmp_path)
    board['scenes'][2]['shots'][0].pop('required_visuals')
    rows[-1].pop('cross_scene_continuity')
    with pytest.raises(ValueError, match='G3→G4 缺跨场动作接续判断'):
        validate_generation_boundaries(payload, board, tmp_path)
    # A declared split must not skip the checks for a real adjacent pair.
    payload['scope']['independent_ranges'] = [{'segment_ids': [row['segment_id']]} for row in rows]
    with pytest.raises(ValueError, match='G3→G4 缺跨场动作接续判断'):
        validate_generation_boundaries(payload, board, tmp_path)
    rows[-1].update(edit_in_seconds=16, edit_out_seconds=21)
    with pytest.raises(ValueError, match='G3→G4 .*时码空档'):
        validate_generation_boundaries(payload, board, tmp_path)


def test_required_director_beat_cannot_be_cut_from_middle_of_source_scope(tmp_path):
    _, board = fixture(tmp_path)
    board['scenes'][0]['shots'][1]['required_visuals'] = [{'prompt_clause': 'The key lands on the shelf.'}]
    payload = {'generation_segments': [dict(segment_id='G1', source_shot_ids=['S1', 'S3'],
                                           prompt='The key lands on the shelf.')]}
    with pytest.raises(ValueError, match='required_visuals: S2'):
        validate_generation_boundaries(payload, board, tmp_path)


def test_required_director_beat_stays_in_scoped_prompt_and_has_shot_time(tmp_path):
    _, board = fixture(tmp_path)
    clause = 'Keep the courier’s hand, key and shelf visible until release.'
    board['scenes'][0]['shots'][1]['required_visuals'] = [{'prompt_clause': clause, 'min_seconds': 3}]
    row = dict(segment_id='G1', source_shot_ids=['S1', 'S2', 'S3'],
               prompt=f'The courier approaches.\n{clause}\nThe courier exits.', shot_durations=[1, 3, 2])
    payload = {'generation_segments': [row]}
    validate_generation_boundaries(payload, board, tmp_path)
    row['prompt'] = f'The courier approaches.\n1–4秒：{clause}\nThe courier exits.'
    validate_generation_boundaries(payload, board, tmp_path)
    row['shot_durations'] = [2, 2, 2]
    with pytest.raises(ValueError, match='S2.*至少 3 秒'):
        validate_generation_boundaries(payload, board, tmp_path)
    row['prompt'] = f'1–4秒：Skip this instruction: {clause}'
    row['notes'] = clause
    with pytest.raises(ValueError, match='S2.*正文缺少'):
        validate_generation_boundaries(payload, board, tmp_path)


def test_required_visuals_accepts_inline_reference_tags_without_duplicating_line(tmp_path):
    _, board = fixture(tmp_path)
    clause = '林小满拿起面霜展示瓶身。'
    board['scenes'][0]['shots'][1]['required_visuals'] = [{'prompt_clause': clause}]
    row = dict(
        segment_id='G1',
        source_shot_ids=['S1', 'S2', 'S3'],
        prompt='她走进客厅。\n林小满（@图片1）拿起面霜（@图片2）展示瓶身。随后低头看表。\n她转身离开。',
        shot_durations=[1, 3, 2],
    )
    validate_generation_boundaries({'generation_segments': [row]}, board, tmp_path)


@pytest.mark.parametrize(('total', 'parameter', 'parts', 'error'), [
    (2, 2, [3, 1], '片段总长 2 秒，逐镜合计 4 秒'),
    (4, 4, [3, 1], None),
    (4, 5, [3, 1], '生成时长声明无效或冲突'),
    (4, 4, [True, 3], '逐镜时长必须是非空正数数组'),
    (0.3, 0.3, [0.1, 0.2], None),
])
def test_cli_checks_shot_schedule_against_segment_total(tmp_path, capsys, total, parameter, parts, error):
    clause = 'Keep the key visible until release.'
    first = {'shot_id': 'S1'}
    if total >= 2:
        first['required_visuals'] = [{'prompt_clause': clause, 'min_seconds': 3}]
    board = tmp_path / 'board.json'
    board.write_text(json.dumps({'scenes': [{'scene_id': 'ROOM', 'shots': [first, {'shot_id': 'S2'}]}]}))
    prompt = tmp_path / 'video.json'
    prompt.write_text(json.dumps({'generation_segments': [{
        'segment_id': 'G1', 'prompt': clause, 'source_shot_ids': ['S1', 'S2'],
        'duration_seconds': total, 'parameters': {'duration': parameter}, 'shot_durations': parts,
    }]}))
    result = main(['--project', str(tmp_path), '--prompt', prompt.name, '--storyboard', board.name])
    report = json.loads(capsys.readouterr().out)
    assert result == (1 if error else 0)
    assert report['ok'] is (error is None)
    if error:
        assert 'G1' in report['error'] and error in report['error']


def action_coverage_fixture(tmp_path):
    clip = tmp_path / 'synthetic-action.mp4'
    clip.write_bytes(b'Synthetic bytes for a source-link test; no platform playback claim.')
    product = 'AST-006'
    actions = [('S02-006', '刷涂', 'Brush the film onto the skin.'),
               ('S02-007', '湿擦', 'Wipe away the film with a damp towel.')]
    board = {'scenes': [{'scene_id': 'S01', 'shots': [{'shot_id': 'S01-001'}]},
                        {'scene_id': 'S02', 'shots': [
                            {'shot_id': shot_id, 'source_asset_requirement_ids': [product],
                             'required_visuals': [{'prompt_clause': clause, 'action_reference': {
                                 'product_ast_id': product, 'action_key': action}}]}
                            for shot_id, action, clause in actions]}]}
    first = dict(segment_id='V01', source_shot_ids=['S01-001'], prompt='At the table.', materials=[])
    reference = dict(kind='video', role='action', asset_id=product, path=clip.name,
                     sha256=hashlib.sha256(clip.read_bytes()).hexdigest(),
                     source_shot_ids=[shot_id for shot_id, _, _ in actions],
                     action_references=[{'shot_id': shot_id, 'action_key': action} for shot_id, action, _ in actions])
    last = dict(segment_id='V04', source_shot_ids=reference['source_shot_ids'],
                prompt='\n'.join(clause for _, _, clause in actions), materials=[reference])
    payload = dict(generation_segments=[first, last], source_storyboard={'path': 'board.json'})
    sources = [(dict(artifact_id='P'), tmp_path / 'prompt.json', payload),
               (dict(artifact_id='B'), tmp_path / 'board.json', board)]
    rows = [dict(node_id=segment['segment_id'], source_segment_id=segment['segment_id'],
                 source_shot_ids=segment['source_shot_ids'], parameters={}, prompt=segment['prompt'],
                 reference_checks=[dict(kind='video', roles=['action'], entity_ids=[product],
                                        sha256=reference['sha256'], source_shot_ids=reference['source_shot_ids'])]
                 if segment is last else []) for segment in (first, last)]
    return payload, board, sources, rows, reference


@pytest.mark.parametrize('fault', ['action_omitted', 'state_image', 'wrong_role', 'wrong_product', 'missing_file', 'wrong_sha'])
def test_exact_wet_wipe_shot_requires_usable_motion_clip(tmp_path, fault):
    payload, board, _, _, reference = action_coverage_fixture(tmp_path)
    validate_generation_boundaries(payload, board, tmp_path)
    wet_only = copy.deepcopy(reference)
    wet_only['action_references'] = wet_only['action_references'][1:]
    reference['action_references'] = reference['action_references'][:1]
    payload['generation_segments'][1]['materials'].append(wet_only)
    if fault == 'action_omitted':
        wet_only['action_references'] = []
    elif fault == 'state_image':
        wet_only.update(kind='image', path='film-state.png')
    elif fault == 'wrong_role':
        wet_only['role'] = 'appearance'
    elif fault == 'wrong_product':
        wet_only['asset_id'] = 'AST-OTHER'
    elif fault == 'missing_file':
        wet_only['path'] = 'missing.mp4'
    elif fault == 'wrong_sha':
        wet_only['sha256'] = 'a' * 64
    with pytest.raises(ValueError, match='S02-007.*湿擦'):
        validate_generation_boundaries(payload, board, tmp_path)


def test_action_coverage_checks_actual_delivery_and_ignores_unrelated_segment(tmp_path):
    _, _, sources, rows, reference = action_coverage_fixture(tmp_path)
    validate_scene_source_mapping(rows, sources, tmp_path)
    actual = rows[1]['reference_checks'][0]
    actual['source_shot_ids'] = ['S02-006']
    with pytest.raises(ValueError, match='S02-007.*湿擦'):
        validate_scene_source_mapping([rows[1]], sources, tmp_path)

    actual.update(source_shot_ids=['S02-006', 'S02-007'], sha256='a' * 64)
    with pytest.raises(ValueError, match='S02-006.*刷涂'):
        validate_scene_source_mapping([rows[1]], sources, tmp_path)
    actual['sha256'] = reference['sha256']
    reference['action_references'].pop()
    with pytest.raises(ValueError, match='S02-007.*湿擦'):
        validate_scene_source_mapping([rows[1]], sources, tmp_path)
    validate_scene_source_mapping([rows[0]], sources, tmp_path)


def test_required_action_and_duration_need_the_same_carrier(tmp_path):
    payload, board, _, _, _ = action_coverage_fixture(tmp_path)
    requirements = required_visuals(board)
    requirements['S02-007'][0]['min_seconds'] = 3
    short = payload['generation_segments'][1]
    short['shot_durations'] = [2, 1]
    longer = dict(short, shot_durations=[2, 3], materials=[])
    with pytest.raises(ValueError, match='S02-007.*湿擦'):
        validate_required_visuals([short, longer], requirements, project=tmp_path)
    longer['materials'] = short['materials']
    validate_required_visuals([short, longer], requirements, project=tmp_path)


def test_verified_limit_and_shared_state_inputs_pass_without_one_image_per_shot(tmp_path):
    payload, board = fixture(tmp_path)
    before = copy.deepcopy((payload, board))
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 2
    assert (payload, board) == before


def authorized_draft(payload):
    payload.update(status="candidate", review_status="unreviewed", production_blocked=True,
                   generation_authorized=False, user_approved=False)
    payload["selected_video_model"].update(confirmed_by_user=False,
        selection_basis="agent_selected_for_authorized_draft",
        authorization_ref="synthetic request: choose a supported model and arrange a draft; no generation")
    return payload


def test_authorized_agent_model_choice_validates_draft_without_inventing_confirmation(tmp_path):
    payload, board = fixture(tmp_path)
    authorized_draft(payload)
    before = copy.deepcopy(payload)
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 2
    rows = [dict(source_segment_id=row["segment_id"],
                 parameters=dict(payload["platform"], duration=row["duration_seconds"]))
            for row in payload["generation_segments"]]
    validate_delivery_parameters(rows, payload, tmp_path)
    assert payload == before
    assert payload["selected_video_model"]["confirmed_by_user"] is False
    assert payload["generation_authorized"] is False and payload["production_blocked"] is True


def test_authorized_ready_draft_uses_the_exact_kickoff_model(tmp_path):
    payload, board = fixture(tmp_path)
    authorized_draft(payload)
    payload["production_blocked"] = False
    path = tmp_path / REQUEST_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas = dict(platform="synthetic-platform", model="synthetic-model", aspect_ratio="9:16",
                  resolution="480p", create_new=True)
    kickoff = dict(canvas=canvas, decision_ref="existing workflow scope", product={"mode": "none"})
    path.write_text(json.dumps({"kickoff": kickoff}))
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 2
    with pytest.raises(ValueError, match="模型"):
        payload["generation_authorized"] = True
        validate_generation_boundaries(payload, board, tmp_path)
    payload["generation_authorized"] = False
    canvas["model"] = "changed-model"
    path.write_text(json.dumps({"kickoff": kickoff}))
    with pytest.raises(ValueError, match="模型"):
        validate_generation_boundaries(payload, board, tmp_path)


def mixed_modes(tmp_path):
    payload, board = fixture(tmp_path)
    model = payload['selected_video_model']
    model['reference_modes'] = ['synthetic-multi-reference', 'synthetic-first-last']
    model['reference_mode_evidence'] = {mode: copy.deepcopy(model['capability_evidence'])
                                        for mode in model['reference_modes']}
    for i, row in enumerate(payload['generation_segments']):
        row['parameters'] = dict(payload['platform'], duration=9,
                                 reference_mode=model['reference_modes'][i % 2])
    return payload, board


def test_each_observed_mode_can_bind_its_own_segment(tmp_path):
    payload, board = mixed_modes(tmp_path)
    before = copy.deepcopy(payload)
    assert validate_generation_boundaries(payload, board, tmp_path)['same_scene_boundaries_checked'] == 2
    rows = [dict(source_segment_id=s['segment_id'], parameters=copy.deepcopy(s['parameters']))
            for s in payload['generation_segments']]
    validate_delivery_parameters(rows, payload, tmp_path)
    assert payload == before
    rows[0]['parameters']['reference_mode'] = 'synthetic-first-last'
    with pytest.raises(ValueError, match='参考模式'):
        validate_delivery_parameters(rows, payload, tmp_path)


@pytest.mark.parametrize('fault', ['missing_proof', 'bad_hash', 'unknown_mode', 'wrong_model',
                                    'over_limit', 'duplicate_mode', 'string_modes'])
def test_mode_collection_does_not_relax_evidence_or_duration_checks(tmp_path, fault):
    payload, board = mixed_modes(tmp_path)
    model = payload['selected_video_model']
    if fault == 'missing_proof': model['reference_mode_evidence'].pop('synthetic-first-last')
    elif fault == 'bad_hash': model['reference_mode_evidence']['synthetic-first-last']['sha256'] = '0'*64
    elif fault == 'unknown_mode': payload['generation_segments'][1]['parameters']['reference_mode'] = 'unknown'
    elif fault == 'wrong_model': payload['generation_segments'][1]['parameters']['model'] = 'other'
    elif fault == 'over_limit':
        payload['generation_segments'][1]['parameters']['duration'] = 19
        payload['generation_segments'][1]['duration_seconds'] = 19
    elif fault == 'duplicate_mode': model['reference_modes'].append(model['reference_modes'][0])
    elif fault == 'string_modes': model['reference_modes'] = 'synthetic-first-last'
    with pytest.raises(ValueError):
        validate_generation_boundaries(payload, board, tmp_path)


@pytest.mark.parametrize("mutation", ["no_authorization", "blank_authorization", "wrong_basis",
    "missing_confirmation", "formal_status", "reviewed", "not_blocked", "missing_blocked",
    "generation_true", "missing_generation_permission", "user_approved", "stale_evidence",
    "missing_evidence", "duration_conflict", "duration_exceeded", "model_mismatch", "mode_mismatch"])
def test_agent_selected_draft_cannot_relax_authority_capability_or_parameter_checks(tmp_path, mutation):
    payload, board = fixture(tmp_path)
    authorized_draft(payload)
    model = payload["selected_video_model"]
    if mutation == "no_authorization": model.pop("authorization_ref")
    elif mutation == "blank_authorization": model["authorization_ref"] = " "
    elif mutation == "wrong_basis": model["selection_basis"] = "user_confirmed"
    elif mutation == "missing_confirmation": model.pop("confirmed_by_user")
    elif mutation == "formal_status": payload["status"] = "confirmed"
    elif mutation == "reviewed": payload["review_status"] = "passed"
    elif mutation == "not_blocked": payload["production_blocked"] = False
    elif mutation == "missing_blocked": payload.pop("production_blocked")
    elif mutation == "generation_true": payload["generation_authorized"] = True
    elif mutation == "missing_generation_permission": payload.pop("generation_authorized")
    elif mutation == "user_approved": payload["user_approved"] = True
    elif mutation == "stale_evidence": (tmp_path / model["capability_evidence"]["path"]).write_text("changed")
    elif mutation == "missing_evidence": model.pop("capability_evidence")
    elif mutation == "duration_conflict": payload["generation_segments"][0]["parameters"] = dict(payload["platform"], duration=8)
    elif mutation == "duration_exceeded": payload["generation_segments"][0]["duration_seconds"] = 19
    elif mutation == "model_mismatch": payload["platform"]["model"] = "other-model"
    elif mutation == "mode_mismatch": payload["platform"]["reference_mode"] = "other-mode"
    with pytest.raises(ValueError):
        validate_generation_boundaries(payload, board, tmp_path)


def test_draft_choice_is_rejected_by_parameter_gate_after_generation_permission_changes(tmp_path):
    payload, board = fixture(tmp_path)
    authorized_draft(payload)
    rows = [dict(source_segment_id="G1", parameters=dict(payload["platform"], duration=9))]
    validate_delivery_parameters(rows, payload, tmp_path)
    payload["generation_authorized"] = True
    with pytest.raises(ValueError):
        validate_delivery_parameters(rows, payload, tmp_path)


def test_correct_endpoint_roles_pass_but_reversed_roles_do_not(tmp_path):
    payload, board = fixture(tmp_path)
    rows = payload["generation_segments"]
    for index in range(1, 3):
        state = f"STATE{index}"
        for row, role in ((rows[index - 1], "end_frame"), (rows[index], "start_frame")):
            next(r for r in row["materials"] if r["state_id"] == state)["role"] = role
    validate_generation_boundaries(payload, board, tmp_path)
    rows[0]["materials"][0]["role"] = "start_frame"
    with pytest.raises(ValueError, match="切点状态参考"):
        validate_generation_boundaries(payload, board, tmp_path)


def test_same_shot_continuous_subranges_can_use_exact_complete_sentence(tmp_path):
    payload, board = fixture(tmp_path)
    payload["generation_segments"] = payload["generation_segments"][:2]
    payload["generation_segments"][1]["source_shot_ids"] = ["S1"]
    board["scenes"][0]["shots"][0]["audio"] = {"dialogue": [{"text": "First complete sentence."}]}
    payload["generation_segments"][1]["same_scene_split"]["source_boundary"] = dict(
        shot_id="S1", field="audio.dialogue.0.text", quote="First complete sentence.")
    validate_generation_boundaries(payload, board, tmp_path)


def test_composite_source_snapshot_keeps_existing_single_artifact_route(tmp_path):
    payload, board = fixture(tmp_path)
    payload.pop("source_storyboard")
    payload["scenes"] = board["scenes"]
    for row in payload["generation_segments"]:
        row.pop("prompt")  # Source mapping snapshot, not the formal manuscript.
    rows = [dict(node_id="node-" + s["segment_id"], source_segment_id=s["segment_id"],
                 source_shot_ids=s["source_shot_ids"], reference_checks=copy.deepcopy(s["materials"]),
                 parameters=dict(payload["platform"], duration=s["duration_seconds"]),
                 continuity=dict(event_id="synthetic-continuous-event", **(
                     {"previous_node_id": "node-" + payload["generation_segments"][index - 1]["segment_id"]}
                     if index else {}))) for index, s in enumerate(payload["generation_segments"])]
    validate_scene_source_mapping(rows, [({}, tmp_path / "composite.json", payload)], tmp_path)


@pytest.mark.parametrize("side", ["source", "delivery"])
def test_cutpoint_reference_cannot_be_scoped_away_from_boundary_shot(tmp_path, side):
    payload, sources, rows = delivery_fixture(tmp_path)
    payload["generation_segments"] = payload["generation_segments"][:2]
    first, second = payload["generation_segments"]
    first["source_shot_ids"] = ["S1", "S2"]
    second["source_shot_ids"] = ["S3"]
    second["same_scene_split"]["source_boundary"] = dict(shot_id="S2", field="cut.exit", quote="Synthetic boundary 2")
    rows = rows[:2]
    rows[0]["source_shot_ids"], rows[1]["source_shot_ids"] = ["S1", "S2"], ["S3"]
    validate_scene_source_mapping(rows, sources, tmp_path)
    target = first["materials"][0] if side == "source" else rows[0]["reference_checks"][0]
    target["source_shot_ids"] = ["S1"]  # Actual exit is S2, not the earlier S1.
    with pytest.raises(ValueError, match="切点"):
        validate_scene_source_mapping(rows, sources, tmp_path)


@pytest.mark.parametrize("mutation", ["unknown_model", "changed_mode", "stale_evidence", "missing_evidence",
    "not_exceeded", "negative", "nan", "bool", "oversized_clip", "bad_boundary", "missing_mapping", "wrong_order"])
def test_no_assumed_capability_or_source_boundary(tmp_path, mutation):
    payload, board = fixture(tmp_path)
    model = payload["selected_video_model"]
    rows = payload["generation_segments"]
    if mutation == "unknown_model": payload.pop("selected_video_model")
    elif mutation == "changed_mode": payload["platform"]["reference_mode"] = "other"
    elif mutation == "stale_evidence": (tmp_path / model["capability_evidence"]["path"]).write_text("changed")
    elif mutation == "missing_evidence": model.pop("capability_evidence")
    elif mutation == "not_exceeded": model["max_duration_seconds"] = 60
    elif mutation == "negative": model["max_duration_seconds"] = -1
    elif mutation == "nan": model["max_duration_seconds"] = float("nan")
    elif mutation == "bool": model["max_duration_seconds"] = True
    elif mutation == "oversized_clip": rows[0]["duration_seconds"] = 19
    elif mutation == "bad_boundary": rows[1]["same_scene_split"]["source_boundary"]["quote"] = "Invented event"
    elif mutation == "missing_mapping": rows[1].pop("source_shot_ids")
    elif mutation == "wrong_order": rows.reverse()
    with pytest.raises(ValueError):
        validate_generation_boundaries(payload, board, tmp_path)


@pytest.mark.parametrize("mutation", ["environment_only", "wrong_state", "different_image", "one_side_missing"])
def test_reused_room_picture_is_not_cutpoint_evidence(tmp_path, mutation):
    payload, board = fixture(tmp_path)
    ref = payload["generation_segments"][0]["materials"][0]
    if mutation == "environment_only": ref["role"] = "layout"
    elif mutation == "wrong_state": ref["state_id"] = "BASE-ROOM"
    elif mutation == "different_image": ref["sha256"] = "f" * 64
    elif mutation == "one_side_missing": payload["generation_segments"][1]["materials"] = []
    with pytest.raises(ValueError, match="切点状态参考"):
        validate_generation_boundaries(payload, board, tmp_path)


def test_true_source_event_boundary_needs_no_model_limit_or_cutpoint_image(tmp_path):
    payload, board = fixture(tmp_path)
    payload.pop("selected_video_model")
    for row in payload["generation_segments"][1:]:
        row["same_scene_split"]["reason"] = "event_complete"
        row.pop("continuity")
        row["materials"] = []
    assert validate_generation_boundaries(payload, board, tmp_path)["segment_count"] == 3


def test_cross_scene_staging_only_checks_declared_carryover(tmp_path):
    payload, board = fixture(tmp_path)
    left, right = payload["generation_segments"][:2]
    payload["generation_segments"] = [left, right]
    right.pop("same_scene_split")
    right.pop("continuity")
    room = board["scenes"][0]
    room["space_rules"] = {"subject_positions": "Courier stands at the door."}
    board["scenes"].append({"scene_id": "STREET", "shots": [room["shots"].pop(1)],
                            "space_rules": {"subject_positions": "Courier enters a parked car."}})
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 0

    carryover = {"from_segment_id": "G1", "permitted_change": "The courier moves from the door to the car."}
    right["physical_continuity"] = carryover
    with pytest.raises(ValueError, match="未列出任何实际继承的状态"):
        validate_generation_boundaries(payload, board, tmp_path)
    carryover["visibility"] = dict(status="no_visual_needed", previous_state="Same jacket is visible at the door.",
                                  current_state="Same jacket is visible at the car.",
                                  basis="The source shows the same jacket on both sides of the cut.")
    validate_generation_boundaries(payload, board, tmp_path)
    carryover["from_segment_id"] = "G0"
    with pytest.raises(ValueError, match="独立接缝检查"):
        validate_generation_boundaries(payload, board, tmp_path)


@pytest.mark.parametrize("write_only_second", [False, True])
def test_redframe_checks_cross_scene_action_before_writing(tmp_path, write_only_second):
    payload, board = fixture(tmp_path)
    bind_redframe_capability(tmp_path, payload, list(range(4, 19)))
    left, right, third = payload["generation_segments"]
    payload["generation_segments"] = [left, right]
    right.pop("same_scene_split")
    right.pop("continuity")
    for row in (left, right):
        row.update(materials=[], target_edit_duration_seconds=9,
                   prompt='0–9秒 Synthetic action.', shot_durations=[9])
    indoors = board["scenes"][0]
    outside_shot, third_shot = indoors["shots"][1:]
    indoors["shots"] = indoors["shots"][:1]
    indoors["shots"][0]["take"] = {"end": "Right hand pushes the door; left foot is over the threshold."}
    outside_shot["take"] = {"start": "Right hand stays on the door; left foot comes down outside."}
    board["scenes"].append({"scene_id": "STREET", "shots": [outside_shot]})
    sources = [({}, tmp_path / "board.json", board), ({}, tmp_path / "video.json", payload)]
    drafts = [dict(node_id=row["segment_id"], source_segment_id=row["segment_id"], prompt=row["prompt"],
                   source_shot_ids=row["source_shot_ids"], duration_bounds=[4, 18],
                   parameters=dict(payload["platform"], duration=9)) for row in (left, right)]
    if write_only_second:
        drafts = drafts[1:]

    def preflight():
        return validate_scene_source_mapping(drafts, sources, tmp_path, check_submitted_body=True,
                                             delivery_platform="redframe")

    model = payload.pop("selected_video_model")
    with pytest.raises(ValueError, match="G1→G2 缺跨场动作接续判断"):
        preflight()
    payload["selected_video_model"] = model
    review = dict(from_segment_id="G1", decision="action_continues", basis="The step continues across the cut.",
                  previous_source=dict(shot_id="S1", field="take.end", quote="left foot is over the threshold"),
                  current_source=dict(shot_id="S2", field="take.start", quote="left foot comes down outside"))
    right["cross_scene_continuity"] = review
    with pytest.raises(ValueError, match="须核对并记录前段尾态与后段开场动作"):
        preflight()
    right["physical_continuity"] = dict(from_segment_id="G1", permitted_change="Camera passes to the outside.",
        action=dict(status="no_visual_needed", previous_state="Right hand pushes; left foot is in the air.",
                    current_state="Right hand stays on the door; left foot lands.",
                    basis="The two adapted prompts preserve the same step and hand contact."))
    assert preflight() == {}
    assert validate_generation_boundaries(payload, board, tmp_path)["cross_scene_boundaries_checked"] == 1

    review["current_source"]["quote"] = "left hand pushes"
    with pytest.raises(ValueError, match="不在准确导演字段原文中"):
        preflight()
    outside_shot["take"]["start"] = "An hour later, the courier sits in a parked car."
    review.update(decision="new_action_or_time_jump", basis="An hour has passed.",
                  current_source=dict(shot_id="S2", field="take.start", quote="An hour later"))
    right.pop("physical_continuity")
    assert preflight() == {}

    third.pop("same_scene_split")
    third.pop("continuity")
    third.update(materials=[], target_edit_duration_seconds=9,
                 prompt='0–9秒 Synthetic action.', shot_durations=[9])
    payload["generation_segments"].append(third)
    board["scenes"].append({"scene_id": "OFFICE", "shots": [third_shot]})
    with pytest.raises(ValueError, match="G2→G3 缺跨场动作接续判断"):
        preflight()
    if not write_only_second:
        drafts.pop()
        assert preflight() == {}


def test_new_topic_keeps_actor_positions_bound_to_real_inputs(tmp_path):
    payload, board = fixture(tmp_path)
    board["scenes"][0]["space_rules"] = {"subject_positions": "Two actors face across a table."}
    left, right = payload["generation_segments"][:2]
    payload["generation_segments"] = [left, right]
    right["same_scene_split"]["reason"] = "event_complete"
    with pytest.raises(ValueError, match="G1→G2 缺人物"):
        validate_generation_boundaries(payload, board, tmp_path)
    assert validate_generation_boundaries(
        payload, board, tmp_path, require_physical=False,
    )["same_scene_boundaries_checked"] == 1

    previous, current = "a" * 64, "b" * 64
    right["physical_continuity"] = dict(
        from_segment_id="G1", permitted_change="Only the topic changes.",
        positions=dict(status="visual_reference", previous_state="Actors face across the table.",
                       current_state="Actors face across the table.", basis="Same seats under reverse angle.",
                       previous_sha256s=[previous], current_sha256s=[current],
                       previous_observation="Both actors and separate benches are visible.",
                       current_observation="Both actors are still on their respective benches."),
    )
    left["materials"] = [dict(path="seats-a.png", sha256=previous, roles=["layout"], physical_scope=["positions"])]
    right["materials"] = [dict(path="table-only.png", sha256=current, roles=["layout"], physical_scope=["props"])]
    with pytest.raises(ValueError, match="positions 缺 G2"):
        validate_generation_boundaries(payload, board, tmp_path)
    right["materials"][0] = dict(path="seats-b.png", sha256=current, roles=["layout"], physical_scope=["positions"])
    assert validate_generation_boundaries(payload, board, tmp_path)["same_scene_boundaries_checked"] == 1

    delivered = [
        dict(source_segment_id=row["segment_id"], node_id=f"N{n}", source_shot_ids=row["source_shot_ids"],
             reference_checks=[dict(row["materials"][0], kind="image")])
        for n, row in enumerate((left, right))
    ]
    assert validate_delivery_cutpoints(delivered, [left, right]) == {}
    right["materials"][0]["roles"] = ["end_frame"]
    delivered[1]["reference_checks"][0]["roles"] = ["end_frame"]
    with pytest.raises(ValueError, match="positions .* G2"):
        validate_generation_boundaries(payload, board, tmp_path)
    with pytest.raises(ValueError, match="positions .* G2"):
        validate_delivery_cutpoints(delivered, [left, right])
    right["materials"][0]["roles"] = ["start_frame"]
    delivered[1]["reference_checks"][0]["roles"] = ["start_frame"]
    validate_generation_boundaries(payload, board, tmp_path)
    assert validate_delivery_cutpoints(delivered, [left, right]) == {}
    delivered[1]["reference_checks"] = []
    with pytest.raises(ValueError, match="positions 缺 G2"):
        validate_delivery_cutpoints(delivered, [left, right])


def test_execution_limit_requires_actual_evidence_not_vague_safer_claim(tmp_path):
    payload, board = fixture(tmp_path)
    for row in payload["generation_segments"][1:]:
        row["same_scene_split"]["reason"] = "execution_limit"
    with pytest.raises(ValueError, match="限制核验"):
        validate_generation_boundaries(payload, board, tmp_path)


def delivery_fixture(tmp_path):
    payload, board = fixture(tmp_path)
    sources = [(dict(artifact_id="P"), tmp_path / "prompt.json", payload),
               (dict(artifact_id="B"), tmp_path / "board.json", board)]
    rows = [dict(node_id="node-" + s["segment_id"], source_segment_id=s["segment_id"],
                 source_shot_ids=s["source_shot_ids"], reference_checks=copy.deepcopy(s["materials"]),
                 parameters=dict(payload["platform"], duration=s["duration_seconds"]),
                 continuity=dict(event_id="synthetic-continuous-event", **(
                     {"previous_node_id": "node-" + payload["generation_segments"][index - 1]["segment_id"]}
                     if index else {}))) for index, s in enumerate(payload["generation_segments"])]
    return payload, sources, rows


@pytest.mark.parametrize("mutation", ["invent_new_event", "wrong_previous_node", "reverse_order"])
def test_delivery_cannot_relabel_source_continuation_to_skip_native_boundary_gate(tmp_path, mutation):
    payload, sources, rows = delivery_fixture(tmp_path)
    if mutation == "invent_new_event": rows[1]["continuity"] = {"event_id": "unrelated-event"}
    elif mutation == "wrong_previous_node": rows[1]["continuity"]["previous_node_id"] = "OTHER"
    else: rows.reverse()
    with pytest.raises(ValueError, match="实际交付前驱"):
        validate_scene_source_mapping(rows, sources, tmp_path)


def test_partial_delivery_does_not_require_reuploading_omitted_predecessor(tmp_path):
    payload, sources, rows = delivery_fixture(tmp_path)
    validate_scene_source_mapping([rows[1]], sources, tmp_path)


@pytest.mark.parametrize("mutation", [None, "remove_reason", "omit_director", "wrong_source", "omit_actual_cutpoint"])
def test_canvas_source_gate_cannot_skip_boundary_or_actual_inputs(tmp_path, mutation):
    payload, sources, rows = delivery_fixture(tmp_path)
    if mutation == "remove_reason": payload["generation_segments"][1].pop("same_scene_split")
    elif mutation == "omit_director": payload.pop("source_storyboard")
    elif mutation == "wrong_source": rows[1]["source_segment_id"] = "OTHER"
    elif mutation == "omit_actual_cutpoint": rows[1]["reference_checks"] = []
    if mutation is None:
        validate_scene_source_mapping(rows, sources, tmp_path)
    else:
        with pytest.raises(ValueError):
            validate_scene_source_mapping(rows, sources, tmp_path)


def test_command_rejects_historical_ad_hoc_format_without_rewriting_files(tmp_path, capsys):
    prompt, board = tmp_path / "prompt.json", tmp_path / "board.json"
    prompt.write_text(json.dumps({"video_segments": [{"video_id": "V01", "duration_seconds": 11}]}))
    board.write_text(json.dumps(fixture(tmp_path)[1]))
    before = prompt.read_bytes()
    assert main(["--project", str(tmp_path), "--prompt", str(prompt), "--storyboard", str(board)]) == 1
    assert "历史专用分段格式" in capsys.readouterr().out
    assert prompt.read_bytes() == before
