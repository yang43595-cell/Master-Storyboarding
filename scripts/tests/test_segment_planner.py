"""Seedance segment packing regressions using portable director inputs."""
import json

import pytest

from scripts import video_prompt_package as cli
from scripts.core.segment_planner import classify_boundary, plan_segments


def scene(scene_id, durations):
    return {"scene_id": scene_id, "shots": [
        {"shot_id": f"{scene_id}-{i:03}", "rhythm": f"约{seconds}秒｜自然节奏",
         "cut": {"exit": "切出", "handoff": "切入下一镜"}, "action": "看向对方"}
        for i, seconds in enumerate(durations, 1)
    ]}


def test_full_film_preserves_timing_and_performance_before_segment_count():
    # R02 rhythms, with one extra second on the first reaction for the 92.7 s case.
    scenes = [scene(f"S{i:02}", times) for i, times in enumerate((
        [5.5, 3], [5, 4, 5.8, 5.5, 2.7], [7.5, 8.2, 1.8, 4.5, 3.5],
        [4.5, 4, 3], [3.2, 3.8, 3.8, 2, 2.8], [2.6, 2.4, 3.6],
    ), 1)]
    for shot in scenes[3]["shots"][:-1]:
        shot["cut"]["handoff"] = "借起幅动接动"
    for shot in scenes[4]["shots"][:-1]:
        shot.update(action="配料、搅拌、刷涂", cut={"handoff": "动作匹配"})
    scenes[4]["shots"][-1]["cut"]["handoff"] = "略过约十五分钟静待敷膜"
    sid = "S06-001"
    supplements = [{"artifact_id": "SUP-02", "quality_evidence": {"uses": [{
        "roles": ["state_reference"], "entity_ids": ["妈妈"], "state_id": "成膜态",
        "source_shot_ids": ["S05-005", sid],
    }]}}]
    result = plan_segments({"scenes": scenes}, supplements=supplements)
    segments = result["segments"]
    grouped = [s["source_shots"] for s in segments]
    durations = [s["suggested_duration_seconds"] for s in segments]
    covered = sum(grouped, [])
    assert sum(durations) == pytest.approx(92.7)
    assert covered == [s["shot_id"] for sc in scenes for s in sc["shots"]]
    assert len(set(covered)) == len(covered) == 23
    seconds = {s["shot_id"]: float(s["rhythm"][1:].split("秒")[0]) for sc in scenes for s in sc["shots"]}
    assert durations == pytest.approx([sum(seconds[k] for k in group) for group in grouped])
    assert any(all(s["shot_id"] in group for s in scenes[3]["shots"]) for group in grouped)
    product = next(i for i, group in enumerate(grouped) if "S05-005" in group)
    assert all(s["shot_id"] in grouped[product] for s in scenes[4]["shots"])
    assert grouped[product][-1] == "S05-005" and grouped[product + 1][0] == sid
    assert segments[product]["cut_reason"] == "time_ellipsis"
    assert 4 <= len(segments) <= 6
    assert sum(any(k.startswith(("S01", "S02", "S03")) for k in group) for group in grouped) <= 3


def test_inferred_and_explicit_outgoing_cut():
    sc = scene("S01", [10, 8, 6, 6, 5])
    sc["shots"][2]["cut"]["exit"] = "完整动作收尾"
    def segments():
        return plan_segments({"scenes": [sc]})["segments"]
    first, last = segments()
    assert [first["suggested_duration_seconds"], last["suggested_duration_seconds"]] == [24, 11]
    assert (first["hint_source"], first["cut_reason"]) == ("inferred", "event_complete")
    sc["shots"][1]["cut"]["cut_hints"] = ["reaction_landed"]
    first, last = segments()
    assert first["source_shots"][-1] == "S01-002"
    assert (first["hint_source"], first["cut_reason"]) == ("explicit", "reaction_landed")


@pytest.mark.parametrize("times,hints,shot,reason", [
    ([31], [], "S01-001", "shot_exceeds_max_duration"),
    ([3, 8], ["time_ellipsis"], "S01-001", "no_legal_partition"),
    ([28, 3], [], "S01-002", "no_legal_partition"),
])
def test_impossible_plans(times, hints, shot, reason):
    sc = scene("S01", times)
    sc["shots"][0]["cut_hints"] = hints
    result = plan_segments({"scenes": [sc]})
    assert result["segments"] == []
    assert (result["diagnostics"][0]["shot_id"], result["diagnostics"][0]["reason"]) == (shot, reason)


