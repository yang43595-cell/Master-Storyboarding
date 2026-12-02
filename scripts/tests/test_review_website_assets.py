"""Asset review through the public CLI flow with a synthetic website and local files."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from scripts import chat_asset_review, review_text_cli as cli
from scripts.core import artifacts, asset_refs
from scripts.core.io import read_json, write_json
from scripts.core.manifest_store import MANIFEST_PATH
from scripts.core.project_state import load_project_state
from scripts.tests.test_review_text_cli import (
    OPERATION, asset_review_site, kickoff_review_site, publish_asset_args, publish_asset_script,
)


AST = "AST-PROP-PAPER"


@pytest.fixture
def decision_site(asset_review_site, monkeypatch):
    original = cli.AgentReviewClient._request
    site = SimpleNamespace(status="approved", validity={}, on_decision=None)

    def request(client, method, route, payload=None, *, query=None):
        if route != "decision" or query["stage"] != "assets":
            return original(client, method, route, payload, query=query)
        if site.on_decision:
            site.on_decision()
        current = asset_review_site.head["version"] == query["version"]
        approved = site.status == "approved"
        at = "2026-12-02T16:00:00+08:00"
        event = {"decision": "approve" if approved else "changes", "createdAt": at,
                 "actorId": "reviewer", "id": site.status}
        return {"case": {"id": query["caseId"], "projectId": "fixture"}, "stage": "assets",
                "version": query["version"], "decisionStatus": site.status, "latestEvent": event,
                "approval": {"scope": {**query, "scope": "live", "projectId": "fixture"},
                             "actorId": "reviewer", "decidedAt": at} if approved else None,
                "validity": {"isCurrent": current, "stillEffective": current and approved,
                             "reviewable": current, "sourceStale": False, "dependencyStale": False,
                             "dependencyUnapproved": False, **site.validity}}

    monkeypatch.setattr(cli.AgentReviewClient, "_request", request)
    return site


def publish(project, name, *, operation="6", references=()):
    Image.new("RGB", (16, 9), (int(operation), 0, 0)).save(project / "candidate.png")
    return cli.run(publish_asset_args(project, name + ".json", output_id=name,
                    operation=OPERATION[:-1] + operation, references=references))


def decision(project, publication, result, *, stage="assets", adopt=True):
    args = ["decision", "--project", str(project), "--publication", publication + ".json", "--stage", stage,
            "--token-file", "/not-read-by-mock", "--receipt", result + ".json"]
    if adopt:
        args.append("--adopt-assets")
    return cli.run(cli._parser().parse_args(args))


def test_web_approval_exports_and_replays_exact_references(tmp_path, decision_site):
    publish_asset_script(tmp_path)
    publish(tmp_path, "reference")
    reference = (tmp_path / "candidate.png").read_bytes()
    args = publish_asset_args(tmp_path, "main.json", output_id="main", operation=OPERATION[:-1] + "7",
                              references=["reference.json"])
    cli.run(args)
    result = decision(tmp_path, "main", "both-approved")["adoption"]
    folder = Path(result["manifest"]).parent
    assert folder.parent == tmp_path / asset_refs.MASTER_DIR
    assert folder.name.startswith("visual-assets-web-")
    saved = read_json(folder / "用户确认记录.json")
    assert {row["output_id"] for row in saved["items"]} == {"main", "reference"}
    for row in saved["items"]:
        proof = row["confirmation"]
        assert (tmp_path / proof["path"]).read_bytes() == reference
        assert proof["id"] == row["output_id"]
        assert proof["website_review"]["image_sha256"] == proof["image_sha256"]
        assert proof["review_ref"] and proof["at"].endswith("+08:00")
        assert proof["candidate_id"] == "IMAGE-" + proof["id"]
        assert proof["candidate_revision"] == "R01"
        assert proof["source_candidate"] == "candidate.png"
    assert {row["output_id"] for row in asset_refs.confirmed_images(tmp_path)[AST]["outputs"]} == {"main", "reference"}
    before = load_project_state(tmp_path)
    assert before["user_confirmations"][-1]["method"] == "审核工作台确认"
    assert not result["already_recorded"]
    replay = decision(tmp_path, "main", "approval-retry")["adoption"]
    assert replay == {**result, "already_recorded": True}
    assert load_project_state(tmp_path) == before
    assert len(list(folder.parent.glob("visual-assets-web-*"))) == 1


def test_web_return_revokes_only_its_approval_and_tracks_segment(tmp_path, decision_site):
    publish_asset_script(tmp_path)
    publish(tmp_path, "reference")
    decision(tmp_path, "reference", "reference-approved")
    reference = asset_refs.confirmed_images(tmp_path)[AST]["outputs"][0]
    cli.run(publish_asset_args(tmp_path, "main.json", output_id="main", operation=OPERATION[:-1] + "7",
                              references=["reference.json"]))
    decision(tmp_path, "main", "main-approved")
    assert {row["output_id"]: row for row in asset_refs.confirmed_images(tmp_path)[AST]["outputs"]}["reference"] == reference
    outputs = {row["output_id"]: row for row in asset_refs.confirmed_images(tmp_path)[AST]["outputs"]}
    video = tmp_path / "video.json"
    write_json(video, {"generation_segments": [{"segment_id": slot, "prompt_text": "画面为静物。", "materials": [
        {"asset_id": AST, "output_id": slot, "path": item["path"], "sha256": item["sha256"]}]}
        for slot, item in outputs.items()]})
    manifest = artifacts.load_manifest(tmp_path)
    manifest["artifacts"].append({"artifact_id": "VID-R01", "logical_id": "video.prompt", "type": "video.prompt",
        "status": "current", "revision": "R01", "path_or_url": video.name, "checksum": artifacts.digest(video),
        "depends_on": ["visual.asset.manifest"]})
    write_json(tmp_path / MANIFEST_PATH, manifest)
    decision_site.status = "changes"
    result = decision(tmp_path, "main", "main-returned", adopt=False)["asset_return"]
    assert result["affected_segments"] == {"VID-R01": ["main"]}
    assert Path(result["record"]).parent == tmp_path / asset_refs.WEBSITE_RETURNS
    returned = read_json(Path(result["record"]))
    assert returned["revoked_outputs"] == {AST + "@main": [outputs["main"]["confirmation_ref"]]}
    assert asset_refs.confirmed_images(tmp_path)[AST]["outputs"] == [reference]
    current = artifacts.load_manifest(tmp_path)["artifacts"]
    stale = next(row for row in current if row["artifact_id"] == "VID-R01")
    assert stale["status"] == "stale"
    assert stale["stale_reasons"][-1]["asset_output_segment_ids"] == ["main"]
    assert Path(outputs["main"]["path"]).is_file()
    replay = decision(tmp_path, "main", "return-retry", adopt=False)["asset_return"]
    assert replay == {**result, "already_recorded": True}
    assert artifacts.load_manifest(tmp_path)["artifacts"] == current


def test_web_return_records_a_never_approved_image(tmp_path, decision_site):
    publish_asset_script(tmp_path)
    publish(tmp_path, "main")
    decision_site.status = "changes"
    result = decision(tmp_path, "main", "returned", adopt=False)["asset_return"]
    returned = read_json(Path(result["record"]))
    assert returned["revoked_confirmations"] == []
    assert [row["target"] for row in returned["items"]] == [AST + "@main"]
    assert not asset_refs.confirmed_images(tmp_path)


def test_workbench_candidate_and_master_publish_retry(tmp_path, decision_site, monkeypatch):
    publish_asset_script(tmp_path)
    library = tmp_path / "workbench"
    original = library / "original.png"
    original.parent.mkdir()
    Image.new("RGB", (16, 9)).save(original)
    candidate, job = "LOCAL-WORKBENCH-01", "job-1"
    project_copy = tmp_path / "04_资产/知识库参考" / candidate / original.name
    project_copy.parent.mkdir(parents=True)
    project_copy.write_bytes(original.read_bytes())
    project_file = library / "projects" / "project.json"
    write_json(project_file, {"id": "P1", "path": str(tmp_path), "rows": [{"job_id": job}]})
    write_json(tmp_path / asset_refs.CHAT_REVIEW / "工作台位置.json", {"project": str(project_file)})
    with closing(sqlite3.connect(library / "library.sqlite3")) as db, db:
        db.execute("CREATE TABLE assets (id TEXT, data TEXT)")
        db.execute("CREATE TABLE jobs (id TEXT, data TEXT)")
        db.execute("INSERT INTO assets VALUES (?, ?)", (candidate, json.dumps({"id": candidate,
            "original": str(original), "candidate_revision": "R01", "image_sha256": artifacts.digest(original)})))
        db.execute("INSERT INTO jobs VALUES (?, ?)", (job, json.dumps({"ast_id": AST, "steps": [{
            "key": "main", "purpose": "合成选图用途", "outputs": [candidate], "output_kind": "物品"}]})))
    args = publish_asset_args(tmp_path, "main.json", output_id="main")
    args.shown, args.artifact_id, args.image = None, candidate, original
    cli.run(args)
    promote = chat_asset_review.artifacts.promote_candidate

    def interruption(*args):
        raise OSError("simulated interruption before promotion")

    monkeypatch.setattr(chat_asset_review.artifacts, "promote_candidate", interruption)
    with pytest.raises(cli._AssetDecisionBlocked):
        decision(tmp_path, "main", "interrupted")
    entry = next(row for row in artifacts.load_manifest(tmp_path)["artifacts"]
                 if row["logical_id"] == "visual.asset.manifest")
    assert entry["status"] == "candidate"
    assert (tmp_path / entry["path_or_url"]).is_file()
    assert (tmp_path / entry["confirmation_ref"]).is_file()
    assert read_json(tmp_path / "interrupted.json")["local_adoption"]["code"] == "LOCAL_ASSET_IO_ERROR"
    monkeypatch.setattr(chat_asset_review.artifacts, "promote_candidate", promote)
    adopted = decision(tmp_path, "main", "recovered")["adoption"]
    assert adopted["artifact_id"] == entry["artifact_id"]
    assert asset_refs.confirmed_images(tmp_path)[AST]["outputs"][0]["output_kind"] == "物品"


@pytest.mark.parametrize("case", ["ineffective", "local-image-changed", "wrong-related-id"])
def test_web_asset_adoption_fails_closed_with_decision_receipt(tmp_path, decision_site, case):
    publish_asset_script(tmp_path)
    publish(tmp_path, "main")
    if case == "ineffective":
        decision_site.validity = {"dependencyUnapproved": True}
        assert "adoption" not in decision(tmp_path, "main", "blocked")
    else:
        if case == "local-image-changed":
            decision_site.on_decision = lambda: (tmp_path / "candidate.png").write_bytes(b"changed")
        if case == "wrong-related-id":
            path = tmp_path / "main.json"
            saved = read_json(path)
            saved["request"]["parameters"]["references"] = ["not-an-actual-member"]
            write_json(path, saved)
        with pytest.raises(cli._AssetDecisionBlocked):
            decision(tmp_path, "main", "blocked")
    receipt = read_json(tmp_path / "blocked.json")
    assert receipt["response"]["decisionStatus"] == "approved"
    assert receipt["local_adoption"]["step"] == "local_adoption"
    assert not receipt["formal_adoption_performed"]
    assert not asset_refs.confirmed_images(tmp_path)


def test_adopt_assets_flag_requires_asset_stage(tmp_path):
    with pytest.raises(ValueError, match="--adopt-assets requires --stage assets"):
        decision(tmp_path, "fake", "invalid", stage="script")
