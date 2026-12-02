from __future__ import annotations

import errno
import hashlib
import inspect
import json
import os
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
import shutil
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_stage_json(path: Path, *, default: Any) -> Any:
    from .errors import StageContextError
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StageContextError(f"无法读取 JSON：{path}: {exc}") from exc


def _replace_with_windows_retry(source: Path, destination: Path) -> None:
    """Retry the short sharing violation Windows can raise during concurrent replaces."""
    for attempt in range(5):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.01)


def _atomic_temp_path(path: Path) -> Path:
    """Keep atomic temp names bounded for deep Windows runtime directories."""
    return path.with_name(f".tmp-{os.getpid():x}-{uuid.uuid4().hex[:12]}")


def write_json(path: Path, value: Any) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def write_text(path: Path, value: str) -> None:
    """Atomically write UTF-8 text with stable LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = _atomic_temp_path(path)
    try:
        temp.write_bytes(value.replace("\r\n", "\n").encode("utf-8"))
        _replace_with_windows_retry(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_text_if_changed(path: Path, value: str) -> bool:
    """Opt-in for derived context files; preserve normal business-write semantics."""
    try:
        if path.read_bytes() == value.encode('utf-8'):
            return False
    except FileNotFoundError:
        pass
    write_text(path, value)
    return True


def write_bytes(path: Path, value: bytes) -> None:
    """Atomically replace a binary file and always clean the unique temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = _atomic_temp_path(path)
    try:
        temp.write_bytes(value)
        _replace_with_windows_retry(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalized_text_sha256(path: Path) -> str:
    """文本文件的跨环境稳定哈希：先剥离 UTF-8 BOM，再把行结束统一为 LF。

    仓库文本按 LF 提交，但干净检出（Windows system core.autocrlf=true）会转成 CRLF，
    且编辑器可能反复开关 BOM（记事本 .NET/Excel 导出）；原始字节哈希会因此跨环境
    误报内容变化。本函数把 BOM 与换行这两类「编码伪差异」归一化后取哈希，保证
    LF/CRLF/带 BOM 三种形态内容等价。口播源哈希（VOICEOVER_HASH_MODE=normalized_text_v1）
    与 knowledge context 必读参考哈希统一使用此约定。
    """
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalized).hexdigest()


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


PROJECT_LOCK_RELATIVE = Path("00_项目管理") / ".revision-control.lock"
TRANSACTION_ROOT = Path("00_项目管理") / "revision_transactions"


@contextmanager
def file_lock(lock_path: Path, *, timeout_seconds: float = 10.0) -> Iterator[None]:
    """Reentrant thread/process lock; the OS releases it if its owner exits.

    Keep the file in place: unlinking it would let another descriptor lock a
    different inode. File age and leftover diagnostic text never grant ownership.
    """
    lock_path = Path(lock_path).resolve()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Both `core.io` and `scripts.core.io` may be imported in one interpreter.
    # Ownership must be shared across those aliases, but never across threads/PIDs.
    thread = threading.current_thread()
    if not hasattr(thread, "_msb_file_lock_handles"):
        thread._msb_file_lock_handles = {}
    held = thread._msb_file_lock_handles
    key = (os.getpid(), str(lock_path))
    if key in held:
        yield
        return

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as handle:
        # msvcrt permits locking past EOF; do not write anything before ownership.
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"无法获取黑箱状态锁：{lock_path}") from exc
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        held[key] = handle
        try:
            handle.seek(0)
            handle.write(json.dumps({"pid": os.getpid(), "created_at": utc_now()}).encode())
            handle.truncate()
            yield
        finally:
            held.pop(key)
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# A compound revision reads its own provisional ledgers under the existing project lock.
# Other readers continue to see the committed version until the single journal commit.
_peer = sys.modules.get("core.io" if __name__ == "scripts.core.io" else "scripts.core.io")
_ledger_preview = getattr(_peer, "_ledger_preview", None) or ContextVar("ledger_preview", default=None)


_REVISION_PREVIEW = PROJECT_LOCK_RELATIVE.parent / ".patch-revision-preview"