@pytest.mark.parametrize("use_supplements", [False, True])
def test_state_conflicts_are_entity_scoped(use_supplements):
    sc = scene("S", [8, 8])
    supplements = []
    for i, shot in enumerate(sc["shots"]):
        state = {"state_id": f"state-{i}", "source_shot_ids": [shot["shot_id"]], "entity_id": "face"}
        if use_supplements:
            supplements.append({"artifact_id": f"SUP-{i}", "quality_evidence": {"uses": [
                {**state, "roles": ["state_reference"], "entity_ids": ["face"]}]}})
        else:
            sc.setdefault("scene_states", []).append(state)
    result = plan_segments({"scenes": [sc]}, supplements=supplements)["segments"]
    assert len(result) == 2 and result[0]["cut_reason"] == "state_change"
    if use_supplements:
        supplements[1]["quality_evidence"]["uses"][0]["entity_ids"] = ["door"]
    else:
        sc["scene_states"][1]["entity_id"] = "door"
    assert len(plan_segments({"scenes": [sc]}, supplements=supplements)["segments"]) == 1


def test_dense_cuts_and_product_actions_warn_without_blocking():
    sc = scene("S", [0.5] * 10)
    for i, shot in enumerate(sc["shots"]):
        shot["required_visuals"] = [{"action_reference": {"product_ast_id": "AST-1", "action_key": f"mix-{i}"}}]
    result = plan_segments({"scenes": [sc]})
    assert not result["diagnostics"]
    segment, = result["segments"]
    assert len(segment["soft_warnings"]) == 2
    assert segment["suggested_duration_seconds"] == 5


@pytest.mark.parametrize("hint", [None, "action_continues", "intercut", "nested_intercut"])
def test_corridor_and_office_split_unless_explicitly_intercut(hint):
    corridor, office = scene("S01", [10]), scene("S02", [15])
    left, right = corridor["shots"][0], office["shots"][0]
    left["source_asset_requirement_ids"] = ["AST-LOC-CORRIDOR"]
    right["source_asset_requirement_ids"] = ["AST-LOC-OFFICE"]
    if hint == "nested_intercut":
        left["cut"]["cut_hints"] = ["intercut"]
    elif hint:
        left["cut_hints"] = [hint]
    result = plan_segments({"scenes": [corridor, office]})
    assert not result["diagnostics"]
    assert [seg["suggested_duration_seconds"] for seg in result["segments"]] == (
        [25] if hint in {"intercut", "nested_intercut"} else [10, 15])


@pytest.mark.parametrize("durations,options", [([2, 10], [[12]]), ([5, 2, 5], [[5, 7], [7, 5]])])
def test_short_space_transitions_still_have_a_legal_partition(durations, options):
    scenes = [scene(f"S{i}", [seconds]) for i, seconds in enumerate(durations)]
    result = plan_segments({"scenes": scenes})
    assert not result["diagnostics"]
    assert [seg["suggested_duration_seconds"] for seg in result["segments"]] in options
    assert [sid for seg in result["segments"] for sid in seg["source_shots"]] == [
        sc["shots"][0]["shot_id"] for sc in scenes]


def test_action_chain_stays_together_within_limit():
    sc = scene("S", [8, 10, 14])
    left, right = sc["shots"][1:]
    left.update(action="蹭膜", cut={"handoff": "动作匹配"})
    right["action"] = "见手背留膜"
    assert [seg["suggested_duration_seconds"] for seg in plan_segments({"scenes": [sc]})["segments"]] == [8, 24]


@pytest.mark.parametrize("duration,warning", [(6, True), (6.25, False)])
def test_density_warning_at_point_32_cuts_per_second(duration, warning):
    segment, = plan_segments({"scenes": [scene("S", [2, 2, duration - 4])]})["segments"]
    assert bool(segment["soft_warnings"]) is warning


