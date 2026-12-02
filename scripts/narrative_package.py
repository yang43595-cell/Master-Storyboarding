#!/usr/bin/env python3
"""Progressive builder, dialogue-evidence binder, and validator for narrative.package (v2.0)."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from copy import deepcopy
if __package__:
    from .core import revision_control as rc
    from .core.character_assets import CATEGORY_KINDS
    from .core.io import project_lock, write_json
    from .core.manifest_store import load_manifest
    from .core.prompt_body import dialogue_comparison_text
    from .core.quality_rules import scan_narrative_compliance_warnings
    from .core.story_sources import validate_dialogue_review
    from .core.product_reference_pack import resolve_product_pack
    from .core.project_kickoff import load_kickoff, requires_dialogue_source
    from .core.schema_contracts import require_schema
    from .core.stage_guidance import build_stage_guidance
else:
    from core import revision_control as rc
    from core.character_assets import CATEGORY_KINDS
    from core.io import project_lock, write_json
    from core.manifest_store import load_manifest
    from core.prompt_body import dialogue_comparison_text
    from core.quality_rules import scan_narrative_compliance_warnings
    from core.story_sources import validate_dialogue_review
    from core.product_reference_pack import resolve_product_pack
    from core.project_kickoff import load_kickoff, requires_dialogue_source
    from core.schema_contracts import require_schema
    from core.stage_guidance import build_stage_guidance

REPO = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _editable(project, path, pkg):
    if pkg.get("status") in {"confirmed", "superseded"} or any(
        item.get("logical_id") == "narrative.package"
        and (project / item.get("path_or_url", "")).resolve() == path.resolve()
        and (item.get("user_approved") or item.get("status") in {"current", "superseded", "stale"})
        for item in load_manifest(project)["artifacts"]
    ):
        raise SystemExit("已确认版本须用 init --from-package 派生新修订")


def _read_evidence(project, pkg):
    path = project / pkg["dialogue_evidence_path"]
    if not path.is_file():
        raise SystemExit(f"对白证据文件不存在：{path}")
    raw = path.read_bytes()
    if pkg.get("dialogue_evidence_sha256") and hashlib.sha256(raw).hexdigest() != pkg["dialogue_evidence_sha256"]:
        raise SystemExit("对白证据偏离已绑定的 sha256")
    return json.loads(raw.decode("utf-8-sig"))


def _save_bound(project, path, pkg, ev):
    ev_path = project / pkg["dialogue_evidence_path"]
    data = (json.dumps(ev, ensure_ascii=False, indent=2) + "\n").encode()
    pkg["dialogue_evidence_sha256"] = hashlib.sha256(data).hexdigest()
    rc._commit_json_transaction_unlocked(project, {path: pkg, ev_path: data}, reason="同步叙事包与对白证据")


def cmd_init(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        return _init(project, args)


def _init(project, args):
    header = Path(args.header).resolve() if args.header else None
    inp = _load_json(header) if header and not args.revision and not args.output else {}
    rev = str(args.revision or inp.get("revision") or "R01")
    out_rel = args.output or f"02_编导/叙事包/{rev}_叙事包.json"
    path = project / out_rel
    if path.is_file():
        pkg = _load_json(path)
        print(json.dumps({"already_exists": True, "initialized": out_rel, "revision": pkg["revision"],
                          "paragraph_count": len(pkg.get("story_paragraphs", [])), "dialogue_count": len(pkg.get("dialogues", [])),
                          "next_command": f"put-paragraph --project '{project}' --package '{out_rel}' --input <段落.json>"}, ensure_ascii=False))
        return 0
    base = _load_json(project / args.from_package) if getattr(args, "from_package", None) else {}
    if header and not inp:
        inp = _load_json(header)
    rev = str(args.revision or inp.get("revision") or "R01")
    raw_cs = inp.get("change_summary") or getattr(args, "change_summary", None)
    cs_list = list(raw_cs) if isinstance(raw_cs, list) else ([str(raw_cs)] if raw_cs else [f"{rev} 编导叙事包"])
    raw_lf = deepcopy(inp.get("locked_facts") if "locked_facts" in inp else (base.get("locked_facts") or []))
    norm_lf = [
        {"fact_id": f"FACT-{i:02d}", "statement": str(f), "source_ref": "project_request.json#kickoff"}
        if isinstance(f, str) else f
        for i, f in enumerate(raw_lf, 1)
    ]
    pkg: dict[str, Any] = {
        "schema_version": "2.0",
        "project_id": str(inp.get("project_id") or base.get("project_id") or f"MSB-{project.name.upper()[:20]}"),
        "revision": rev,
        "status": "candidate",
        "objective": str(inp.get("objective") or args.objective or base.get("objective") or "编写完整连贯的短剧叙事包"),
        "locked_facts": norm_lf,
        "story_paragraphs": deepcopy(base.get("story_paragraphs") or []),
        "dialogues": deepcopy(base.get("dialogues") or []),
        "asset_requirements": deepcopy(base.get("asset_requirements") or []),
        "change_summary": cs_list,
        "open_questions": deepcopy(inp.get("open_questions") if "open_questions" in inp else (base.get("open_questions") or [])),
    }
    if base.get("dialogue_evidence_path"):
        ev = _read_evidence(project, base)
        ev_rel = f"02_编导/最终对白/{rev}_对白审核记录.json"
        if (project / ev_rel).exists() or path.resolve() == (project / ev_rel).resolve():
            raise SystemExit(f"对白证据目标已占用，请指定新修订：{ev_rel}")
        pkg["dialogue_evidence_path"] = ev_rel
        _save_bound(project, path, pkg, {**ev, "revision": rev})
    else:
        write_json(path, pkg)
    print(json.dumps({
        "must_read": build_stage_guidance(project, "creative-director"),
        "initialized": out_rel,
        "revision": rev,
        "cloned_from": getattr(args, "from_package", None),
    }, ensure_ascii=False, indent=2))
    return 0


def _sync_dialogue(ev, dialogue, revision, *, reference, author):
    did = dialogue["dialogue_id"]
    rows = ev["dialogues"]
    row = next((r for r in rows if r["dialogue_id"] == did), None)
    new_line = row is None
    if new_line:
        row = {"dialogue_id": did, "source_ids": [], "speaker_status": "verified"}
        rows.append(row)
    if row.get("text") != dialogue["text"]:
        refs = row["source_ids"]
        if refs:
            original = (row.get("editorial_proposal") or {}).get("original_text") or row["text"]
            if not (ev.get("source_baseline") or row.get("source_assembly")):
                original = next((s["text"] for s in ev["sources"] if s["source_id"] in refs
                                 and dialogue_comparison_text(s["text"]) == dialogue_comparison_text(original)), original)
            row["editorial_proposal"] = {"original_text": original, "proposed_text": dialogue["text"],
                                         "source_ids": refs, "reason": f"{revision} 编导稿修订 {did}"}
        row["origin"] = {"kind": "authorized_revision" if refs else "authored_addition",
                         "reference": reference, "scope": did, "author": author,
                         "purpose": dialogue.get("dramatic_purpose") or "编导稿对白修订", "revision": revision}
        row.pop("verification", None)
        row.pop("verified_timing", None)
    if not new_line and row.get("speaker_id") != dialogue["speaker_id"]:
        row["speaker_status"] = "inferred_unverified"
        row.pop("verification", None)
        row.pop("verified_timing", None)
    row.update({key: dialogue[key] for key in ("speaker_id", "text", "source_paragraph_id")})
    return row


def _sync_bound(project, path, pkg):
    ev = _read_evidence(project, pkg)
    before = deepcopy(ev)
    ordered = [_sync_dialogue(ev, d, pkg["revision"], reference=d["source_ref"], author="creative-director")
               for d in pkg["dialogues"]]
    if len(ordered) != len(ev["dialogues"]):
        raise SystemExit("对白表与已绑定证据范围不一致，请核对删除或重复的对白 ID")
    ev["dialogues"] = ordered
    if ev["dialogues"]:
        validate_dialogue_review(ev, project)
    if ev != before:
        _save_bound(project, path, pkg, ev)
    else:
        pkg["dialogue_evidence_sha256"] = _sha256(project / pkg["dialogue_evidence_path"])
        write_json(path, pkg)


def cmd_put_paragraph(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    pkg_path = project / args.package
    inp = _load_json(Path(args.input).resolve())
    if isinstance(inp, dict) and isinstance(inp.get("story_paragraphs"), list):
        items = inp["story_paragraphs"]
    else:
        items = inp if isinstance(inp, list) else [inp]
    with project_lock(project):
        pkg = _load_json(pkg_path)
        _editable(project, pkg_path, pkg)
        pars = list(pkg.get("story_paragraphs") or [])
        dlgs = list(pkg.get("dialogues") or [])
        after, before = getattr(args, "after", None), getattr(args, "before", None)
        position = len(pars)
        if anchor := (after or before):
            anchor_idx = next((i for i, p in enumerate(pars) if p["paragraph_id"] == anchor), None)
            if anchor_idx is None:
                raise SystemExit(f"找不到插场锚点：{anchor}")
            position = anchor_idx + bool(after)
        for item in items:
            pid = str(item["paragraph_id"])
            p_obj = {"paragraph_id": pid, "text": str(item["text"])}
            idx = next((i for i, p in enumerate(pars) if p.get("paragraph_id") == pid), None)
            if idx is None:
                pars.insert(position, p_obj)
                position += 1
            else:
                for prior in dlgs:
                    if prior.get("status") != "locked" or prior["source_paragraph_id"] != pid:
                        continue
                    anchor_pattern = rf"[（(]{re.escape(prior['dialogue_id'])}[）)]"
                    old_lines = re.findall(rf"^.*{anchor_pattern}.*$", pars[idx]["text"], re.M)
                    new_lines = re.findall(rf"^.*{anchor_pattern}.*$", p_obj["text"], re.M)
                    if old_lines != new_lines:
                        raise SystemExit(f"已锁定对白 {prior['dialogue_id']} 的正文标注不允许改写")
                pars[idx] = p_obj
            for d in item.get("dialogues") or []:
                did = str(d["dialogue_id"])
                if f"（{did}）" not in p_obj["text"] and f"({did})" not in p_obj["text"]:
                    raise SystemExit(f"段落 {pid} 正文中缺少对白锚点标记（{did}）")
                d_idx = next((i for i, x in enumerate(dlgs) if x.get("dialogue_id") == did), None)
                prior = dlgs[d_idx] if d_idx is not None else {}
                d_obj = {
                    **prior,
                    "dialogue_id": did,
                    "speaker_id": str(d.get("speaker_id") or d.get("speaker") or prior["speaker_id"]),
                    "text": str(d["text"]),
                    "source_paragraph_id": pid,
                    "status": str(d.get("status") or prior.get("status") or "confirmed"),
                    "source_ref": str(d.get("source_ref") or prior.get("source_ref") or f"{pkg['revision']} 原创台词"),
                }
                if "performance_intent" in d:
                    d_obj["performance_intent"] = d["performance_intent"]
                if prior.get("status") == "locked" and any(d_obj[key] != prior[key] for key in ("text", "speaker_id", "status")):
                    raise SystemExit(f"已锁定对白 {did} 不允许改词、换说话人或解除锁定")
                if d_idx is None:
                    dlgs.append(d_obj)
                else:
                    dlgs[d_idx] = d_obj
        pkg["story_paragraphs"] = pars
        order = {
            (p["paragraph_id"], did): (i, j)
            for i, p in enumerate(pars)
            for j, did in enumerate(re.findall(r"[（(](DLG-[A-Z0-9-]+)[）)]", p["text"]))
        }
        positions = {p["paragraph_id"]: i for i, p in enumerate(pars)}
        pkg["dialogues"] = sorted(dlgs, key=lambda d: order.get(
            (d["source_paragraph_id"], d["dialogue_id"]),
            (positions.get(d["source_paragraph_id"], len(pars)), len(order)),
        ))
        if pkg.get("dialogue_evidence_path"):
            _sync_bound(project, pkg_path, pkg)
        else:
            write_json(pkg_path, pkg)
    print(json.dumps({"paragraphs": [p["paragraph_id"] for p in pkg["story_paragraphs"]], "dialogues_count": len(pkg["dialogues"])}, ensure_ascii=False))
    return 0


def cmd_put_assets(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        return _put_assets(project, args)


def _put_assets(project, args):
    pkg_path = project / args.package
    pkg = _load_json(pkg_path)
    _editable(project, pkg_path, pkg)
    inp = _load_json(Path(args.input).resolve())
    items = inp if isinstance(inp, list) else list(inp.get("asset_requirements") or [inp])
    kickoff = load_kickoff(project) or {}
    pack = resolve_product_pack(kickoff["product"]) if isinstance(kickoff.get("product"), dict) else None
    pack_paths = []
    if pack:
        pack_paths.append(pack["manifest_path"])
        for r in pack.get("references", []):
            p = Path(r["path"]).resolve()
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                pack_paths.append(str(p))
    all_pids = [p["paragraph_id"] for p in pkg.get("story_paragraphs") or []] or ["STP-01"]
    built = list(pkg.get("asset_requirements") or [])
    for index, a in enumerate(items, 1):
        if not isinstance(a, dict):
            raise ValueError(f"第 {index} 项资产须为 JSON 对象")
        missing = [key for key in ("asset_id", "category", "name")
                   if not isinstance(a.get(key), str) or not a[key].strip()]
        if missing:
            raise ValueError(f"第 {index} 项资产缺少必填字段：{', '.join(missing)}")
        aid = str(a["asset_id"])
        raw_cat = str(a["category"]).upper()
        cat = "LOCATION" if raw_cat in {"ENVIRONMENT", "SCENE"} else raw_cat
        if cat not in CATEGORY_KINDS:
            raise ValueError(f"{aid} 的 category 不合法，可用值：{', '.join(CATEGORY_KINDS)}")
        decisions = ("无需独立图", "复用现有素材", "需要制作", "待定")
        decision = a.get("image_decision", "复用现有素材")
        if decision not in decisions:
            raise ValueError(f"{aid} 的 image_decision 不合法，可用值：{'、'.join(decisions)}")
        entry: dict[str, Any] = {
            "asset_id": aid,
            "category": cat,
            "name": str(a["name"]),
            "narrative_purpose": str(a.get("narrative_purpose") or f"{a['name']} 在剧情中的核心视觉锚点"),
            "source_paragraph_ids": list(a.get("source_paragraph_ids") or all_pids[:1]),
            "identity_constraints": list(a.get("identity_constraints") or [f"{a['name']} 全片外观、材质与比例保持一致"]),
            "required_states": list(a.get("required_states") or ["常规标准状态"]),
            "interactions": list(a.get("interactions") or []),
            "reference_paths": list(a.get("reference_paths") or (pack_paths[:5] if cat == "REAL_PRODUCT" else [])),
            "unknowns": list(a.get("unknowns") or []),
            "image_decision": decision,
            "image_reason": str(a.get("image_reason") or "使用已核对的母版或实物参考锁定本轮外观"),
        }
        if a.get("entity_id"):
            entry["entity_id"] = str(a["entity_id"])
        elif cat == "CHARACTER":
            entry["entity_id"] = f"CHR-{aid.replace('AST-CH-', '').replace('AST-', '')}"
        if cat == "CHARACTER":
            entry["character_type"] = str(a.get("character_type") or "HUMAN")
            if entry["character_type"] in {"HUMAN", "HUMANOID"}:
                kind = str(a.get("character_output_kind") or ("人物1x4" if a.get("board_output_id") else "人物单图"))
                entry["character_output_kind"] = kind
                if a.get("wardrobe_states"):
                    entry["wardrobe_states"] = [
                        {
                            "name": str(w.get("name") or f"{a['name']}造型"),
                            "evidence": str(w.get("evidence") or f"{aid} 母版造型"),
                            **({"output_id": str(w["output_id"])} if w.get("output_id") else {}),
                        }
                        if isinstance(w, dict) else {"name": str(w), "evidence": f"{aid} 母版造型"}
                        for w in a["wardrobe_states"]
                    ]
                else:
                    ws: dict[str, Any] = {
                        "name": str(a.get("wardrobe_name") or f"{a['name']}默认造型"),
                        "evidence": str(a.get("wardrobe_evidence") or f"{aid} 母版造型"),
                    }
                    if kind == "人物1x4":
                        ws["output_id"] = str(a.get("board_output_id") or f"{aid.replace('AST-', '')}_1x4")
                    entry["wardrobe_states"] = [ws]
        elif cat == "LOCATION":
            entry["spatial_scope"] = str(a.get("spatial_scope") or "SINGLE_CONTIGUOUS_SPACE")
        idx = next((i for i, x in enumerate(built) if x.get("asset_id") == aid), None)
        if idx is None:
            built.append(entry)
        else:
            built[idx] = entry
    pkg["asset_requirements"] = built
    write_json(pkg_path, pkg)
    print(json.dumps({"asset_count": len(built), "asset_ids": [x["asset_id"] for x in built]}, ensure_ascii=False))
    return 0


def cmd_confirm_dialogues(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        return _confirm_dialogues(project, args)


def _confirm_dialogues(project, args):
    pkg_path = project / args.package
    pkg = _load_json(pkg_path)
    _editable(project, pkg_path, pkg)
    ev_rel = pkg.get("dialogue_evidence_path")
    if not ev_rel:
        raise SystemExit("叙事包尚未绑定 dialogue_evidence_path")
    ev = _read_evidence(project, pkg)
    overrides: dict[str, str] = {}
    for item in args.set_text or []:
        if "=" not in item:
            raise SystemExit(f"--set-text 格式须为 DLG-ID=新台词：{item}")
        did, txt = item.split("=", 1)
        if not txt.strip():
            raise SystemExit("--set-text 台词不能为空")
        overrides[did.strip()] = txt.strip()
    old_texts = {d["dialogue_id"]: d["text"] for d in pkg.get("dialogues") or []}
    targets = set(getattr(args, "dialogue_id", None) or []) | overrides.keys()
    if getattr(args, "all_dialogues", False):
        targets.update(old_texts)
    if not targets:
        raise SystemExit("请指定 --dialogue-id、--set-text 或 --all-dialogues")
    unknown = targets - (old_texts.keys() & {r["dialogue_id"] for r in ev["dialogues"]})
    if unknown:
        raise SystemExit(f"未知或未绑定证据的 dialogue_id：{sorted(unknown)}")
    for d in pkg.get("dialogues") or []:
        did = d["dialogue_id"]
        if did not in targets:
            continue
        if did in overrides:
            d["text"] = overrides[did]
        d["status"] = "confirmed"
    for p in pkg.get("story_paragraphs") or []:
        txt = p.get("text") or ""
        for did, new_t in overrides.items():
            old_t = old_texts.get(did)
            if old_t and old_t != new_t:
                marker = rf'([（(]{re.escape(did)}[）)]\s*[：:]\s*["“「『]?){re.escape(old_t)}'
                txt = re.sub(marker, lambda match: match[1] + new_t, txt)
        p["text"] = txt
    nar_by_id = {d["dialogue_id"]: d for d in pkg.get("dialogues") or []}
    for did in sorted(targets):
        d = nar_by_id[did]
        row = _sync_dialogue(ev, d, pkg["revision"], reference=args.reference, author=args.reviewer)
        row["speaker_status"] = "verified"
        row["verification"] = {"scope": "dialogue", "dialogue_id": did, "text": d["text"],
                               "speaker_id": d["speaker_id"], "method": "user_confirmation",
                               "reviewer": args.reviewer, "reference": args.reference}
    if args.clear_open_questions:
        pkg["open_questions"] = []
        ev.pop("open_items", None)
    validate_dialogue_review(ev, project)
    _save_bound(project, pkg_path, pkg, ev)
    print(json.dumps({"confirmed_count": len(targets), "dialogue_evidence": ev_rel,
                      "sha256": pkg["dialogue_evidence_sha256"]}, ensure_ascii=False))
    return 0


def cmd_submit_chat_review(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    pkg_rel = args.package
    pkg_path = project / pkg_rel
    pkg = _load_json(pkg_path)
    rev = str(pkg.get("revision") or "R01")
    active = rc.show_change(project).get("active_change")
    chg_id = getattr(args, "change_id", None) or (
        active["change_id"] if isinstance(active, dict) and any(t.get("logical_id") == "narrative.package" for t in (active.get("targets") or [])) else None
    )
    if chg_id and (not active or chg_id != active.get("change_id")
                   or not any(t["logical_id"] == "narrative.package" for t in active["targets"])):
        raise ValueError("请核对活动编导变更案的 change-id")
    if chg_id and active.get("status") == "awaiting_impact_confirmation" and not getattr(args, "impact_ref", None):
        raise ValueError("编导修订仍待影响确认，请用 --impact-ref 提供真实确认凭据")
    existing_ev = pkg.get("dialogue_evidence_path")
    if existing_ev:
        with project_lock(project):
            pkg = _load_json(pkg_path)
            _editable(project, pkg_path, pkg)
            _sync_bound(project, pkg_path, pkg)
    else:
        _editable(project, pkg_path, pkg)
        if pkg.get("dialogues") and (pkg.get("dialogue_evidence") or requires_dialogue_source(load_kickoff(project))):
            raise SystemExit("请先绑定对白溯源记录 dialogue_evidence_path / dialogue_evidence_sha256，再送审")
        ev_cmd = [
            sys.executable, str(REPO / "scripts/visual_stage_cli.py"),
            "init-dialogue-evidence", "--project", str(project), "--narrative", pkg_rel,
        ]
        subprocess.run(ev_cmd, cwd=REPO, env={**dict(__import__("os").environ), "PYTHONPATH": str(REPO / "scripts")}, check=True)
        pkg = _load_json(pkg_path)
    require_schema(pkg, "narrative-package.schema.json", label="narrative.package")
    md_rel = args.reading_output or f"02_编导/阅读稿/{rev}_编导阅读稿.md"
    art_id = args.artifact_id or f"NAR-{rev}"
    prep_cmd = [
        sys.executable, str(REPO / "scripts/review_text_cli.py"),
        "prepare", "--project", str(project),
        "--narrative", pkg_rel, "--output", md_rel, "--chat-review",
    ]
    if not chg_id:
        prep_cmd.extend(["--artifact-id", art_id])
    res = subprocess.run(prep_cmd, cwd=REPO, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"review_text_cli prepare 失败：{res.stderr.strip() or res.stdout.strip()}")
    if chg_id:
        prepared = json.loads(res.stdout)
        if active.get("status") == "awaiting_impact_confirmation":
            rc.confirm_impact(project, change_id=chg_id, approval_ref=args.impact_ref)
        rc.record_candidate(project, change_id=chg_id, artifact_id=art_id, logical_id="narrative.package",
                            artifact_type="narrative.package", candidate_path=pkg_rel, revision=rev, depends_on=[],
                            script_reading=prepared)
    sha = _sha256(pkg_path)
    try:
        kickoff = load_kickoff(project) or {}
    except ValueError:
        kickoff = {}
    product_cfg = kickoff.get("product") if isinstance(kickoff.get("product"), dict) else {}
    promo_phrases = [
        product_cfg[key]
        for key in ("promotion_copy", "promotion_dialogue")
        if isinstance(product_cfg.get(key), str) and product_cfg[key].strip()
    ]
    compliance_warnings = scan_narrative_compliance_warnings(pkg, promotion_copy=promo_phrases)
    chg_flag = f" --change-id '{chg_id}'" if chg_id else ""
    print(json.dumps({
        "ok": True,
        "submitted": art_id,
        "change_id": chg_id,
        "narrative_path": pkg_rel,
        "reading_md": md_rel,
        "sha256": sha,
        "compliance_warnings": compliance_warnings,
        "confirm_command": (
            f".venv/bin/python scripts/stage_context_cli.py confirm-script-in-chat "
            f"--project '{project}' --artifact-id '{art_id}' --path '{pkg_rel}' "
            f"--revision '{rev}' --sha256 '{sha}'{chg_flag} --confirmation-json -"
        ),
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init", help="初始化或从旧版克隆 v2.0 叙事包骨架")
    p1.add_argument("--project", required=True)
    p1.add_argument("--revision", default="R01")
    p1.add_argument("--from-package", help="可选：从旧版叙事包克隆未变段落、对白与资产需求")
    p1.add_argument("--change-summary", action="append", help="修订摘要条目，可重复")
    p1.add_argument("--objective")
    p1.add_argument("--header")
    p1.add_argument("--output")
    p1.set_defaults(func=cmd_init)

    p2 = sub.add_parser("put-paragraph", help="追加或更新单场/多场故事段落与对白（自动检查对白标记）")
    p2.add_argument("--project", required=True)
    p2.add_argument("--package", required=True)
    p2.add_argument("--input", required=True)
    insertion = p2.add_mutually_exclusive_group()
    insertion.add_argument("--after", metavar="STP-ID", help="将新段落插在指定段落后")
    insertion.add_argument("--before", metavar="STP-ID", help="将新段落插在指定段落前")
    p2.set_defaults(func=cmd_put_paragraph)

    p3 = sub.add_parser("put-assets", help="批量写入资产需求（自动补齐人类角色/空间/真实商品默认必填项）")
    p3.add_argument("--project", required=True)
    p3.add_argument("--package", required=True)
    p3.add_argument("--input", required=True)
    p3.set_defaults(func=cmd_put_assets)

    p4 = sub.add_parser("submit-chat-review", help="一键生成原创对白证据（已绑对标证据则自动保留同步哈希）、导出阅读稿并登记待审候选")
    p4.add_argument("--project", required=True)
    p4.add_argument("--package", required=True)
    p4.add_argument("--artifact-id")
    p4.add_argument("--reading-output")
    p4.add_argument("--change-id", help="可选：绑定活动变更案编号（省略时自动检测）")
    p4.add_argument("--impact-ref", help="变更案仍待影响确认时，传已有确认消息的准确引用")
    p4.set_defaults(func=cmd_submit_chat_review)

    p5 = sub.add_parser("confirm-dialogues", help="对标改编项目：按用户对话确认批量核定保留对白/ASR争议句并同步哈希")
    p5.add_argument("--project", required=True)
    p5.add_argument("--package", required=True)
    p5.add_argument("--reference", required=True, help="用户确认对白与说话人的对话依据")
    p5.add_argument("--reviewer", default="用户")
    p5.add_argument("--set-text", action="append", help="可选：校正争议句，格式 DLG-005B=新台词")
    p5.add_argument("--dialogue-id", action="append")
    p5.add_argument("--all-dialogues", action="store_true")
    p5.add_argument("--clear-open-questions", action="store_true")
    p5.set_defaults(func=cmd_confirm_dialogues)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
