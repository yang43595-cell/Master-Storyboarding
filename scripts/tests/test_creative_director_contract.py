from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SKILL_DIR = ROOT / "skills" / "creative-director"
SCHEMA_PATH = ROOT / "schemas" / "narrative-package.schema.json"


class CreativeDirectorContractTests(unittest.TestCase):
    def test_required_contract_files_exist(self) -> None:
        required = [
            SKILL_DIR / "SKILL.md",
            SKILL_DIR / "modules" / "story-method.md",
            SKILL_DIR / "references" / "dialogue-lineage-contract.md",
            SKILL_DIR / "templates" / "narrative-package-template.md",
            SKILL_DIR / "tests" / "cinematic-pressure-tests.md",
            SKILL_DIR / "knowledge-profile.json",
            SKILL_DIR / "review-profile.json",
            SCHEMA_PATH,
        ]
        self.assertEqual([str(path) for path in required if not path.is_file()], [])

    def test_skill_owns_dialogue_and_stays_out_of_directing(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        dialogue_contract = (SKILL_DIR / "references" / "dialogue-lineage-contract.md").read_text(encoding="utf-8")
        for marker in (
            "JSON 交付与按需导出",
            "<revision>_叙事包.json",
            "STP-*",
            "DLG-*",
            "AST-*",
            "交稿时用对应通道的 prepare 登记准确候选与阅读稿",
            "不自行设计景别、机位、构图、运镜、切点",
            "用户已锁定的开场或拍法属于输入约束",
            "原样连同来源保留",
            "`locked_facts`",
            "记录要求不等于本阶段重新设计",
        ):
            self.assertIn(marker, skill)
        for marker in (
            "每条对白至少登记",
            "状态为 `locked` 或 `confirmed` 的对白必须逐字保留",
            "下游只能给对白附加承载方式",
        ):
            self.assertIn(marker, dialogue_contract)
        for legacy in (
            "required_context_" + "manifest",
            "dispatch_" + "envelope",
            "execution_" + "receipt",
            "workflow-" + "orchestrator",
            "short-video-" + "dialogue-polish",
        ):
            self.assertNotIn(legacy, skill)

    def test_v2_schema_models_stable_paragraphs_dialogues_and_assets(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertTrue({"story_paragraphs", "dialogues", "asset_requirements"}.issubset(schema["required"]))
        definitions = schema["$defs"]
        self.assertEqual(definitions["storyParagraph"]["properties"]["paragraph_id"]["pattern"], "^STP-[A-Z0-9-]+$")
        self.assertEqual(definitions["dialogue"]["properties"]["dialogue_id"]["pattern"], "^DLG-[A-Z0-9-]+$")
        self.assertEqual(definitions["assetRequirement"]["properties"]["asset_id"]["pattern"], "^AST-[A-Z0-9-]+$")
        self.assertEqual(definitions["assetRequirement"]["properties"]["entity_id"]["pattern"], "^CHR-[A-Z0-9-]+$")
        schema_text = json.dumps(schema, ensure_ascii=False)
        for forbidden in ("shot_size", "camera", "prompt", "model_selection"):
            self.assertNotIn(forbidden, schema_text)

    def test_knowledge_profile_enforces_directing_boundary(self) -> None:
        profile = json.loads(
            (SKILL_DIR / "knowledge-profile.json").read_text(encoding="utf-8")
        )
        terms = set(profile["forbidden_knowledge_terms"])
        self.assertTrue(
            {
                "景别", "机位", "构图", "运镜", "切点", "镜头表",
                "镜头点", "提示词", "模型选择", "生成路径",
            }.issubset(terms)
        )

    def test_legacy_v1_sample_has_valid_identity_and_references(self) -> None:
        package = {
            "schema_version": "1.0",
            "project_id": "MSB-TEST",
            "revision": "R01",
            "status": "candidate",
            "human_readable_path": "C:/project/R01_编导稿.md",
            "objective": "保留原对白形成自洽短片",
            "locked_facts": [{"fact_id": "FACT-01", "statement": "原对白不得改", "source_ref": "user:request"}],
            "events": [{
                "event_id": "EVT-01", "summary": "角色拒绝牺牲", "start_state": "被要求让步",
                "change": "角色明确拒绝", "end_state": "关系重新谈判", "participants": ["CHR-A"], "depends_on": [],
            }],
            "dialogues": [{
                "dialogue_id": "DLG-01", "speaker_id": "CHR-A", "text": "爱不是牺牲。",
                "source_event_id": "EVT-01", "status": "locked", "source_ref": "source.md:12",
            }],
            "asset_requirements": [{
                "asset_id": "AST-CHAR-A", "entity_id": "CHR-A", "category": "CHARACTER", "name": "主角",
                "narrative_purpose": "承担拒绝与关系转变", "source_event_ids": ["EVT-01"],
                "identity_constraints": ["身份保持一致"], "required_states": ["拒绝前", "拒绝后"],
                "interactions": [], "reference_paths": [], "unknowns": ["外观尚未确认"],
            }],
            "change_summary": [],
            "open_questions": ["主角外观待确认"],
        }
        event_ids = {item["event_id"] for item in package["events"]}
        self.assertEqual(len(event_ids), len(package["events"]))
        self.assertTrue(all(re.fullmatch(r"EVT-[A-Z0-9-]+", item) for item in event_ids))
        self.assertTrue(all(item["source_event_id"] in event_ids for item in package["dialogues"]))
        self.assertTrue(all(set(item["source_event_ids"]).issubset(event_ids) for item in package["asset_requirements"]))
        character_mappings = {
            item["entity_id"]: item["asset_id"]
            for item in package["asset_requirements"] if item["category"] == "CHARACTER"
        }
        self.assertEqual(character_mappings, {"CHR-A": "AST-CHAR-A"})
        referenced_entities = {
            entity_id for event in package["events"] for entity_id in event["participants"]
        } | {item["speaker_id"] for item in package["dialogues"]}
        self.assertTrue(referenced_entities.issubset(character_mappings))
        self.assertEqual(package["dialogues"][0]["text"], "爱不是牺牲。")

    def test_pressure_suite_covers_locked_dialogue_and_boundary_attacks(self) -> None:
        text = (SKILL_DIR / "tests" / "cinematic-pressure-tests.md").read_text(encoding="utf-8")
        for marker in ("对白原样提取", "产品参考不足", "用户同时要求不同景别", "表外资产诱导", "JSON 原文保全与按需导出", "普通候选要求哈希"):
            self.assertIn(marker, text)

    def test_audiovisual_imagery_and_compliance_contract_markers(self) -> None:
        cd_skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        story_method = (SKILL_DIR / "modules" / "story-method.md").read_text(encoding="utf-8")
        director_skill = (ROOT / "skills" / "storyboard-planner" / "SKILL.md").read_text(encoding="utf-8")
        recreation_method = (
            ROOT / "skills" / "depth-guided-recreation" / "modules" / "recreation-method.md"
        ).read_text(encoding="utf-8")
        product_contract = (ROOT / "skills" / "_shared" / "product-usage-contract.md").read_text(encoding="utf-8")

        for marker in ("声画对位", "注意力/焦点转移效果", "0–15s 黄金开场区", "compliance_warnings"):
            self.assertIn(marker, cd_skill)
        for marker in ("注意力/焦点转移", "声画对位", "底层工程参数"):
            self.assertIn(marker, story_method)
        for marker in ("承接编导 `STP` 的画面感、声画对位与注意力意图", "9:16 竖屏构图重构", "前黑后白"):
            self.assertIn(marker, director_skill)
        self.assertIn("不替代原片帧证据", recreation_method)
        for marker in ("防卡审红线", "前黑后白", "compliance_warnings"):
            self.assertIn(marker, product_contract)

    def test_audiovisual_literary_paragraphs_roundtrip_to_reading_markdown(self) -> None:
        from scripts import init_desktop_project, narrative_package
        from scripts.core.story_sources import narrative_review_projections

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "audiovisual_roundtrip"
            init_desktop_project.initialize(project)
            pkg_rel = "02_编导/叙事包/R01_叙事包.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    narrative_package.main(["init", "--project", str(project), "--revision", "R01", "--objective", "视听画面感往返测试"]),
                    0,
                )

            literary_text = (
                "凌晨雨后的窗台泛着冷蓝微光，空镜里半杯凉透的柠檬水与梳妆台一角暖黄台灯形成冷暖空间落差。\n\n"
                "【声画对位：林晚内心 OS 压在她指尖停在未拆封造物者温泉酸抛光面膜礼盒边缘的静默画面上，声音平静克制与指节发白形成反差】\n"
                "林晚（DLG-01）：“体面留给别人看就够了，今晚我想先顾好自己。”\n\n"
                "随着她掀开盒盖，观众注意力从背景模糊的旧合照自然转移到桌面并排平放的白管与香槟金管上（原片观察：轻微前推动势收束在礼盒内托，视听意图供导演按 9:16 竖屏条件择优实现）。"
            )
            stp_file = Path(tmp) / "stp01.json"
            stp_file.write_text(
                json.dumps(
                    {
                        "paragraph_id": "STP-01",
                        "text": literary_text,
                        "dialogues": [
                            {
                                "dialogue_id": "DLG-01",
                                "speaker_id": "CHR-01",
                                "text": "体面留给别人看就够了，今晚我想先顾好自己。",
                                "status": "confirmed",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            assets_file = Path(tmp) / "assets.json"
            assets_file.write_text(
                json.dumps(
                    [
                        {"asset_id": "AST-CH-01", "entity_id": "CHR-01", "category": "CHARACTER", "name": "林晚"},
                        {"asset_id": "AST-ENV-01", "category": "ENVIRONMENT", "name": "林晚卧室梳妆区"},
                        {"asset_id": "AST-PROD-01", "category": "REAL_PRODUCT", "name": "造物者温泉酸抛光面膜"},
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    narrative_package.main(["put-paragraph", "--project", str(project), "--package", pkg_rel, "--input", str(stp_file)]),
                    0,
                )
                self.assertEqual(
                    narrative_package.main(["put-assets", "--project", str(project), "--package", pkg_rel, "--input", str(assets_file)]),
                    0,
                )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = narrative_package.main(["submit-chat-review", "--project", str(project), "--package", pkg_rel])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertEqual(out["compliance_warnings"], [])

            saved_pkg = json.loads((project / pkg_rel).read_text(encoding="utf-8"))
            reading_bytes = (project / out["reading_md"]).read_bytes()
            self.assertIn(reading_bytes, tuple(narrative_review_projections(saved_pkg)))
            reading_text = reading_bytes.decode("utf-8")
            for phrase in ("冷蓝微光", "声画对位：林晚内心 OS", "注意力从背景模糊的旧合照自然转移", "原片观察：轻微前推动势"):
                self.assertIn(phrase, reading_text)

    def test_compliance_warnings_detect_risky_claims_and_clear_after_rewrite(self) -> None:
        from scripts import init_desktop_project, narrative_package
        from scripts.core.quality_rules import scan_narrative_compliance_warnings

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "compliance_check"
            init_desktop_project.initialize(project)
            pkg_rel = "02_编导/叙事包/R01_叙事包.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    narrative_package.main(["init", "--project", str(project), "--revision", "R01", "--objective", "防卡审功效词检测与清零"]),
                    0,
                )
            assets_file = Path(tmp) / "assets.json"
            assets_file.write_text(
                json.dumps(
                    [
                        {"asset_id": "AST-CH-01", "entity_id": "CHR-01", "category": "CHARACTER", "name": "苏晴"},
                        {"asset_id": "AST-ENV-01", "category": "ENVIRONMENT", "name": "浴室洗手台"},
                        {"asset_id": "AST-PROD-01", "category": "REAL_PRODUCT", "name": "造物者温泉酸抛光面膜"},
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            risky_stp = Path(tmp) / "stp_risky.json"
            risky_stp.write_text(
                json.dumps(
                    {
                        "paragraph_id": "STP-01",
                        "text": (
                            "苏晴看着镜子里的脸色，拿起专门针对出油暗沉和粗糙黄气的造物者温泉酸抛光面膜做剥脱换肤。\n"
                            "苏晴（DLG-01）：“敷完油光黄气一扫而空，瞬间透白发光！”"
                        ),
                        "dialogues": [
                            {
                                "dialogue_id": "DLG-01",
                                "speaker_id": "CHR-01",
                                "text": "敷完油光黄气一扫而空，瞬间透白发光！",
                                "status": "confirmed",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                narrative_package.main(["put-paragraph", "--project", str(project), "--package", pkg_rel, "--input", str(risky_stp)])
                narrative_package.main(["put-assets", "--project", str(project), "--package", pkg_rel, "--input", str(assets_file)])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = narrative_package.main(["submit-chat-review", "--project", str(project), "--package", pkg_rel])
            self.assertEqual(rc, 0)
            risky_out = json.loads(buf.getvalue())
            self.assertTrue(risky_out["ok"])
            warnings = risky_out["compliance_warnings"]
            self.assertGreaterEqual(len(warnings), 3)
            hit_targets = {w["target_id"] for w in warnings}
            self.assertIn("STP-01", hit_targets)
            self.assertIn("DLG-01", hit_targets)
            matched_phrases = " | ".join(w["matched_text"] for w in warnings)
            self.assertIn("专门针对", matched_phrases)
            self.assertIn("换肤", matched_phrases)
            self.assertIn("一扫而空", matched_phrases)
            self.assertIn("瞬间透白", matched_phrases)

            # Confirmed promotion_copy itself is exempted when explicitly locked in kickoff.
            pkg_data = json.loads((project / pkg_rel).read_text(encoding="utf-8"))
            exempt_only = scan_narrative_compliance_warnings(
                {
                    "story_paragraphs": [{"paragraph_id": "STP-02", "text": "苏晴（DLG-02）：“品牌活动立竿见影口播”"}],
                    "dialogues": [{"dialogue_id": "DLG-02", "speaker_id": "CHR-01", "text": "品牌活动立竿见影口播！"}],
                    "asset_requirements": pkg_data["asset_requirements"],
                },
                promotion_copy="品牌活动立竿见影口播！",
            )
            self.assertEqual(exempt_only, [])

            clean_stp = Path(tmp) / "stp_clean.json"
            clean_stp.write_text(
                json.dumps(
                    {
                        "paragraph_id": "STP-01",
                        "text": (
                            "苏晴用温水洗净脸，把造物者温泉酸抛光面膜的白管与香槟金管挤进透明小碗，顺时针搅出细腻绵密的乳白奶泡。\n"
                            "她沿两颊均匀薄涂一层，静候片刻后用湿洁面巾轻轻擦净，对着镜子长舒一口气。\n"
                            "苏晴（DLG-01）：“忙完一整天认真敷完这一碗，整个人都觉得清爽放松多了。”"
                        ),
                        "dialogues": [
                            {
                                "dialogue_id": "DLG-01",
                                "speaker_id": "CHR-01",
                                "text": "忙完一整天认真敷完这一碗，整个人都觉得清爽放松多了。",
                                "status": "confirmed",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    narrative_package.main(["put-paragraph", "--project", str(project), "--package", pkg_rel, "--input", str(clean_stp)]),
                    0,
                )
            buf_clean = io.StringIO()
            with contextlib.redirect_stdout(buf_clean):
                rc_clean = narrative_package.main(["submit-chat-review", "--project", str(project), "--package", pkg_rel])
            self.assertEqual(rc_clean, 0)
            clean_out = json.loads(buf_clean.getvalue())
            self.assertTrue(clean_out["ok"])
            self.assertEqual(clean_out["compliance_warnings"], [])


if __name__ == "__main__":
    unittest.main()