def test_scope_refresh_uses_temporal_evidence_and_action_handoff():
    sc = scene("S01", [8, 8])
    next_scene = scene("S02", [8])
    left, middle = sc["shots"]
    right, = next_scene["shots"]
    left["cut"]["handoff"] = "等待十分钟后再擦洗"
    middle["cut"]["handoff"] = "借起幅连续动势接入下一场"
    ctx = {"shots_ordered": [left, middle, right], "shot_by_id": {s["shot_id"]: s for s in [left, middle, right]},
           "shot_scene": {s["shot_id"]: container for container in [sc, next_scene] for s in container["shots"]}}
    pkg = {"generation_segments": [{"segment_id": f"SEG-{i}", "source_shots": [s["shot_id"]]}
                                   for i, s in enumerate(ctx["shots_ordered"])]}
    cli._refresh_scope_and_continuity(ctx, pkg)
    _, second, third = pkg["generation_segments"]
    assert second["same_scene_split"]["reason"] == "time_ellipsis"
    assert second["same_scene_split"]["source_boundary"]["field"] == "cut.handoff"
    assert third["cross_scene_continuity"]["decision"] == "action_continues"
    assert third["cross_scene_continuity"]["previous_source"]["quote"] == middle["cut"]["handoff"]


@pytest.mark.parametrize("reason", ["time_ellipsis", "state_change"])
def test_put_and_formal_validation_share_the_planner_hard_cut(tmp_path, monkeypatch, reason):
    from scripts.core.boundary_rules import validate_generation_boundaries

    sc = scene("S01", [5, 5])
    board = {"scenes": [sc]}
    left, right = sc["shots"]
    if reason == "time_ellipsis":
        left["cut"]["cut_hints"] = ["time_ellipsis"]
    else:
        sc["scene_states"] = [{"entity_id": "TABLE", "state_id": state, "source_shot_ids": [shot["shot_id"]]}
                              for shot, state in ((left, "EMPTY"), (right, "OCCUPIED"))]
    ids = [left["shot_id"], right["shot_id"]]
    assert len(plan_segments(board)["segments"]) == 2
    monkeypatch.setattr(cli, "_context", lambda _: {"storyboard": board, **cli._shot_index(board)})
    input_path = tmp_path / "segment.json"
    segment = {"segment_id": "SEG-01", "source_shots": ids, "duration_seconds": 10, "prompt": "她放下杯子。"}
    input_path.write_text(json.dumps(segment))
    package = tmp_path / "video.json"
    package.write_text('{"generation_segments":[]}')
    with pytest.raises(SystemExit, match=reason):
        cli.main(["put-segment", "--project", str(tmp_path), "--package", package.name, "--input", str(input_path)])
    assert json.loads(package.read_text())["generation_segments"] == []
    with pytest.raises(ValueError, match=reason):
        validate_generation_boundaries({"schema_version": "2.0", "generation_segments": [segment]}, board, tmp_path,
                                       enforce_hard_cuts=True)


def test_long_continuous_action_keeps_authored_evidence_and_adds_no_unsupported_checks(tmp_path, monkeypatch):
    sc = scene("S01", [18, 18])
    left, right = sc["shots"]
    left["cut"]["cut_hints"] = ["action_continues"]
    board = {"scenes": [sc]}
    ids = [left["shot_id"], right["shot_id"]]
    image = {"artifact_id": "SUP-01", "revision": "R01", "path_or_url": "relation.png",
             "checksum": "a" * 64, "quality_evidence": {"source_shot_ids": ids}}
    ctx = {"project": tmp_path, "storyboard": board, "manifest": {"artifacts": []}, "kickoff": {},
           "ready_assets": {}, "supplements": {"SUP-01": image}, "product_pack": None, **cli._shot_index(board)}
    monkeypatch.setattr(cli, "_context", lambda _: ctx)
    package = tmp_path / "video.json"
    package.write_text('{"generation_segments":[]}')
    input_path = tmp_path / "segment.json"
    args = ["put-segment", "--project", str(tmp_path), "--package", package.name, "--input", str(input_path)]
    for i, shot in enumerate(ids, 1):
        segment = {"segment_id": f"SEG-0{i}", "source_shots": [shot], "duration_seconds": 18,
                   "prompt": "她稳住杯子。", "materials": [{"ref": "SUP-01", "physical_scope": ["props"]}]}
        input_path.write_text(json.dumps(segment))
        assert cli.main(args) == 0
    last = json.loads(package.read_text())["generation_segments"][-1]
    assert "same_scene_split" not in last and "physical_continuity" not in last
    segment["same_scene_split"] = {"from_segment_id": "SEG-01", "state_id": "CUP"}
    input_path.write_text(json.dumps(segment))
    with pytest.raises(SystemExit, match="state_reference"):
        cli.main(args)
    assert json.loads(package.read_text())["generation_segments"][-1] == last
    del segment["same_scene_split"]
    continuity = {"previous_segment_id": "SEG-01", "boundary": {"state_id": "CUP", "description": "右手握杯"}}
    segment["continuity"] = continuity
    input_path.write_text(json.dumps(segment))
    assert cli.main(args) == 0
    last = json.loads(package.read_text())["generation_segments"][-1]
    assert last["continuity"] == continuity
    assert last["materials"][0]["physical_scope"] == ["props"]


