"""Seed a registered blank variant canvas from its finalized source."""
import argparse
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.io import sha256_json, write_json
from scripts.core.project_kickoff import load_kickoff, resolve_canvas_file
from scripts.core.project_variant import SEED_RECEIPT, prune_canvas_for_variant
from scripts.core.redframe_draft_ui import open_workspace
from scripts.core.redframe_workspace import RedframeWorkspace, _canvas_id


def seed(project, *, dry_run=False):
    canvas = (load_kickoff(project) or {}).get("canvas") or {}
    origin = canvas.get("variant_of_canvas")
    if not origin:
        raise ValueError("变体缺少 variant_of_canvas")
    filename = resolve_canvas_file(canvas)
    source_file = resolve_canvas_file(origin)

    sys.path.insert(0, str(Path.home() / ".local/share/codex-headless-browser"))
    from headless_edge import task_browser

    with open_workspace(task_browser, canvas["target_url"], canvas["target_project_id"],
                        canvas_file=filename) as target:
        source = RedframeWorkspace(target.page, origin["target_project_id"], canvas_file=source_file)
        graph = source.read_canvas()
        source_hash = sha256_json(graph)
        empty = target.read_canvas()
        if empty["nodes"] or empty["edges"]:
            raise ValueError("目标画布非空，拒绝覆盖")
        pruned, stats = prune_canvas_for_variant(graph)
        receipt = dict(canvas_file=filename, canvasId=_canvas_id(canvas["target_url"]), stats=stats,
                       dry_run=dry_run, source_sha256=source_hash, target_before_sha256=sha256_json(empty))
        if dry_run:
            return receipt
        target.write_canvas(empty, pruned)
        observed = target.read_canvas()
        source_after = sha256_json(source.read_canvas())
        if source_after != source_hash:
            raise ValueError("源画布 SHA256 已变化")
        if sha256_json(observed) != sha256_json(pruned):
            raise ValueError("目标画布回读节点、连线或画布内容不一致")
        receipt.update(source_after_sha256=source_after, target_sha256=sha256_json(observed))
        write_json(project / SEED_RECEIPT, receipt)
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
