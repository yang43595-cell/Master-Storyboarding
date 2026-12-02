#!/usr/bin/env python3
"""Fast-track CLI for Stage 2 (asset-image-assistant): batch candidate staging, show-round, 1x4 board composition, and asset exclusion."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .core.artifacts import load_manifest, project_path
    from .core.asset_batch_receipt import DIRECT_REQUESTS, direct_receipt_path, validate_asset_batch_targets
    from .core.asset_choice_rules import effective, read_choices
    from .core.asset_refs import current_narrative
    from .core.candidate_test import require_production
    from .core.io import project_lock, read_json, sha256_file, sha256_json, write_json
    from .core.production_handoff import _asset_readiness
    from .core.project_kickoff import load_project_request
    from .core.stage_guidance import build_stage_guidance
else:
    from core.artifacts import load_manifest, project_path
    from core.asset_batch_receipt import DIRECT_REQUESTS, direct_receipt_path, validate_asset_batch_targets
    from core.asset_choice_rules import effective, read_choices
    from core.asset_refs import current_narrative
    from core.candidate_test import require_production
    from core.io import project_lock, read_json, sha256_file, sha256_json, write_json
    from core.production_handoff import _asset_readiness
    from core.project_kickoff import load_project_request
    from core.stage_guidance import build_stage_guidance

REPO = Path(__file__).resolve().parent.parent


def _show_round(project, *, receipts=(), stage_input=None):
    cmd = [sys.executable, str(REPO / "scripts/chat_asset_review.py"), "--project", str(project),
           "--no-open", "show-round"]
    if stage_input is not None:
        cmd.extend(["--stage-input", str(stage_input)])
    for receipt in receipts:
        cmd.extend(["--receipt", str(receipt)])
    res = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"show-round 失败：{res.stderr.strip() or res.stdout.strip()}")
    return json.loads(res.stdout)


def cmd_stage_and_show(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    # The review command holds one project_lock for staging and creating the shown snapshot.
    result = _show_round(project, stage_input=Path(args.input).resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_outline(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    manifest = load_manifest(project)
    nar_entry = next((e for e in manifest.get("artifacts", []) if e.get("logical_id") == "narrative.package" and e.get("status") == "current"), None)
    assets = []
    ready_map: dict[str, list[str]] = {}
    waiting_map: dict[str, str] = {}
    disk_images: list[str] = []
    asset_root = project / "04_资产"
    if asset_root.is_dir():
        for img in sorted(asset_root.rglob("*")):
            if img.is_file() and img.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and "99_历史与废弃" not in img.parts:
                disk_images.append(img.relative_to(project).as_posix())
    manifest_folders = []
    master_root = asset_root / "母版"
    if master_root.is_dir():
        for mp in sorted(master_root.glob("*/visual-asset-manifest.json")):
            try:
                mdoc = read_json(mp)
                manifest_folders.append({
                    "folder": mp.parent.name,
                    "role": mdoc.get("manifest_role") or mdoc.get("status") or "standard",
                    "asset_count": len(mdoc.get("assets") or []),
                })
            except Exception:
                manifest_folders.append({"folder": mp.parent.name, "role": "unreadable"})
    if nar_entry:
        nar = read_json(project / nar_entry["path_or_url"])
        try:
            _, ready_map, waiting_map = _asset_readiness(project, nar)
        except Exception:
            pass
        for a in nar.get("asset_requirements") or []:
            aid = str(a["asset_id"])
            nm = str(a.get("name") or "")
            tokens = [t.lower() for t in (aid, nm) if t]
            matched_disk = [p for p in disk_images if any(tok in p.lower() for tok in tokens)][:5]
            assets.append({
                "asset_id": aid,
                "category": a.get("category"),
                "name": nm,
                "image_decision": a.get("image_decision"),
                "status": "ready" if aid in ready_map else "waiting",
                "confirmed_outputs": ready_map.get(aid, []),
                "waiting_reason": waiting_map.get(aid),
                "disk_candidates": matched_disk,
            })
    print(json.dumps({
        "must_read": build_stage_guidance(project, "asset-image-assistant"),
        "narrative_id": nar_entry["artifact_id"] if nar_entry else None,
        "ready_count": len(ready_map),
        "waiting_count": len(waiting_map),
        "manifest_folders": manifest_folders,
        "total_disk_images_in_04": len(disk_images),
        "asset_requirements": assets,
    }, ensure_ascii=False, indent=2))
    return 0


def _require_quote(quote):
    if not isinstance(quote, str) or not quote.strip():
        raise SystemExit("--quote 须提供用户的非空原话")


def cmd_confirm_round(args: argparse.Namespace) -> int:
    _require_quote(args.quote)
    project = Path(args.project).resolve()
    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    msg = {
        "scope": "all_shown",
        "quote": args.quote,
        "at": now_iso,
        "review_ref": args.review_ref or f"chat-confirm-{args.shown[:12]}",
    }
    cmd = [
        sys.executable, str(REPO / "scripts/chat_asset_review.py"),
        "--project", str(project), "--no-open",
        "confirm", "--shown", args.shown, "--confirmation-json", "-",
    ]
    res = subprocess.run(cmd, cwd=REPO, input=json.dumps(msg, ensure_ascii=False), capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"confirm 失败：{res.stderr.strip() or res.stdout.strip()}")
    out = {"round_confirmed": json.loads(res.stdout)}
    if args.compose_boards:
        comp = subprocess.run(
            [sys.executable, str(REPO / "scripts/chat_asset_review.py"), "--project", str(project), "--no-open", "compose-boards"],
            cwd=REPO, capture_output=True, text=True,
        )
        if comp.returncode != 0:
            raise SystemExit(f"compose-boards 失败：{comp.stderr.strip() or comp.stdout.strip()}")
        comp_json = json.loads(comp.stdout)
        out["composed_boards"] = comp_json
        if args.auto_confirm_boards and comp_json.get("shown"):
            b_shown = str(comp_json["shown"])
            if not (args.boards_quote or "").strip():
                raise SystemExit(f"拼版 {b_shown} 已生成待审；自动确认须提供该成品的 --boards-quote")
            b_msg = {
                "scope": "all_shown",
                "quote": args.boards_quote,
                "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                "review_ref": getattr(args, "boards_review_ref", None) or f"chat-confirm-boards-{b_shown[:12]}",
            }
            b_res = subprocess.run(
                [sys.executable, str(REPO / "scripts/chat_asset_review.py"), "--project", str(project), "--no-open",
                 "confirm", "--shown", b_shown, "--confirmation-json", "-"],
                cwd=REPO, input=json.dumps(b_msg, ensure_ascii=False), capture_output=True, text=True,
            )
            if b_res.returncode != 0:
                raise SystemExit(f"拼版 confirm 失败：{b_res.stderr.strip() or b_res.stdout.strip()}")
            out["boards_confirmed"] = json.loads(b_res.stdout)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _rebind_receipts(project):
    require_production(project)
    story = current_narrative(project)
    entries = [entry for entry in load_manifest(project)["artifacts"] if entry["logical_id"] == "narrative.package"]
    current = next(entry for entry in entries if entry["status"] == "current")
    choices = read_choices(project)
    requirements = {req["asset_id"]: req for req in effective(story, choices)}
    current_source = {req["asset_id"]: req for req in story["asset_requirements"]}
    planned = load_project_request(project).get("asset_review_targets")
    sources = {(current["artifact_id"], current["checksum"]): current_source}
    updates = []
    receipts = set()
    conflicts = set()
    for path in sorted((project / DIRECT_REQUESTS).glob("*.json")):
        if not path.resolve().is_relative_to(project):
            continue
        binding = read_json(path)
        if binding.get("skill") != "asset-image-assistant" or binding.get("request_sha256") != path.stem:
            continue
        targets = validate_asset_batch_targets(binding["targets"])
        if planned is not None and not set(targets).intersection(planned):
            continue
        receipt = project_path(project, direct_receipt_path(binding, path.stem))
        if not receipt.is_relative_to(project) or not receipt.is_file():
            continue
        request = project_path(project, binding["request"])
        if not request.is_relative_to(project) or not request.is_file() or sha256_file(request) != path.stem:
            continue
        batch = read_json(receipt)
        if batch.get("request_sha256") != path.stem or batch.get("context_id"):
            continue
        source_key = (binding["narrative_id"], binding["narrative_sha256"])
        if source_key not in sources:
            entry = next((entry for entry in entries if (entry["artifact_id"], entry.get("checksum")) == source_key), None)
            snapshot = {}
            if entry:
                original = project_path(project, entry["path_or_url"])
                if original.is_relative_to(project) and original.is_file() and sha256_file(original) == source_key[1]:
                    snapshot = {req["asset_id"]: req for req in read_json(original)["asset_requirements"]}
            sources[source_key] = snapshot
        source = sources[source_key]
        frozen = binding.get("requirement_sha256", {})
        hashes = {}
        for ast in sorted({target.partition("@")[0] for target in targets}):
            requirement = requirements.get(ast)
            if not requirement or requirement.get("image_decision") not in ("需要制作", "复用现有素材"):
                conflicts.add(ast)
                continue
            requirement_sha = sha256_json(requirement)
            old = source.get(ast)
            if ((source and old != current_source.get(ast))
                    or (frozen.get(ast) or (sha256_json(old) if old else None)) != requirement_sha):
                conflicts.add(ast)
                continue
            hashes[ast] = requirement_sha
        updates.append((path, {**binding, "narrative_id": current["artifact_id"],
                               "narrative_sha256": current["checksum"], "requirement_sha256": hashes}))
        receipts.add(receipt)
    if conflicts:
        raise SystemExit("资产需求已变化或缺旧版核验依据，不能沿用：" + "、".join(sorted(conflicts)))
    if not receipts:
        raise SystemExit("未找到可重绑的直做图片请求与回执记录")
    for path, binding in updates:
        write_json(path, binding)
    return sorted(receipts)


def cmd_rebind_unchanged(args: argparse.Namespace) -> int:
    _require_quote(args.quote)
    project = Path(args.project).resolve()
    with project_lock(project):
        receipts = _rebind_receipts(project)
    shown_info = _show_round(project, receipts=receipts)
    if not shown_info.get("shown"):
        print(json.dumps(shown_info, ensure_ascii=False, indent=2))
        return int(shown_info.get("status") != "already_confirmed")
    args.shown = str(shown_info["shown"])
    args.auto_confirm_boards = args.auto_confirm_boards or args.boards_quote is not None
    return cmd_confirm_round(args)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p0 = sub.add_parser("outline", help="输出本关产品/规范必读小抄与待制作资产清单")
    p0.add_argument("--project", required=True)
    p0.set_defaults(func=cmd_outline)

    p1 = sub.add_parser("stage-and-show", help="一键复制候选图、切片直做批次回执并运行 show-round")
    p1.add_argument("--project", required=True)
    p1.add_argument("--input", required=True)
    p1.set_defaults(func=cmd_stage_and_show)

    p2 = sub.add_parser("confirm-round", help="确认整轮展示图，并可选一键完成 1x4 人物拼版与确认")
    p2.add_argument("--project", required=True)
    p2.add_argument("--shown", required=True)
    p2.add_argument("--quote", required=True)
    p2.add_argument("--review-ref")
    p2.add_argument("--compose-boards", action="store_true")
    p2.add_argument("--auto-confirm-boards", action="store_true")
    p2.add_argument("--boards-quote")
    p2.add_argument("--boards-review-ref")
    p2.set_defaults(func=cmd_confirm_round)

    p3 = sub.add_parser("rebind-unchanged", help="编导升版但资产需求未变时，将既有已确认候选重绑至新版叙事包并确认")
    p3.add_argument("--project", required=True)
    p3.add_argument("--quote", required=True)
    p3.add_argument("--review-ref")
    p3.add_argument("--compose-boards", action="store_true", default=True)
    p3.add_argument("--auto-confirm-boards", action="store_true")
    p3.add_argument("--boards-quote")
    p3.add_argument("--boards-review-ref")
    p3.set_defaults(func=cmd_rebind_unchanged)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
