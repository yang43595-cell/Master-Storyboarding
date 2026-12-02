"""Offline acceptance for local patch commands and creative canvas revision reuse."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from scripts.core import agent_acceptance, artifacts, revision_control as rc
from scripts.core.io import read_json, sha256_file, write_json
from scripts.core.project_state import load_project_state, write_project_state
from test_formal_package_submission import video_project

REPO = Path(__file__).resolve().parents[2]


def patch_cli(project, command, patch, *flags):
    start = time.perf_counter()
    result = subprocess.run([sys.executable, str(REPO / 'scripts' / (command + '.py')), 'patch-revision',
                             '--project', str(project), '--out', 'rework/' + command + '.json', '--revision', 'R02',
                             '--auto-accept', '--reason', '局部表演调整', '--observation', '已复核动作与两镜交接',
                             '--patch-json', '-', *flags], input=json.dumps(patch), text=True, capture_output=True)
    return result, time.perf_counter() - start


def setup_project(project, *, v2=False):
    video = video_project(project)
    agent_acceptance.register_workflow_authorization(
        project, authorization_id="REWORK", authorization_ref="synthetic fixture approval",
        skills=["storyboard-planner", "voiceover-to-video-script"])
    write_json(project / "00_项目管理/project_request.json", {"kickoff": {
        "decision_ref": "offline fixture", "creation": {"workflow": "creative"}, "product": {"mode": "none"},
        "canvas": {"platform": "redframe", "model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p",
                   "canvas_title": "进行中/拒绝/无产品", "target_project_id": "offline",
                   "target_url": "https://example.invalid/#/workspace?canvasId=offline"},
        "image_generation": {"provider": "redframe", "model": "Seedream 5.0 Pro", "fee_scope": "existing_quota",
                             "reference_upload_authorized": True, "scope": "required_assets_and_supplements",
                             "authorization_ref": "offline fixture"}}})
    write_json(project / "04_资产/资产需求调整.json", dict(added=[], excluded={}, replaced={}, image_decisions={
        "source_revision": "R01", "items": {"AST-CHAR-A": {"image_decision": "无需独立图", "image_reason": "离线文字样例"}}}))
    state = load_project_state(project)
    state["next_stage"] = "voiceover-to-video-script"
    write_project_state(project, state)
    board = read_json(project / "B.json")
    board["revision"] = video["source_storyboard"]["revision"] = "R01"
    if v2:
        from scripts import video_prompt_package as vp
        capability = project / "capability.json"
        write_json(capability, {"model": {"type": "video", "providerId": "volcengineArkVideo",
            "modelId": "doubao-seedance-2-5-260628", "label": "Doubao Seedance 2.5",
            "mode": [["imageReference:30", "videoReference:10"]],
            "durationResolutionMap": [{"resolution": ["480p"], "duration": list(range(4, 31))}]}})
        video.update(schema_version="2.0", kind="video.prompt", generation_authorized=False,
                     selected_video_model={"id": "Seedance 2.5", "entry_point": "redframe_canvas",
                     "platform": "redframe", "reference_mode": "reference", "confirmed_by_user": True,
                     "min_duration_seconds": 4, "max_duration_seconds": 30,
                     "capability_evidence": {"path": capability.name, "sha256": sha256_file(capability),
                     "locator": "model.durationResolutionMap", "checked_at": "2026-01-01T00:00:00Z"}})
        for segment in video["generation_segments"]:
            segment.update(source_shots=segment.pop("source_shot_ids"), title=segment["segment_id"],
                           duration_seconds=5, shot_durations=[5], target_edit_duration_seconds=5,
                           parameters=dict(model="Seedance 2.5", reference_mode="reference", aspect_ratio="9:16",
                                           resolution="480p", duration_seconds=5), materials=[])
            segment["source_audio"] = [{"shot_id": segment["source_shots"][0],
                "dialogue": next(sc["shots"][0]["audio"]["dialogue"] for sc in board["scenes"]
                                 if sc["shots"][0]["shot_id"] == segment["source_shots"][0])}]
        vp._refresh_scope_and_continuity(vp._shot_index(board), video)
    write_json(project / "B.json", board)
    write_json(project / "P-OLD.json", video)
    manifest = artifacts.load_manifest(project)
    for entry in manifest["artifacts"]:
        if entry["artifact_id"] in {"B", "P-OLD"}:
            entry.update(revision="R01", checksum=sha256_file(project / entry["path_or_url"]))
    write_json(project / artifacts.MANIFEST_PATH, manifest)
    return board, video


@pytest.mark.parametrize("v2", [False, True], ids=["legacy", "v2"])
def test_patch_revisions_one_command_and_doctor(tmp_path, v2):
    board, video = setup_project(tmp_path, v2=v2)
    shot = {**board["scenes"][0]["shots"][0], "purpose": "强调角色的决定"}
    seg = {**video["generation_segments"][0], "prompt": video["generation_segments"][0]["prompt"] + " 她收回视线。"}
    for command, patch, artifact, baseline in [
        ("director_package", {"shots": [{"scene_id": "S01", "shot": shot}]}, "DIR-R02", "B"),
        ("video_prompt_package", seg, "VID-R02", "P-OLD"),
    ]:
        if command.startswith("video"):
            check = tmp_path / "visual-check.json"
            write_json(check, dict(request_id="VS-001", source_shot_ids=["S01-010", "S02-010"],
                                   decision="no_supplement", observation="合成测试，两镜位置清楚，均无补图需求"))
            subprocess.run([sys.executable, "scripts/visual_stage_cli.py", "save-check", "--project", str(tmp_path),
                            "--input", str(check)], cwd=REPO, capture_output=True, text=True, check=True)
            rc.open_change(tmp_path, change_id="PENDING", tier="T1", logical_ids=["video.prompt"],
                           reason="上游已更新", authorization_id="REWORK")
        result, elapsed = patch_cli(tmp_path, command, patch)
        assert result.returncode == 0, result.stderr + result.stdout
        receipt = json.loads(result.stdout)
        assert receipt["accepted"] and elapsed < 2.0
        print(f"{command} patch-revision {elapsed:.3f}s")
        state = load_project_state(tmp_path)
        manifest = {r["artifact_id"]: r for r in artifacts.load_manifest(tmp_path)["artifacts"]}
        assert manifest[baseline]["status"] == "superseded"
        assert artifact in state["current_artifacts"] and baseline not in state["current_artifacts"]
        assert artifacts.artifact_is_adopted(manifest[artifact], state, tmp_path)
        assert manifest[artifact]["checksum"] == sha256_file(tmp_path / receipt["package"])
        change = rc.show_change(tmp_path)
        assert change["active_change"] is None and change["history"][-1]["status"] == "completed"
        revised = read_json(tmp_path / receipt["package"])
        if command.startswith("director"):
            assert receipt["change_id"] == "CHG-DIR-R02"
            assert revised["scenes"][0]["shots"][0] == shot
            assert revised["scenes"][1] == board["scenes"][1]
        else:
            assert receipt["change_id"] == "PENDING"
            assert revised["source_storyboard"]["artifact_id"] == "DIR-R02"
            assert revised["generation_segments"] == [seg, video["generation_segments"][1]]
            observations = read_json(tmp_path / receipt["self_check"])["segment_observations"]
            assert "继承" in observations["G-02"] and observations["G-01"] == "已复核动作与两镜交接"
    doctor = subprocess.run([sys.executable, "scripts/stage_context_cli.py", "doctor", "--project", str(tmp_path)],
                            cwd=REPO, check=True, capture_output=True, text=True)
    diagnosis = json.loads(doctor.stdout)
    assert diagnosis["storyboard_diagnostics"]["artifact_id"] == "DIR-R02"
    assert not diagnosis["actionable_fixes"]
    assert diagnosis["ok"] and not diagnosis["blockers"] and not diagnosis["stale_artifacts"]
    assert all(row["exists"] and row["checksum_ok"] for row in diagnosis["artifacts"])
    assert not diagnosis["active_change"] and all(t["state"] == "committed" for t in diagnosis["transactions"])


@pytest.mark.parametrize("command", ["director_package", "video_prompt_package"])
def test_bad_patch_leaves_no_candidate_or_change(tmp_path, command):
    board, video = setup_project(tmp_path)
    if command.startswith("director"):
        shot = copy.deepcopy(board["scenes"][0]["shots"][0])
        del shot["camera"]
        patch = {"shots": [{"scene_id": "S01", "shot": shot}]}
    else:
        patch = copy.deepcopy(video["generation_segments"][0])
        patch["source_audio"][0]["text"] = "她必须在这一秒内说完这整段明显超出正常人自然语速的台词。"
        patch["duration_seconds"] = 1
    before = {p: p.read_bytes() for p in (tmp_path / "00_项目管理").glob("*.json")}
    result, _ = patch_cli(tmp_path, command, patch)
    assert result.returncode != 0 and ("camera" in result.stderr or "语速" in result.stderr)
    assert {p: p.read_bytes() for p in (tmp_path / "00_项目管理").glob("*.json")} == before
    assert not list((tmp_path / "rework").glob("*.json"))


def test_external_dirty_guard(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.delenv("MSB_ALLOW_DIRTY_REPO", raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(rc, "REPO_ROOT", tmp_path)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/changed.py").write_text("# test")
    external = Path("/Users/synthetic/business-project")
    with pytest.raises(ValueError, match="推进业务项目返修时禁止"):
        rc.ensure_clean_repo_for_external_rework(external)
    rc.ensure_clean_repo_for_external_rework(tmp_path)
    monkeypatch.setenv("MSB_ALLOW_DIRTY_REPO", "1")
    rc.ensure_clean_repo_for_external_rework(external)


@pytest.mark.parametrize("selected", [None, ["SEG-01,SEG-02", "SEG-03"]])
def test_creative_revision_reuses_clean_nodes_and_reads_every_segment(tmp_path, monkeypatch, selected):
    from collections import Counter
    from contextlib import nullcontext
    from unittest.mock import MagicMock
    from scripts.core import redframe_creative as creative, redframe_draft_ui as ui_module
    from scripts.core.draft_delivery import load_draft_receipt, readback_bundle
    from scripts.core.io import sha256_json
    from test_recreation_canvas_sync import Workspace, node, token

    workspace = Workspace([])
    ui = MagicMock(workspace=workspace, assert_target=MagicMock())
    ui.page.locator.return_value.count.return_value = 1
    monkeypatch.setattr(creative, "open_workspace", lambda *a, **kw: nullcontext(workspace))
    monkeypatch.setattr(creative, "RedframeVideoDraftUI", lambda *a, **kw: ui)
    monkeypatch.setattr(ui_module, "_empty_point", lambda _: (0, 0))
    monkeypatch.setattr(creative, "verify_and_capture_layout", lambda *a, **kw: {"screenshots": {}, "min_gap_px": 36})
    ui._wait_canvas.side_effect = lambda predicate, *a, **kw: predicate(workspace.read_canvas())
    ui.ensure_canvas_title.side_effect = lambda title: title

    def nodes():
        return creative._nodes(workspace.graph)

    def create(x, y, *, save_baseline, **kwargs):
        save_baseline(sorted(nodes()))
        ident = f"draft-{ui._new_node.call_count}"
        workspace.graph["nodes"].append(node(ident, "新草稿", outputs={}, model=json.dumps(ui_module._SEEDANCE_MODEL),
            mode=json.dumps(ui_module._SEEDANCE_REFERENCE_MODES[0]), ratio="9:16", resolution="480p",
            duration=5, videoMode="reference", localReferences={"in": []}, promptModel=[], prompt=""))
        return ident

    ui._new_node.side_effect = create
    ui.connect_reference.side_effect = lambda source, target: workspace.graph["edges"].append(
        dict(id=f"{source}-{target}", source=source, sourceHandle="image", target=target, targetHandle="in"))

    def upload(ui, ident, path, count):
        nodes()[ident]["data"]["localReferences"]["in"].append(dict(dataType="VIDEO", source=ident,
            sourceHandle=f"file-{count}", value={"url": f"assets/{ident}/{path.name}"}))

    def insert(ui, ident, labels):
        images = [e["source"] for e in workspace.graph["edges"] if e["target"] == ident]
        refs = [(source, "image") for source in images]
        refs.extend((ident, ref["sourceHandle"]) for ref in nodes()[ident]["data"]["localReferences"]["in"])
        nodes()[ident]["data"]["promptModel"] = [[token(ref, i)[1] for i, ref in enumerate(refs, 1)]]

    durations, insertions, uploads = (MagicMock(side_effect=f) for f in
        (lambda ui, ident, seconds: nodes()[ident]["data"].update(duration=seconds), insert, upload))
    monkeypatch.setattr(creative, "_set_duration", durations)
    monkeypatch.setattr(creative, "_insert_references", insertions)
    monkeypatch.setattr(creative, "_upload_video", uploads)
    workspace.digest_slots = lambda drafts: {n["id"]: [
        dict(media_id=r["sourceHandle"], path=r["value"]["url"], sha256="v" * 64, status=200)
        for r in n["data"]["localReferences"]["in"]] for n in drafts}
    hashes = Counter()

    def outputs(rows):
        result = []
        for n in rows:
            output = next(iter(n["data"]["outputs"].values()))["value"]["url"]
            hashes[n["id"], output] += 1
            result.append(dict(node_id=n["id"], path=output, sha256=n["data"]["hash"], status=200))
        return result

    workspace.digest_image_outputs = workspace.digest_video_outputs = outputs
    materials = {}
    for key, sha, kind in [("room", "a", "image"), ("supplement", "b", "image"), ("action", "v", "video")]:
        path = key + (".mp4" if kind == "video" else ".png")
        native_path = f"assets/{key}/{path}"
        materials[key] = dict(reference="@" + key, sha256=sha * 64, path=path, abs_path=str(tmp_path / path),
                              requires_face_certification=False)
        workspace.graph["nodes"].append(node(key, key, "remote-" + kind + "Node",
            outputs={kind: {"value": {"url": native_path}}}, hash=sha * 64))
    canvas = dict(target_url="https://redframe.example/#/workspace?canvasId=id", target_project_id="p",
                  canvas_title="进行中/房间/无产品", model="Seedance 2.5", aspect_ratio="9:16", resolution="480p")
    groups = []
    for number in range(1, 7):
        sid = f"SEG-{number:02}"
        keys = ["room", "action"]
        groups.append(dict(id=sid, node_name="R01｜" + sid, reference_keys=keys, materials=[materials[k] for k in keys],
            prompt="在 @room 转身，动作参考 @action。", generate_duration_seconds=5,
            parameters=dict(model="Seedance 2.5", reference_mode="reference", aspect_ratio="9:16",
                            resolution="480p", duration=5)))

    def adopt(revision):
        path = tmp_path / (revision + ".json")
        write_json(path, groups)
        entry = dict(artifact_id=revision, logical_id="video.prompt", path_or_url=path.name, revision=revision,
                     checksum=sha256_file(path), status="current", type="video.prompt", user_approved=True)
        packet = dict(artifact_id=revision, revision=revision, prompt_path=path.name, prompt_sha256=entry["checksum"],
                      groups=groups)
        write_json(tmp_path / artifacts.MANIFEST_PATH, {"artifacts": [entry]})
        write_json(tmp_path / "00_项目管理/project_state.json",
                   dict(current_artifacts=[revision], user_confirmations=[dict(artifact_ids=[revision])]))
        monkeypatch.setattr(creative, "creative_packet", lambda project: (packet, canvas, entry))
        return creative._creative_state_key(packet)

    groups[3]["node_name"] = "R01｜SEG-04｜保留原段"
    first = adopt("R01")
    result = creative.write_creative(tmp_path, host_browser=None)
    assert result["created_segments"] == 6
    prior = load_draft_receipt(tmp_path)[first]["nodes"]
    finished_data = nodes()[prior["SEG-01"]]["data"]
    if selected:
        finished_data["outputs"] = {"video": {"value": {"url": "assets/finished.mp4"}}}
    else:
        finished_data["draftHistory"] = [{"video": "finished.mp4"}]
    nodes()[prior["SEG-04"]]["data"]["draftHistory"] = [{"video": "also-finished.mp4"}]
    unchanged_generated = copy.deepcopy(nodes()[prior["SEG-04"]])
    finished = copy.deepcopy(nodes()[prior["SEG-01"]])
    groups[0]["node_name"] = "R02｜SEG-01"
    groups[1].update(node_name="R02｜SEG-02", prompt="在 @room 停下，动作参考 @action。", generate_duration_seconds=7)
    groups[1]["parameters"]["duration"] = 7
    groups[2].update(node_name="R02｜SEG-03", reference_keys=["supplement", "action"],
                     materials=[materials["supplement"], materials["action"]], prompt="在 @supplement 转身，参考 @action。")
    groups[3]["node_name"] = "R02｜SEG-04｜保留原段"
    second = adopt("R02")
    hashes.clear()
    if selected:
        before = workspace.read_canvas()
        with pytest.raises(ValueError, match="SEG-01"):
            creative.write_creative(tmp_path, host_browser=None, segments=["SEG-02"])
        assert workspace.graph == before
        hashes.clear()
    for action in (insertions, uploads, durations):
        action.reset_mock()
    result = creative.write_creative(tmp_path, host_browser=None, segments=selected)
    assert [result[k] for k in ("created_segments", "updated_in_place_segments", "reused_unchanged_segments",
                                 "pruned_obsolete_draft_nodes")] == [2, 1, 3, 1]
    assert ui._new_node.call_count == 8
    current = load_draft_receipt(tmp_path)[second]["nodes"]
    assert nodes()[prior["SEG-04"]] == unchanged_generated
    assert nodes()[prior["SEG-01"]] == finished
    assert current["SEG-01"] != prior["SEG-01"] and current["SEG-03"] != prior["SEG-03"]
    assert prior["SEG-03"] not in nodes()
    assert all(prior["SEG-03"] not in (e["source"], e["target"]) for e in workspace.graph["edges"])
    assert all(current[s] == prior[s] for s in ("SEG-02", "SEG-04", "SEG-05", "SEG-06"))
    for action in (insertions, uploads):
        assert [call.args[1] for call in action.call_args_list] == [current["SEG-01"], current["SEG-03"]]
    durations.assert_called_once_with(ui, current["SEG-02"], 7)
    bundle = readback_bundle(tmp_path, result["readback_path"])
    assert len(bundle["frozen"]["drafts"]) == len(bundle["observed"]["drafts"]) == 6
    assert bundle["formal_readback"]["ok"] and bundle["observed"]["frozen_sha256"] == sha256_json(bundle["frozen"])
    assert nodes()[current["SEG-02"]]["data"]["label"] == "R02｜SEG-02"
    assert "停下" in nodes()[current["SEG-02"]]["data"]["prompt"]
    assert set(hashes.values()) == {2}  # exactly one pre-write hash and one independent final hash
    assert len([n for n in nodes().values() if n["type"] == "remote-videoGenerationNode"]) == 7
    hashes.clear()
    resumed = creative.write_creative(tmp_path, host_browser=None, segments=["SEG-02"])
    assert resumed["reused_unchanged_segments"] == 6 and resumed["created_segments"] == 0
    assert set(hashes.values()) == {2}


def test_interrupted_patch_releases_only_its_own_files(tmp_path):
    from scripts.core.io import project_lock
    program = """
