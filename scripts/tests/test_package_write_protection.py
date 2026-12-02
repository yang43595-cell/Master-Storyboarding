"""Exercise package and self-check writes with temporary project manifests."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from subprocess import CompletedProcess

import pytest

from scripts import director_package as director, stage_context_cli, video_prompt_package as video
from scripts.core import agent_acceptance, artifacts, revision_control
from scripts.core.io import PROJECT_LOCK_RELATIVE, file_lock, read_json, write_json
from test_agent_acceptance_cli import director_candidate
from test_agent_artifact_adoption import ready_revision
from test_formal_package_submission import register, video_project


@pytest.mark.parametrize("binding", [
    {"status": "current"},
    {"status": "stale"},
    {"status": "candidate", "user_approved": True},
    {"status": "superseded", "agent_acceptance": {"report_path": "prior-check.json"}},
])
def test_bound_package_rejects_director_and_video_writes(tmp_path, binding):
    path = tmp_path / "bound.json"
    write_json(path, {"revision": "R01", "scenes": []})
    source = tmp_path / "input.json"
    write_json(source, {})
    write_json(tmp_path / artifacts.MANIFEST_PATH, {"artifacts": [{
        "artifact_id": "BOUND", "path_or_url": path.name, **binding,
    }]})
    before = path.read_bytes()

    for args in (
        ["set", "--header", str(source)],
        ["put-scene", "--scene", str(source)],
        ["append-shots", "--scene-id", "S01", "--shots", str(source)],
        ["finalize-acts", "--renumber-global"],
        ["register", "--artifact-id", "NEW-ID"],
    ):
        with pytest.raises(ValueError, match=r"BOUND.*init --from-package"):
            director.main(["--project", str(tmp_path), "--out", "./bound.json", *args])
        assert path.read_bytes() == before

    with pytest.raises(ValueError, match=r"BOUND.*init --from-package"):
        video.main(["put-segment", "--project", str(tmp_path), "--package", "./bound.json", "--input", str(source)])
    assert path.read_bytes() == before


def test_director_register_refreshes_original_unadopted_candidate(tmp_path):
    entry = director_candidate(tmp_path)
    path = tmp_path / entry["path_or_url"]
    content = read_json(path)
    content["scenes"][0]["audiovisual_flow"] += "停半拍。"
    write_json(path, content)

    result = director.register(tmp_path, str(path), entry["artifact_id"])
    found = [row for row in artifacts.load_manifest(tmp_path)["artifacts"]
             if row["artifact_id"] == entry["artifact_id"]]
    assert len(found) == 1 and found[0]["status"] == "candidate"
    assert entry["checksum"] != result["sha256"] == found[0]["checksum"] == artifacts.digest(path)


def test_director_register_rejects_byte_drift_during_locked_validation(tmp_path, monkeypatch):
    entry = director_candidate(tmp_path)
    path = tmp_path / entry["path_or_url"]
    manifest_path = tmp_path / artifacts.MANIFEST_PATH
    before = manifest_path.read_bytes()

    def try_other_writer():
        with file_lock(tmp_path / PROJECT_LOCK_RELATIVE, timeout_seconds=0):
            pytest.fail("strict validator released the project lock")

    def change_file_during_validation(cmd, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(TimeoutError):
                pool.submit(try_other_writer).result(timeout=2)
        path.write_bytes(path.read_bytes() + b"\n")
        return CompletedProcess(cmd, 0, stdout="synthetic validation passed", stderr="")

    monkeypatch.setattr(director.subprocess, "run", change_file_during_validation)
    with pytest.raises(ValueError, match="校验期间发生变化"):
        director.register(tmp_path, str(path), entry["artifact_id"])
    assert manifest_path.read_bytes() == before


def test_director_revision_register_pins_validated_checksum(tmp_path, monkeypatch):
    ready_revision(tmp_path, confirm=False)
    path = tmp_path / "B2.json"
    before_change = revision_control.show_change(tmp_path)["active_change"]
    manifest_path = tmp_path / artifacts.MANIFEST_PATH
    before_manifest = manifest_path.read_bytes()
    original_record = revision_control.record_candidate

    def mutate_then_record(project, **kwargs):
        assert kwargs["expected_checksum"] == artifacts.digest(path)
        path.write_bytes(path.read_bytes() + b"\n")
        return original_record(project, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(revision_control, "record_candidate", mutate_then_record)
        with pytest.raises(ValueError, match="偏离通过校验的 SHA-256"):
            director.register(tmp_path, path.name, "B2")
    assert revision_control.show_change(tmp_path)["active_change"] == before_change
    assert manifest_path.read_bytes() == before_manifest

    registered = director.register(tmp_path, path.name, "B2")
    receipt = revision_control.show_change(tmp_path)["active_change"]["candidate_receipt"]
    assert registered["sha256"] == receipt["sha256"] == artifacts.digest(path)


@pytest.mark.parametrize("cli,skill,logical_id", [
    (director, "storyboard-planner", "storyboard.package"),
    (video, "voiceover-to-video-script", "video.prompt"),
])
def test_self_check_replays_adopted_evidence_and_preserves_bound_paths(tmp_path, capsys, cli, skill, logical_id):
    if cli is director:
        entry = director_candidate(tmp_path)
    else:
        payload = video_project(tmp_path, current_prompt=False)
        entry = register(tmp_path, "VID-R01", logical_id, payload, ["storyboard.package"])
    other = register(tmp_path, "OTHER-CANDIDATE", logical_id, {"revision": "R02"})
    agent_acceptance.register_workflow_authorization(
        tmp_path, authorization_id="FLOW-SYNTHETIC", authorization_ref="synthetic project authorization", skills=[skill],
    )
    report_path = tmp_path / "self-check.json"
    article_path = tmp_path / entry["path_or_url"]

    def run(output, must_accept, *, aid=entry["artifact_id"], observation=None):
        args = ["self-check-template", "--project", str(tmp_path), "--artifact-id", aid,
                "--authorization-id", "FLOW-SYNTHETIC", "--output", str(output)]
        if must_accept:
            args.append("--auto-accept")
        if observation:
            args.extend(["--observation", observation])
        assert cli.main(args) == 0
        return json.loads(capsys.readouterr().out)

    assert run(report_path, True, observation="Synthetic whole-package check.")["accepted"]
    original = report_path.read_bytes()
    manifest_path = tmp_path / artifacts.MANIFEST_PATH
    before_manifest = manifest_path.read_bytes()
    for output in (report_path, tmp_path / "unused.json"):
        replay = run(output, True)
        assert replay["resumed"] and replay["accepted"] and replay["self_check"] == report_path.name
    assert not (tmp_path / "unused.json").exists()
    assert report_path.read_bytes() == original
    assert manifest_path.read_bytes() == before_manifest

    for aid, auto_accept in [(entry["artifact_id"], False), (other["artifact_id"], False), (other["artifact_id"], True)]:
        with pytest.raises(ValueError, match="自查报告已绑定产物"):
            run(report_path, auto_accept, aid=aid, observation="Replacement evidence")
        assert report_path.read_bytes() == original

    for changed, reason in [(article_path, "产物已偏离登记 hash"), (report_path, "自查报告已改变")]:
        original_bytes = changed.read_bytes()
        changed.write_bytes(original_bytes + b"\n")
        with pytest.raises(ValueError, match=reason):
            run(report_path, True)
        assert changed.read_bytes() == original_bytes + b"\n"
        changed.write_bytes(original_bytes)

    manifest = read_json(manifest_path)
    adopted = next(row for row in manifest["artifacts"] if row["artifact_id"] == entry["artifact_id"])
    adopted["status"] = "superseded"
    write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="自查报告已绑定产物"):
        run(report_path, True, aid=other["artifact_id"], observation="Replacement evidence")
    assert report_path.read_bytes() == original


def test_doctor_distinguishes_candidate_adoption_from_checklist_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(stage_context_cli, "status", lambda args: {
        "next_actions": [{"action": "director", "candidate_ids": ["DIR-R02"]}],
        "blockers": ["自查未绑定现行检查清单字节", "自查未绑定本版产物"],
    })
    fixes = stage_context_cli.cmd_doctor(argparse.Namespace(project=tmp_path))["actionable_fixes"]
    assert any("候选 DIR-R02 尚未采用" in fix and "本版报告" in fix for fix in fixes)
    assert any("检查清单已更新" in fix and "原自查报告" in fix and "新修订" in fix and "新的报告路径" in fix
               for fix in fixes)
    assert any("上游绑定不一致" in fix and "待采用候选" in fix and "已采用稿" in fix for fix in fixes)
