import pytest

from scripts import narrative_package, visual_stage_cli
from scripts.core.io import read_json, write_json
from scripts.core.project_kickoff import REQUEST_PATH, requires_dialogue_source
from scripts.core.prompt_body import dialogue_body_issues, narrative_speaker_names
from scripts.core.story_sources import validate_body_dialogues


@pytest.mark.parametrize("creation", [
    {"workflow": "depth-guided-recreation"},
    {"workflow": "pending"},
    {"workflow": "creative", "creative_scope": "按原片还原剧情，导演重拍"},
    {"workflow": "creative", "reference_scope": {"original_video": "原片仅供核对白"}},
])
def test_both_review_entries_require_benchmark_dialogue_source(tmp_path, creation):
    write_json(tmp_path / REQUEST_PATH, {"kickoff": {
        "decision_ref": "fixture", "product": {"mode": "none"}, "creation": creation,
    }})
    path = tmp_path / "narrative.json"
    write_json(path, {"revision": "R01", "dialogues": [{
        "dialogue_id": "DLG-A", "speaker_id": "CHR-A", "text": "原片的一句。", "source_paragraph_id": "STP-1",
    }]})
    before = path.read_bytes()
    project = ["--project", str(tmp_path)]
    with pytest.raises((SystemExit, ValueError), match="对白溯源记录"):
        narrative_package.main(["submit-chat-review", *project, "--package", path.name])
    with pytest.raises((SystemExit, ValueError), match="dialogue_evidence_path"):
        visual_stage_cli.main(["init-dialogue-evidence", *project, "--narrative", path.name])
    assert path.read_bytes() == before
    assert not (tmp_path / "02_编导").exists()


def test_explicit_original_scope_can_initialize_authored_evidence():
    assert not requires_dialogue_source({"creation": {"workflow": "creative", "creative_scope": "纯原创，不参考原片"}})


def test_paragraph_insert_and_dialogue_edits_keep_order_lineage_and_lock(tmp_path):
    path = tmp_path / "narrative.json"
    write_json(path, {"revision": "R01", "asset_requirements": [], "story_paragraphs": [], "dialogues": []})
    patch = tmp_path / "edit.json"

    def put(paragraph, lines, *flags):
        write_json(patch, {"paragraph_id": paragraph, "text": "\n".join(
            f"CHR-A（{line['dialogue_id']}）：{line['text']}" for line in lines), "dialogues": lines})
        return narrative_package.main(["put-paragraph", "--project", str(tmp_path),
                                       "--package", path.name, "--input", str(patch), *flags])

    locked = {"dialogue_id": "DLG-Z", "speaker_id": "CHR-A", "text": "锁定。", "status": "locked", "source_ref": "原片 A"}
    draft = {"dialogue_id": "DLG-Y", "speaker_id": "CHR-A", "text": "台词。", "status": "draft", "source_ref": "原片 B"}
    assert put("STP-9", [locked]) == 0
    assert put("STP-1", [draft]) == 0
    assert put("STP-7", [{"dialogue_id": "DLG-B", "speaker_id": "CHR-A", "text": "插入。"}], "--after", "STP-9") == 0
    assert put("STP-8", [{"dialogue_id": "DLG-C", "speaker_id": "CHR-A", "text": "片头。"}], "--before", "STP-9") == 0
    assert put("STP-1", [{"dialogue_id": "DLG-Y", "text": "待定改词。"}]) == 0
    package = read_json(path)
    assert [row["paragraph_id"] for row in package["story_paragraphs"]] == ["STP-8", "STP-9", "STP-7", "STP-1"]
    assert [row["dialogue_id"] for row in package["dialogues"]] == ["DLG-C", "DLG-Z", "DLG-B", "DLG-Y"]
    assert package["dialogues"][-1] == {**draft, "text": "待定改词。", "source_paragraph_id": "STP-1"}
    validate_body_dialogues(package)
    before = path.read_bytes()
    with pytest.raises(SystemExit, match="已锁定对白"):
        put("STP-9", [{**locked, "text": "擅自改稿。"}])
    assert path.read_bytes() == before


def test_humanoid_can_save_character_board_requirements(tmp_path):
    package = tmp_path / "narrative.json"
    write_json(package, {"revision": "R01"})
    spec = tmp_path / "spec.json"
    wardrobes = [{"name": "太空服", "evidence": "用户原设定", "output_id": "SPACE-FINAL"}]
    write_json(spec, {"asset_id": "AST-CH-A", "name": "仿生人", "category": "CHARACTER",
                      "character_type": "HUMANOID", "character_output_kind": "人物1x4", "wardrobe_states": wardrobes})
    assert narrative_package.main(["put-assets", "--project", str(tmp_path), "--package", package.name,
                                   "--input", str(spec)]) == 0
    row, = read_json(package)["asset_requirements"]
    assert row["character_type"] == "HUMANOID"
    assert row["character_output_kind"] == "人物1x4"
    assert row["wardrobe_states"] == wardrobes


def test_prompt_body_checks_cast_unlicensed_speech_and_retains_non_spoken_quotes():
    names = narrative_speaker_names({"asset_requirements": [
        {"category": "CHARACTER", "entity_id": "CHR-A", "name": "女一"},
        {"category": "CHARACTER", "entity_id": "CHR-B", "name": "女二"},
    ]})
    audio = [{"shot_id": "SH-A", "dialogue": [{"speaker_id": "A", "text": "我知道了。"}]}]

    def issues(body, source=audio):
        return dialogue_body_issues(body, source, ["SH-A"], speaker_names=names)

    assert not issues("切近景：女一：“我知道了。” [声音] <音效> 门锁轻响。女二闭唇不开口，心里想：“怎么办？”")
    assert any("说话人不符" in issue for issue in issues("女二看向门口，女二说：“我知道了。”"))
    assert any("重复朗读" in issue for issue in issues("女一：“我知道了。”\n女一低声说：“我知道了。”"))
    assert any("来源对白之外" in issue for issue in issues("女一：“我知道了。”\n女二轻声说：“走吧。”"))
    assert issues("特写手机屏幕显示对白：“我知道了。”")
    assert not issues("<音效> 门外传来“咚”。她双唇轻抿不开口。", [])