import os, sys
from pathlib import Path
from scripts.core.io import preview_revision_ledgers, project_lock
root = Path(sys.argv[1])
outputs = [root / "draft.json", root / "check.json"]
with project_lock(root), preview_revision_ledgers(root, outputs) as (ledgers, write):
    for path in outputs:
        write(path, {"provisional": True})
    os._exit(41)
"""
    run = subprocess.run([sys.executable, "-c", program, str(tmp_path)], cwd=REPO)
    assert run.returncode == 41
    write_json(tmp_path / "check.json", {"independent": True})
    with project_lock(tmp_path):
        assert not (tmp_path / "draft.json").exists()
        assert read_json(tmp_path / "check.json") == {"independent": True}


@pytest.mark.parametrize("wrapped", [True, False])
def test_remove_and_append_video_segments_from_patch_file(tmp_path, wrapped):
    from test_visual_readiness import write_request
    _, video = setup_project(tmp_path)
    board = next(r for r in artifacts.load_manifest(tmp_path)["artifacts"] if r["artifact_id"] == "B")
    write_request(tmp_path, board, ["S01-010", "S02-010"], decision="no_supplement")
    replacement = copy.deepcopy(video["generation_segments"][1])
    replacement["segment_id"] = "G-03"
    patch = tmp_path / "patch.json"
    changes = {"segments": [replacement]} if wrapped else replacement
    write_json(patch, {**changes, "remove_segment_ids": ["G-02"]})
    out = tmp_path / "06_视频/new.json"
    result = subprocess.run([sys.executable, "scripts/video_prompt_package.py", "patch-revision",
        "--project", str(tmp_path), "--out", str(out), "--revision", "R02", "--from-package", "P-OLD.json",
        "--patch-json", str(patch), "--artifact-id", "VID-CUSTOM"], text=True, capture_output=True, cwd=REPO)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["accepted"] is False
    updated = read_json(out)
    assert updated["generation_segments"] == [video["generation_segments"][0], replacement]
    assert {row["action"] for row in updated["segment_reconciliation"]["changes"]} == {"add", "remove"}
    assert not rc.show_change(tmp_path)["active_change"]
    assert "P-OLD" in load_project_state(tmp_path)["current_artifacts"]


def test_segments_cli_and_dirty_guard_before_browser(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from scripts import redframe_draft
    from scripts.core import redframe_creative

    host = Mock()
    write = Mock(return_value={"ok": True})
    monkeypatch.setitem(sys.modules, "headless_edge", SimpleNamespace(task_browser=host))
    monkeypatch.setattr(redframe_creative, "write_creative", write)
    args = ["--project", str(tmp_path), "--segments", "SEG-01,SEG-02", "--segments", "SEG-03"]
    assert redframe_draft.write_creative_cli(args) == 0
    assert write.call_args.kwargs["segments"] == ["SEG-01,SEG-02", "SEG-03"]
    monkeypatch.setattr(rc, "ensure_clean_repo_for_external_rework", Mock(side_effect=ValueError("源码存在改动")))
    assert redframe_draft.write_creative_cli(args) == 2
    assert write.call_count == 1 and not host.called
    assert "源码存在改动" in capsys.readouterr().out


def test_source_digest_stops_at_current_valid_binding():
    from scripts.core.redframe_creative import _cached_outputs, _find_source_hashes

    observed = []
    def digest(_ui, nodes):
        observed.extend(node["id"] for node in nodes)
        return {node["id"]: node["sha"] for node in nodes}

    candidates = [dict(id=key, path=key, sha=key) for key in ("current", "older", "unrelated")]
    states = [{"assets": {"room": "current"}}, {"assets": {"room": "older"}}]
    output_path = lambda node: node["path"]
    read = _cached_outputs(digest, output_path)
    found = _find_source_hashes(None, candidates, {"room": {"sha256": "current"}},
                                states, "assets", read, output_path)
    assert found == {"current": "current"}
    assert read(None, [candidates[0]]) == found
    assert observed == ["current"]


def test_changed_video_hash_or_slot_order_requires_new_draft():
    from scripts.core.redframe_creative import _reusable_prompt

    video = {"reference": "@clip", "path": "clip.mp4", "sha256": "new"}
    image = {"reference": "@room", "path": "room.png", "sha256": "still"}
    node = {"id": "draft", "data": {"localReferences": {"in": [{"dataType": "VIDEO"}]}}}
    edge = {"source": "source", "sourceHandle": "image", "target": "draft", "targetHandle": "in"}
    graph = {"edges": [edge]}
    group = {"materials": [video, image]}
    prior = {"ordered_media": [{"node_id": "source"}, {"node_id": "draft"}]}
    # Both the old video bytes and a pure cross-media reorder invalidate the old native handles.
    for sha in ("old", "new"):
        assert _reusable_prompt(group, node, graph, {"room": "source"}, [{"sha256": sha, "status": 200}],
                                {}, prior) is None
