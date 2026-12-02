"""Pacing guardrails and benchmark retention checks for storyboard and video prompt CLIs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from scripts import director_package as dp
from scripts import video_prompt_package as vpp
from scripts.core.quality_rules import (
    scan_segment_craft_warnings,
    scan_segment_pacing_issues,
    scan_storyboard_pacing_issues,
)


def _shot(shot_id: str, rhythm: str, dialogues: list[dict]) -> dict:
    return {
        "shot_id": shot_id,
        "rhythm": rhythm,
        "source_dialogue_ids": [d["dialogue_id"] for d in dialogues if "dialogue_id" in d],
        "audio": {"dialogue": dialogues},
    }


def test_storyboard_pacing_blocks_10cps_warns_benchmark_and_passes_natural() -> None:
    # 1) 20 chars in 2s => 10 cps -> blocking_errors
    fast = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S01",
            "shots": [_shot("S01-001", "约2秒｜急促", [{"text": "这到底是怎么一回事你给我说清楚啊！"}])],
        }]
    })
    assert fast["blocking_errors"]
    assert "S01-001" in fast["blocking_errors"][0]
    assert "15%–25%" in fast["blocking_errors"][0]

    # 2) 21 chars in 5s => 4.2 cps -> natural, no errors or warnings
    natural = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S01",
            "benchmark_seconds": 4.0,
            "shots": [_shot("S01-001", "约5秒｜平稳", [{"text": "这到底是怎么一回事你给我慢慢说清楚啊！"}])],
        }]
    })
    assert natural["blocking_errors"] == []
    assert natural["warnings"] == []

    # 3) ON_SCREEN_TEXT excluded from spoken chars even if long in short shot
    on_screen = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S02",
            "shots": [_shot("S02-001", "约2秒｜字卡", [
                {"text": "屏幕花字提示：今日下单即刻赠送高定条膜碗刷一套不容错过", "presentation": "ON_SCREEN_TEXT"},
                {"text": "真好呀。"},
            ])],
        }]
    })
    assert on_screen["blocking_errors"] == []
    assert on_screen["warnings"] == []

    # 4) benchmark_seconds >= scene total seconds -> retention warning
    bench = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S03",
            "benchmark_seconds": 6.0,
            "shots": [_shot("S03-001", "约5秒｜平稳", [{"text": "早上好呀。"}])],
        }]
    })
    assert bench["blocking_errors"] == []
    assert len(bench["warnings"]) == 1
    assert "S03" in bench["warnings"][0]
    assert "+8%～+15%" in bench["warnings"][0]


def test_segment_pacing_accounts_for_cut_overhead() -> None:
    # 4 shots => cut_overhead = 3 * 0.35 = 1.05s; duration 4.0s => eff_sec = 2.95s
    # 24 chars / 2.95s = 8.14 cps > 6.5 -> blocking_errors
    shots = [
        _shot("S01-001", "约1秒", [{"text": "你先听我把话讲"}]),
        _shot("S01-002", "约1秒", [{"text": "今天这事真不"}]),
        _shot("S01-003", "约1秒", [{"text": "能怪到我头上"}]),
        _shot("S01-004", "约1秒", [{"text": "你听明白吗！"}]),
    ]
    dense = scan_segment_pacing_issues(shots, 4.0)
    assert dense["spoken_chars"] == 24
    assert dense["cut_overhead"] == 1.05
    assert dense["blocking_errors"]
    assert dense["recommended_min_duration_seconds"] >= 8

    # Same shots in 8.0s => eff_sec = 6.95s, 24 / 6.95 = 3.45 cps -> clean pass
    relaxed = scan_segment_pacing_issues(shots, 8.0)
    assert relaxed["blocking_errors"] == []
    assert relaxed["warnings"] == []


def test_director_package_cli_pacing_gates(tmp_path: Path, monkeypatch) -> None:
    story = {
        "project_id": "P",
        "story_paragraphs": [{"paragraph_id": "STP-01"}],
        "dialogues": [
            {"dialogue_id": "DLG-001", "source_paragraph_id": "STP-01", "speaker_id": "CHR-01",
             "text": "这到底是怎么一回事你给我立刻说清楚！"},
            {"dialogue_id": "DLG-002", "source_paragraph_id": "STP-01", "speaker_id": "CHR-01",
             "text": "怎么突然变成这样子了快点告诉我啊！"},
        ],
    }
    entry = {"artifact_id": "NAR-R01", "revision": "R01", "path_or_url": "n.json"}
    monkeypatch.setattr(dp, "_narrative", lambda _root: (entry, story))
    monkeypatch.setattr(dp, "effective", lambda _story, _choices: [])
    monkeypatch.setattr(dp, "read_choices", lambda _root: None)
    monkeypatch.setattr(dp, "_scene_errors", lambda _scene: [])

    dp.init(tmp_path, "03_导演/R01.json", {"director_rules": {"a": "b"}})
    bad_scene = {
        "scene_id": "S01",
        "source_paragraph_ids": ["STP-01"],
        "shots": [_shot("S01-001", "约2秒｜极快", [{"dialogue_id": "DLG-001", "speaker_id": "CHR-01",
                                                  "text": "这到底是怎么一回事你给我立刻说清楚！"}])],
    }
    with pytest.raises(ValueError, match="语速"):
        dp.put_scenes(tmp_path, "03_导演/R01.json", bad_scene)

    good_scene = {
        "scene_id": "S01",
        "source_paragraph_ids": ["STP-01"],
        "benchmark_seconds": 6.0,
        "shots": [_shot("S01-001", "约5秒｜平稳", [{"dialogue_id": "DLG-001", "speaker_id": "CHR-01",
                                                  "text": "这到底是怎么一回事你给我立刻说清楚！"}])],
    }
    res = dp.put_scenes(tmp_path, "03_导演/R01.json", good_scene)
    assert any("S01" in w for w in res["pacing_warnings"])
    with pytest.raises(ValueError, match="语速"):
        dp.append_shots(tmp_path, "03_导演/R01.json", "S01", [
            _shot("S01-002", "约2秒｜极快", [{"dialogue_id": "DLG-002", "speaker_id": "CHR-01",
                                            "text": "怎么突然变成这样子了快点告诉我啊！"}])
        ])


def test_video_prompt_cli_segment_source_and_put_segment_pacing(tmp_path: Path, monkeypatch, capsys) -> None:
    proj = tmp_path / "proj"
    cap_rel = "06_视频/cap.json"
    (proj / "06_视频").mkdir(parents=True, exist_ok=True)
    (proj / cap_rel).write_text(json.dumps({"captured_at": "2026-11-30T00:00:00+08:00"}), encoding="utf-8")

    line = "今天把话说清楚以后咱们各走各的路谁也别再回头找谁了行吗！"
    shots = [
        {
            "shot_id": "S01-001",
            "rhythm": "约6秒｜平稳",
            "action": "主角抬头开口。",
            "cut": {"exit": "视线落定", "handoff": "切"},
            "audio": {"dialogue": [{"dialogue_id": "DLG-001", "speaker_id": "CHR-01", "text": line}]},
        }
    ]
    scene = {"scene_id": "S01", "shots": shots}
    monkeypatch.setattr(vpp, "_context", lambda _p: {
        "project": proj,
        "manifest": {"project_id": "p", "artifacts": []},
        "kickoff": {"canvas": {"model": "Seedance 2.5", "platform": "redframe"}},
        "dir_entry": {"artifact_id": "DIR-R01", "revision": "R01", "path_or_url": "03_导演/R01.json", "checksum": "a" * 64},
        "storyboard": {"schema_version": "5.0", "project_id": "p", "revision": "R01", "scenes": [scene]},
        "narrative": {"asset_requirements": []},
        "ready_assets": {},
        "supplements": {},
        "product_pack": None,
        "real_product_asset_id": "AST-RP-01",
        "shots_ordered": shots,
        "shot_by_id": {"S01-001": shots[0]},
        "shot_scene": {"S01-001": scene},
    })

    vpp.cmd_init(argparse.Namespace(
        project=str(proj), revision="R01", output="06_视频/R01.json",
        from_package=None, capability_evidence=cap_rel, capability_locator="model", min_duration=4, max_duration=30,
    ))
    capsys.readouterr()

    vpp.cmd_segment_source(argparse.Namespace(project=str(proj), shots="S01-001"))
    src_out = json.loads(capsys.readouterr().out)
    assert src_out["spoken_chars"] == 27
    assert src_out["recommended_min_duration_seconds"] >= 6

    seg_in = proj / "seg.json"
    seg_in.write_text(json.dumps({
        "segment_id": "SEG-01",
        "source_shots": ["S01-001"],
        "duration_seconds": 4,
        "materials": [],
        "prompt": f"竖屏中景，主角直视镜头说：“{line}”",
    }, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit, match="分段语速超出自然上限"):
        vpp.cmd_put_segment(argparse.Namespace(project=str(proj), package="06_视频/R01.json", input=str(seg_in)))

    seg_in.write_text(json.dumps({
        "segment_id": "SEG-01",
        "source_shots": ["S01-001"],
        "duration_seconds": 7,
        "materials": [],
        "prompt": f"竖屏中景，主角直视镜头说：“{line}”",
    }, ensure_ascii=False), encoding="utf-8")
    assert vpp.cmd_put_segment(argparse.Namespace(project=str(proj), package="06_视频/R01.json", input=str(seg_in))) == 0
    put_out = json.loads(capsys.readouterr().out)
    assert put_out["saved_segment"] == "SEG-01"


def test_storyboard_long_shot_slow_drag_roar_and_cross_shot_clauses() -> None:
    # 1) Single shot > 6.5s triggers monotonous warning; benchmark > 1.25x triggers slow-drag warning;
    #    exaggerated roar word triggers warning.
    long_and_roar = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S10",
            "benchmark_seconds": 8.0,
            "shots": [
                {
                    **_shot("S10-001", "约7秒｜单镜拖沓", [{"dialogue_id": "DLG-10", "text": "你凭什么这样对我说话。"}]),
                    "action": "男主青筋暴起暴怒咆哮站桩说完。",
                },
                _shot("S10-002", "约4秒｜回正", [{"dialogue_id": "DLG-11", "text": "好。"}]),
            ],
        }]
    })
    assert long_and_roar["blocking_errors"] == []
    joined = "\n".join(long_and_roar["warnings"])
    assert "超过 6.5 秒" in joined
    assert "1.25 倍" in joined
    assert "青筋暴起" in joined

    # 2) >= 40 spoken chars without product op and < 3.5 cps triggers slow-drag warning;
    #    with product action_reference it does NOT trigger drama slow-drag warning.
    forty_chars = "一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十"
    slow_drama = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S11",
            "shots": [
                _shot("S11-001", "约4.5秒", [{"dialogue_id": "DLG-12", "text": forty_chars[:13]}]),
                _shot("S11-002", "约4.5秒", [{"dialogue_id": "DLG-12", "text": forty_chars[13:26]}]),
                _shot("S11-003", "约4.5秒", [{"dialogue_id": "DLG-12", "text": forty_chars[26:]}]),
            ],
        }]
    })
    assert slow_drama["blocking_errors"] == []
    assert any("3.5 字/秒" in w for w in slow_drama["warnings"])

    product_scene = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S12",
            "shots": [
                {
                    **_shot("S12-001", "约4.5秒", [{"dialogue_id": "DLG-13", "text": forty_chars[:13]}]),
                    "required_visuals": [{"prompt_clause": "扇形刷薄涂", "action_reference": {"product_ast_id": "AST-RP", "action_key": "apply"}}],
                },
                _shot("S12-002", "约4.5秒", [{"dialogue_id": "DLG-13", "text": forty_chars[13:26]}]),
                _shot("S12-003", "约4.5秒", [{"dialogue_id": "DLG-13", "text": forty_chars[26:]}]),
            ],
        }]
    })
    assert product_scene["blocking_errors"] == []
    assert product_scene["warnings"] == []

    # 3) Cross-shot sub-clause splitting in 4.7-5.3 cps and +8%..+15% benchmark passes cleanly.
    crisp_cross_shot = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S13",
            "benchmark_seconds": 7.5,
            "shots": [
                _shot("S13-001", "约2.6秒｜中景", [{"dialogue_id": "DLG-14", "presentation": "SYNC", "text": "你今天到底想怎么样"}]),
                _shot("S13-002", "约2.8秒｜手部特写", [{"dialogue_id": "DLG-14", "presentation": "OFFSCREEN", "text": "把话说清楚再走不行吗"}]),
                _shot("S13-003", "约3.0秒｜吃瓜反应近景", [{"dialogue_id": "DLG-14", "presentation": "OFFSCREEN", "text": "大家都看着呢你别装糊涂"}]),
            ],
        }]
    })
    assert crisp_cross_shot["blocking_errors"] == []
    assert crisp_cross_shot["warnings"] == []

    # 4) Exaggerated roar words also caught in segment craft warnings.
    roar_craft = scan_segment_craft_warnings(
        "[格式与风格]\n9:16竖屏\n\n[分镜正文]\n中景：男主歇斯底里咆哮。\n\n[声音]\n人声。\n",
        segment_id="SEG-10",
    )
    assert any("歇斯底里咆哮" in w for w in roar_craft)


def test_product_operation_duration_framing_and_post_use_showcase_guardrails() -> None:
    # Stage 3 Director: 9s facial apply with 中近景 + 6s facial wipe with 近景 & no post-use showcase
    flawed_board = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S04",
            "shots": [
                {
                    **_shot("S04-004", "约9.0秒｜涂抹", []),
                    "camera": {"framing": "窗边中近景"},
                    "action": "女一执扇形毛刷在下巴和双颊均匀薄涂。",
                },
                {
                    **_shot("S04-006", "约6.0秒｜擦除", []),
                    "camera": {"framing": "同轴单颊近景"},
                    "action": "女一右手持白色湿洁面巾由鼻侧向外轻擦脸颊离肤。",
                },
            ],
        }]
    })
    w_board = "\n".join(flawed_board["warnings"])
    assert "超过 6.5 秒" not in w_board  # Product shot must NOT be penalized by drama >6.5s rule!
    assert "产品涂抹镜建议采用「近景」或「特写」" in w_board
    assert "面部产品涂抹实操合计仅 9 秒偏紧" in w_board
    assert "面部产品擦除镜建议采用「特写」" in w_board
    assert "面部产品擦除及后续展示合计仅 6 秒偏紧" in w_board
    assert "用后美好效果展示" in w_board

    # Stage 3 Director clean: 18s 近景 brushing + 16s 特写 wiping + glowing skin smile showcase
    clean_board = scan_storyboard_pacing_issues({
        "scenes": [{
            "scene_id": "S04",
            "shots": [
                {
                    **_shot("S04-004", "约18.0秒｜从容涂抹", []),
                    "camera": {"framing": "窗边近景"},
                    "action": "镜头跟随刷子，女一执扇形毛刷在下巴和双颊均匀薄涂。",
                },
                {
                    **_shot("S04-006", "约16.0秒｜特写擦净与美好展示", []),
                    "camera": {"framing": "正面特写切过肩近景"},
                    "action": "女一右手持白色湿洁面巾轻擦双颊露出水润裸肌，随后看向男主自信微笑对视。",
                },
            ],
        }]
    })
    assert clean_board["warnings"] == []

    # Stage 5 Segment Pacing + Craft: catches 11s + 中近景 apply, and 11s + 近景 + no-showcase wipe
    apply_shot = {"shot_id": "S04-004", "action": "女一在下巴和双颊均匀薄涂。", "audio": {"dialogue": []}}
    seg_pacing_short = scan_segment_pacing_issues([apply_shot], 11.0)
    assert seg_pacing_short["recommended_min_duration_seconds"] >= 15
    assert any("涂抹上脸" in w and "11 秒偏短" in w for w in seg_pacing_short["warnings"])

    craft_apply_flawed = scan_segment_craft_warnings(
        "[格式与风格]\n9:16 竖屏\n\n[分镜正文]\n窗边中近景：女一执刷在下巴和双颊均匀薄涂。\n\n[声音]\n纯环境底声，严禁任何拨弦、钢琴等器乐旋律配乐。\n",
        product_usage="real_use",
        duration_seconds=11.0,
        segment_id="SEG-04",
    )
    assert any("近景」或「特写" in w for w in craft_apply_flawed)
    assert any("11 秒偏短" in w for w in craft_apply_flawed)

    craft_wipe_flawed = scan_segment_craft_warnings(
        "[格式与风格]\n9:16 竖屏\n\n[分镜正文]\n单颊近景：起幅待擦单颊仍覆半透明乳白胶膜，女一持白色湿洁面巾轻擦脸颊。\n\n[声音]\n纯环境底声，严禁任何拨弦、钢琴等器乐旋律配乐。\n",
        product_usage="real_use",
        duration_seconds=11.0,
        segment_id="SEG-05",
    )
    assert any("「特写」景别" in w for w in craft_wipe_flawed)
    assert any("用后美好效果展示" in w for w in craft_wipe_flawed)

    # Stage 5 clean finalized prompts pass with zero warnings
    craft_wipe_clean = scan_segment_craft_warnings(
        "[格式与风格]\n9:16 竖屏\n\n[分镜正文]\n切女主正面特写：起幅待擦单颊仍覆可见胶膜，女一持白色湿洁面巾轻擦脸颊露出水润裸肌，随后擦净另半边余膜；切过肩近景女主看向男主微微笑。\n\n[声音]\n纯环境底声，严禁任何拨弦、钢琴等器乐旋律配乐。\n",
        product_usage="real_use",
        duration_seconds=17.0,
        segment_id="SEG-05",
    )
    assert craft_wipe_clean == []