def _release_preview(project, directory):
    """Release only provisional hard links owned by this preparation, even after a crash."""
    if directory != directory.resolve() or not directory.is_dir():
        raise ValueError(f"返修暂存目录异常：{directory}")
    record = directory / "outputs.json"
    if not record.exists():
        leftovers = list(directory.iterdir())
        if any(not item.name.startswith(".tmp-") or item.is_symlink() or not item.is_file()
               for item in leftovers):
            raise ValueError(f"返修暂存目录存在未登记文件：{directory}")
        for item in leftovers:
            item.unlink()
        directory.rmdir()
        return
    metadata = read_json(record)
    if record.is_symlink() or not isinstance(metadata, dict) or metadata.get("kind") != "patch-revision-preview":
        raise ValueError(f"无法识别返修暂存凭据：{record}")
    for index, relative in enumerate(metadata["outputs"]):
        path = project / relative
        source = directory / f"output-{index}"
        if (Path(relative).is_absolute() or path != path.resolve() or not path.is_relative_to(project)
                or path.is_relative_to(directory) or path.suffix != ".json"):
            raise ValueError(f"返修暂存文件路径异常：{path}")
        if source.is_file() and path.is_file() and path.samefile(source):
            path.unlink()
    shutil.rmtree(directory)


@contextmanager
def preview_revision_ledgers(project, outputs):
    directory = project / _REVISION_PREVIEW
    directory.mkdir(mode=0o700)
    staged = {}
    sources = {path: directory / f"output-{i}" for i, path in enumerate(outputs)}
    token = _ledger_preview.set((project, directory, staged))
    try:
        write_json(directory / "outputs.json", {"kind": "patch-revision-preview",
                   "outputs": [path.relative_to(project).as_posix() for path in outputs]})

        def write_output(path, value):
            path = Path(path)
            write_json(sources[path], value)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Validators open the exact final path and bind it into their fingerprints.
            # A hard link cannot replace an existing file and remains identifiable after interruption.
            os.link(sources[path], path)

        yield staged, write_output
    finally:
        _ledger_preview.reset(token)
        _release_preview(project, directory)


def ledger_read_path(path):
    preview = _ledger_preview.get()
    return preview[2].get(path, path) if preview else path


def stage_revision_ledgers(project, updates):
    preview = _ledger_preview.get()
    if preview is None or preview[0] != project:
        return False
    for path, value in updates.items():
        destination = preview[1] / "ledgers" / path.relative_to(project)
        if isinstance(value, bytes):
            write_bytes(destination, value)
        else:
            write_json(destination, value)
        preview[2][path] = destination
    return True