def test_cli_plan_outline_short_target_override_and_fractional_write(tmp_path, monkeypatch, capsys):
    scenes = [scene("S01", [5.3]), scene("S02", [5.4])]
    shots = [sc["shots"][0] for sc in scenes]
    for row in shots:
        row["source_asset_requirement_ids"] = ["AST-LOC-SAME-ROOM"]
    ids = [s["shot_id"] for s in shots]
    ctx = {"project": tmp_path, "storyboard": {"scenes": scenes}, "ready_assets": {}, "manifest": {"artifacts": []},
           "dir_entry": {"revision": "R02", "artifact_id": "DIR"}, "kickoff": {}, "product_pack": None,
           "supplements": {}, "shots_ordered": shots, "shot_by_id": dict(zip(ids, shots)),
           "shot_scene": dict(zip(ids, scenes))}
    monkeypatch.setattr(cli, "_context", lambda _: ctx)
    project = ["--project", str(tmp_path)]
    assert cli.main(["outline", *project]) == 0
    recommended, = json.loads(capsys.readouterr().out)["recommended_segments"]
    assert recommended["source_shots"] == ids
    output = tmp_path / "plan.json"
    args = ["plan-acts", *project, "--target-duration", "8", "--output", str(output)]
    assert cli.main(args) == 0
    assert json.loads(output.read_text())["total_segments"] == 2
    assert cli.main([*args, "--max-duration", "30"]) == 0
    planned, = json.loads(output.read_text())["acts"][0]["segments"]
    assert {key: planned[key] for key in recommended} == recommended
    assert planned["scene_ids"] == ["S01", "S02"]
    segment = tmp_path / "input.json"
    segment.write_text(json.dumps({"segment_id": "SEG-01", "source_shots": ids,
                                    "duration_seconds": 10.7, "prompt": "妈妈望向女儿。"}))
    package = tmp_path / "video.json"
    package.write_text('{"generation_segments":[]}')
    assert cli.main(["put-segment", *project, "--input", str(segment), "--package", str(package)]) == 0
    built, = json.loads(package.read_text())["generation_segments"]
    assert built["shot_durations"] == [5.3, 5.7]
    assert built["target_edit_duration_seconds"] == 10.7
    assert built["parameters"]["duration_seconds"] == 11


@pytest.mark.parametrize("handoff,dialogue,reason", [
    ("切", "你同意吗？", "question_answer"),
    ("抢切打断", "这……", "interruption"),
    ("借起幅连续动势", "", "action_continues"),
])
def test_protected_performance_seams(handoff, dialogue, reason):
    sc = scene("S01", [10, 8, 6, 11])
    left, right = sc["shots"][1:3]
    left.update(audio={"dialogue": [{"text": dialogue}]}, cut={"exit": "", "handoff": handoff})
    right["audio"] = {"dialogue": [{"text": "我同意。"}]}
    assert classify_boundary(left, right).reason == reason
    groups = plan_segments({"scenes": [sc]})["segments"]
    assert any(left["shot_id"] in g["source_shots"] and right["shot_id"] in g["source_shots"] for g in groups)


def test_wait_in_outgoing_action_is_only_one_boundary():
    sc = scene("S01", [5, 5, 6])
    sc["shots"][1]["action"] = "等待十五分钟"
    result = plan_segments({"scenes": [sc]})
    assert [s["suggested_duration_seconds"] for s in result["segments"]] == [10, 6]


def test_one_shot_cannot_carry_two_conflicting_face_states():
    sc = scene("S01", [10])
    for state in ("wet", "dry"):
        sc.setdefault("scene_states", []).append({"source_shot_ids": ["S01-001"],
                                                  "entity_id": "face", "state_id": state})
    assert plan_segments({"scenes": [sc]}) == {
        "segments": [], "diagnostics": [{"shot_id": "S01-001", "reason": "conflicting_visual_states"}],
    }
