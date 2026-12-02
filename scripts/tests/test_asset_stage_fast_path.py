"""Exercise the asset fast path through the ordinary local CLI."""

import json
from pathlib import Path

import pytest
from PIL import Image

from scripts import asset_stage_cli, stage_context_cli
from scripts.core import asset_choice_rules, revision_control
from scripts.core.asset_batch_receipt import DIRECT_RECEIPTS, DIRECT_REQUESTS
from scripts.core.io import read_json, sha256_file, write_json
from scripts.core.project_kickoff import REQUEST_PATH
from test_review_text_cli import chat_args, narrative


PAPER = "AST-PROP-PAPER"
CANCELLED = "AST-PROP-CANCEL"


def adopt_story(project, *, second_asset=False):
    path, story = narrative(project)
    req = story["asset_requirements"][0]
    req.update(image_decision="需要制作", image_reason="需核验画面外观")
    if second_asset:
        story["asset_requirements"].append({**req, "asset_id": CANCELLED, "name": "合成纸盒"})
    write_json(path, story)
    stage_context_cli.main([
        "adopt-package", "--project", str(project), "--artifact-id", "N-R01",
        "--logical-id", "narrative.package", "--path", path.name,
        "--revision", "R01", "--approval-ref", "synthetic script approval",
    ])
    return story


def stage_images(project, capsys, *candidates):
    capsys.readouterr()
    input_path = project / "candidates.json"
    write_json(input_path, list(candidates))
    assert asset_stage_cli.main(["stage-and-show", "--project", str(project), "--input", str(input_path)]) == 0
    return json.loads(capsys.readouterr().out)


def row(project, ast, output, color):
    path = project / output / "shared.png"
    path.parent.mkdir()
    Image.new("RGB", (8, 8), color).save(path)
    return {"target": f"{ast}@{output}", "src": str(path)}


@pytest.mark.parametrize("command", ["confirm-round", "rebind-unchanged"])
@pytest.mark.parametrize("quote", [None, " \t "])
def test_asset_confirmation_requires_explicit_nonblank_quote(tmp_path, monkeypatch, command, quote):
    def unexpected_call(*args, **kwargs):
        pytest.fail("No review command may run without a user quote")

    monkeypatch.setattr(asset_stage_cli.subprocess, "run", unexpected_call)
    argv = [command, "--project", str(tmp_path)]
    if command == "confirm-round":
        argv += ["--shown", "shown-id"]
    if quote is not None:
        argv += ["--quote", quote]
    with pytest.raises(SystemExit):
        asset_stage_cli.main(argv)
    assert not (tmp_path / "00_项目管理").exists()


