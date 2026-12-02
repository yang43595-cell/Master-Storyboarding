"""Seed a registered blank variant canvas from its finalized source."""
import argparse
from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.io import project_lock, read_json, sha256_json, write_json
from scripts.core.project_kickoff import canvas_target_identity, load_kickoff
from scripts.core.project_variant import SEED_INTENT, SEED_RECEIPT, prune_canvas_for_variant
from scripts.core.redframe_draft_ui import open_workspace
from scripts.core.redframe_workspace import RedframeWorkspace, _canvas_id


def seed(project, *, dry_run=False):
    project = Path(project).resolve()
    with nullcontext() if dry_run else project_lock(project):
        return _seed(project, dry_run=dry_run)


def _seed(project, *, dry_run):
    canvas = (load_kickoff(project) or {}).get("canvas") or {}
    origin = canvas.get("variant_of_canvas")
    if not origin:
        raise ValueError("变体缺少 variant_of_canvas")
    identity = canvas_target_identity(canvas)
    identity["canvasId"] = _canvas_id(identity["target_url"])
    source_identity = canvas_target_identity(origin)
    intent_path = project / SEED_INTENT
    receipt_path = project / SEED_RECEIPT
    completed = read_json(receipt_path) if receipt_path.is_file() else None
    intent = read_json(intent_path) if intent_path.is_file() else None
    if (isinstance(completed, dict) and "target_url" not in completed
            and "target_project_id" not in completed and completed.get("dry_run") is False
            and completed.get("canvasId") == identity["canvasId"]
            and completed.get("canvas_file") == identity["canvas_file"]):
        completed = {**completed, **identity, "source_target": source_identity,
                     "target_expected_sha256": completed.get("target_sha256")}
    for record in (intent, completed):
        if record is not None and (not isinstance(record, dict) or any(
                record.get(key) != value for key, value in identity.items())
                or record.get("source_target") != source_identity):
            raise ValueError("已有备种记录的源或目标画布身份不一致")

    sys.path.insert(0, str(Path.home() / ".local/share/codex-headless-browser"))
    from headless_edge import task_browser

    with open_workspace(task_browser, identity["target_url"], identity["target_project_id"],
                        canvas_file=identity["canvas_file"], image_preload_scope=ExitStack()) as target:
        source = RedframeWorkspace(target.page, source_identity["target_project_id"],
                                   canvas_file=source_identity["canvas_file"],
                                   target_url=source_identity["target_url"], allow_other_canvas=True)
        graph = source.read_canvas()
        source_hash = sha256_json(graph)
        pruned, stats = prune_canvas_for_variant(graph)
        expected = sha256_json(pruned)
        baseline = target.read_canvas()
        baseline_sha = sha256_json(baseline)
        prior = intent if intent is not None else completed
        if prior is None:
            if baseline["nodes"] or baseline["edges"]:
                raise ValueError("目标画布非空，拒绝覆盖")
            prior = {**identity, "source_target": source_identity, "stats": stats, "source_sha256": source_hash,
                     "target_before_sha256": baseline_sha, "target_expected_sha256": expected}
        elif (prior.get("source_sha256") != source_hash or prior.get("target_expected_sha256") != expected
                or completed is not None and (
                    completed.get("target_sha256") != expected or baseline_sha != expected)):
            raise ValueError("画布内容与备种记录的源或目标 SHA256 不一致")
        if baseline_sha not in {expected, prior.get("target_before_sha256")}:
            raise ValueError("目标画布内容与备种登记不一致，拒绝覆盖")
        if baseline_sha != expected and (baseline["nodes"] or baseline["edges"]):
            raise ValueError("目标画布非空，拒绝覆盖")
        if dry_run:
            return {**prior, "dry_run": True}
        if intent is None and completed is None:
            write_json(intent_path, prior)
        if baseline_sha != expected:
            target.write_canvas(baseline, pruned)
        target.page.reload(wait_until="domcontentloaded", timeout=30_000)
        observed = target.read_canvas()
        source_after = sha256_json(source.read_canvas())
        if source_after != source_hash:
            raise ValueError("源画布 SHA256 已变化")
        if sha256_json(observed) != expected:
            raise ValueError("目标画布回读节点、连线或画布内容不一致")
        receipt = {**prior, "dry_run": False, "source_after_sha256": source_after, "target_sha256": expected}
        if not intent_path.is_file():
            write_json(intent_path, prior)
        if receipt != completed or intent is None:
            write_json(receipt_path, receipt)
        return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True).add_parser("seed")
    command.add_argument("--project", type=Path, required=True)
    command.add_argument("--dry-run", action="store_true", help="只读核对并输出裁剪统计")
    args = parser.parse_args(argv)
    try:
        result = seed(args.project, dry_run=args.dry_run)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