def recover_transactions(project: Path, *, read_json_fn=None) -> list[dict[str, Any]]:
    """Finish committed intents and safely close prepared-but-undecided work."""
    from .errors import RevisionControlError

    load_json = read_json if read_json_fn is None else read_json_fn
    project = project.resolve()
    root = project / TRANSACTION_ROOT
    if root != root.resolve() or (root.exists() and not root.is_dir()):
        raise RevisionControlError(f"事务根目录无效：{root}")
    if not root.is_dir():
        return []
    lock_path = project / PROJECT_LOCK_RELATIVE
    if lock_path != lock_path.resolve():
        raise RevisionControlError(f"事务锁路径无效：{lock_path}")
    outcomes: list[dict[str, Any]] = []
    with file_lock(lock_path):
        for tx_dir in sorted(path for path in root.iterdir() if path.is_dir()):
            if tx_dir.is_symlink():
                raise RevisionControlError(f"事务目录不得使用符号链接：{tx_dir}")
            transaction_path = tx_dir / "transaction.json"
            intent_path = tx_dir / "commit_intent.json"
            result_path = tx_dir / "result.json"
            result = read_transaction_record(result_path, load_json)
            # Completed journals are history: do not reparse their full payload
            # or repeatedly rewrite an already-aborted preparation.
            if result and result.get("state") in ("committed", "aborted"):
                if (result["state"] == "committed" and transaction_path.is_file() and intent_path.is_file()
                        and not (transaction_path.is_symlink() or intent_path.is_symlink())):
                    continue
                if result["state"] == "aborted" and not (intent_path.exists() or intent_path.is_symlink()):
                    continue
                raise RevisionControlError(f"事务结果与提交意图不一致：{result_path}")

            intent = read_transaction_record(intent_path, load_json)
            transaction = read_transaction_record(transaction_path, load_json)
            if transaction is not None and transaction.get("transaction_id") != tx_dir.name:
                raise RevisionControlError(f"事务编号与目录不一致：{transaction_path}")
            if intent is None:
                write_json(result_path, {"state": "aborted", "recovered_at": utc_now()})
                outcomes.append({"transaction_id": tx_dir.name, "state": "aborted"})
                continue
            if transaction is None:
                raise RevisionControlError(f"已有提交意图但缺少事务记录：{transaction_path}")
            records = validate_transaction_intent(intent_path, transaction, intent)
            # Check every target before replacing any: older code could accept
            # a later write while this intent was pending. Preserve that work.
            recovery_files = []
            targets = set()
            for record in records:
                raw_path = record.get("path")
                before_exists = record.get("before_exists")
                before_hash = record.get("before_sha256")
                after_hash = record.get("after_sha256")
                if (not isinstance(raw_path, str) or not raw_path or "\0" in raw_path
                        or (os.name == "nt" and ":" in raw_path)
                        or type(before_exists) is not bool or not _is_sha256(after_hash)
                        or (not _is_sha256(before_hash) if before_exists else before_hash is not None)):
                    raise RevisionControlError(f"事务目标文件记录无效：{transaction_path}")
                relative = Path(raw_path)
                if relative.is_absolute() or relative.as_posix() != raw_path or ".." in relative.parts:
                    raise RevisionControlError(f"事务恢复路径无效：{raw_path}")
                target = project / relative
                after_path = tx_dir / "after" / relative
                resolved = target.resolve()
                if (target != resolved or not resolved.is_relative_to(project) or resolved == project
                        or resolved.is_relative_to(root) or resolved == lock_path
                        or after_path != after_path.resolve()):
                    raise RevisionControlError(f"事务恢复路径无效：{target}")
                if resolved in targets:
                    raise RevisionControlError(f"事务恢复目标重复：{target}")
                targets.add(resolved)
                for parent in target.parents:
                    if parent == project:
                        break
                    if parent.exists() and not parent.is_dir():
                        raise RevisionControlError(f"事务目标的上级目录已变化：{parent}")
                content = after_path.read_bytes() if after_path.is_file() else None
                if content is None or hashlib.sha256(content).hexdigest() != after_hash:
                    raise RevisionControlError(f"事务恢复失败，暂存内容损坏：{after_path}")
                current_digest = sha256_file(target) if target.is_file() else None
                if (target.exists() and not target.is_file()) or current_digest not in {before_hash, after_hash}:
                    raise RevisionControlError(f"事务目标已被其他任务更新，拒绝覆盖；请保留现场核对：{target}")
                if current_digest != after_hash:
                    recovery_files.append((target, content))
            for target, content in recovery_files:
                write_bytes(target, content)
            write_json(result_path, {"state": "committed", "recovered_at": utc_now()})
            outcomes.append({"transaction_id": tx_dir.name, "state": "committed"})
    return outcomes


def read_transaction_record(path: Path, load_json=read_json) -> dict[str, Any] | None:
    """Read a journal record with an exact-path error for unusable payloads."""
    from .errors import RevisionControlError

    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RevisionControlError(f"事务记录不是普通文件：{path}")
    if not path.is_file():
        return None
    try:
        value = load_json(path)
    except (OSError, ValueError) as exc:
        raise RevisionControlError(f"事务记录不可读：{path}：{exc}") from exc
    if not isinstance(value, dict):
        raise RevisionControlError(f"事务记录须为 JSON 对象：{path}")
    return value


def validate_transaction_intent(path: Path, transaction: dict, intent: dict) -> list[dict]:
    """Match the durable intent to the prepared journal before replay."""
    from .errors import RevisionControlError

    records = transaction.get("files")
    if (intent.get("transaction_id") != path.parent.name or not isinstance(records, list) or not records
            or any(not isinstance(record, dict) for record in records)
            or intent.get("files") != [
                {"path": record.get("path"), "after_sha256": record.get("after_sha256")}
                for record in records
            ]):
        raise RevisionControlError(f"提交意图与事务编号或目标文件不一致：{path}")
    return records


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


@contextmanager
def project_lock(project_root: Path):
    """Recover decided writes before another project writer reads its inputs."""
    project_root = Path(project_root).resolve()
    with file_lock(project_root / PROJECT_LOCK_RELATIVE):
        directory = project_root / _REVISION_PREVIEW
        preview = _ledger_preview.get()
        if preview and preview[0] == project_root:
            # The enclosing patch holds this lock and has already recovered the journals.
            yield
            return
        if directory.exists():
            _release_preview(project_root, directory)
        recover_transactions(project_root)
        yield


def project_locked(function):
    """Hold the project lock across a read/modify/write operation (first argument)."""
    parameter = next(iter(inspect.signature(function).parameters))

    @wraps(function)
    def locked(*args, **kwargs):
        root = args[0] if args else kwargs[parameter]
        with project_lock(root):
            return function(*args, **kwargs)

    return locked