def test_staging_preserves_other_targets_and_doctor_follows_explicit_receipt(tmp_path, capsys):
    adopt_story(tmp_path, second_asset=True)
    first = row(tmp_path, PAPER, "FIRST", "red")
    second = row(tmp_path, PAPER, "SECOND", "blue")
    cancelled = row(tmp_path, CANCELLED, "DROP", "gray")
    kickoff = {"decision_ref": "synthetic kickoff", "product": {"mode": "none"},
               "canvas": {"platform": "redframe", "model": "Seedance 2.5",
                          "aspect_ratio": "9:16", "resolution": "720p", "create_new": True}}
    write_json(tmp_path / REQUEST_PATH, {"asset_review_targets": [second["target"], cancelled["target"]],
                                        "other_field": "保留", "kickoff": kickoff})
    result = stage_images(tmp_path, capsys, first, cancelled)
    assert [item["target"] for item in result["pending"]] == [second["target"]]
    [index] = (tmp_path / DIRECT_REQUESTS).glob("*.json")
    binding = read_json(index)
    old_receipt = tmp_path / binding["receipt"]
    legacy_receipt = old_receipt.with_name("batch_01_receipt.json")
    old_receipt.rename(legacy_receipt)
    write_json(old_receipt, {"request_sha256": index.stem, "items": []})
    write_json(index, {**binding, "receipt": legacy_receipt.relative_to(tmp_path).as_posix()})
    # The previous version reused numbered paths. Its superseded index must not
    # contribute a false pending row to the otherwise ready current batch.
    stale_request_sha = "f" * 64
    write_json(index.with_name(stale_request_sha + ".json"), {
        **read_json(index), "request_sha256": stale_request_sha,
    })
    write_json(tmp_path / asset_choice_rules.RELATIVE, {
        "revision": 1, "added": [], "excluded": {CANCELLED: {"reason": "用户已取消"}}, "replaced": {}, "history": [],
    })
    result = stage_images(tmp_path, capsys, second)
    assert result["shown"] and not result["pending"]
    request = read_json(tmp_path / REQUEST_PATH)
    assert request == {"asset_review_targets": [second["target"], first["target"]],
                       "other_field": "保留", "kickoff": kickoff}
    shown = {item["target"]: item for item in result["items"]}
    for candidate in (first, second):
        item = shown[candidate["target"]]
        path = tmp_path / item["path"]
        assert path.name.startswith(candidate["target"])
        assert sha256_file(path) == sha256_file(Path(candidate["src"])) == item["sha256"]

    doctor = stage_context_cli.cmd_doctor(
        stage_context_cli.parser().parse_args(["doctor", "--project", str(tmp_path)]))
    assert any(action["action"] == "asset-review"
               and set(action["output_ids"]) == {first["target"], second["target"]}
               and str(legacy_receipt.resolve()) in action["receipt_paths"]
               for action in doctor["steps"])
    assert (tmp_path / DIRECT_RECEIPTS / index.name).is_file()


@pytest.mark.parametrize("changed, frozen", [(True, False), (False, False), (True, True), (False, True)])
def test_rebind_checks_exact_historical_requirements_before_adoption(tmp_path, capsys, changed, frozen):
    story = adopt_story(tmp_path)
    candidate = row(tmp_path, PAPER, "FIRST", "red")
    result = stage_images(tmp_path, capsys, candidate)
    assert asset_stage_cli.main([
        "confirm-round", "--project", str(tmp_path), "--shown", result["shown"], "--quote", "这张可以",
    ]) == 0
    [index] = (tmp_path / DIRECT_REQUESTS).glob("*.json")
    if not frozen:
        binding = read_json(index)
        binding.pop("requirement_sha256")
        write_json(index, binding)
    before = index.read_bytes()
    source = tmp_path / "R02.json"
    story["revision"] = "R02"
    story["story_paragraphs"][0]["text"] += "她随后离开。"
    if changed:
        story["asset_requirements"][0]["required_states"] = ["纸张已撕碎"]
    write_json(source, story)
    change = "ASSET-REBIND"
    revision_control.open_change(tmp_path, change_id=change, tier="T1", logical_ids=["narrative.package"], reason="synthetic")
    revision_control.confirm_impact(tmp_path, change_id=change, approval_ref="synthetic")
    revision_control.record_candidate(tmp_path, change_id=change, artifact_id="N-R02", logical_id="narrative.package",
                                      artifact_type="narrative.package", candidate_path=source.name, revision="R02")
    stage_context_cli.confirm_script_in_chat(chat_args(tmp_path, source, "R02", change_id=change))
    if frozen:
        (tmp_path / "R01.json").rename(tmp_path / "archived-file.json")
    args = ["rebind-unchanged", "--project", str(tmp_path), "--quote", "纸张如果需求没变，可以沿用已确认的图"]
    capsys.readouterr()
    if changed:
        with pytest.raises(SystemExit, match=PAPER):
            asset_stage_cli.main(args)
        assert index.read_bytes() == before
    else:
        assert asset_stage_cli.main(args) == 0
        rebound = json.loads(capsys.readouterr().out)
        assert rebound["round_confirmed"]["count"] == 1
        assert read_json(index)["narrative_id"] == "N-R02"
        master = Path(rebound["round_confirmed"]["manifest"])
        receipt = read_json(master.with_name("用户确认记录.json"))
        assert receipt["items"][0]["confirmation"]["quote"] == args[-1]
