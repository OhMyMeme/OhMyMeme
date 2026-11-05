"""旧版本地数据迁移工具：默认 dry-run，--apply 写前强制备份。"""

import argparse
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from ohmymeme.core.adapters.sqlite.repository import (  # noqa: E402
    APPLICATION_ID,
    SCHEMA_VERSION,
    SqliteMemeRepository,
)

_BACKUP_PREFIX = "migration-backup-"


def _backup_target(data_dir: Path) -> Path:
    """生成不与既有备份冲突的备份目录路径（不创建）。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = data_dir / f"{_BACKUP_PREFIX}{stamp}"
    suffix = 1
    while target.exists():
        target = data_dir / f"{_BACKUP_PREFIX}{stamp}-{suffix}"
        suffix += 1
    return target


def _database_state(database_path: Path) -> dict:
    """只读读取版本、表与行数，不写入或改变日志模式。"""
    connection = sqlite3.connect(str(database_path), timeout=5.0)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        counts = {
            table: int(
                connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            )
            for table in tables
        }
    finally:
        connection.close()
    return {
        "user_version": version,
        "application_id": application_id,
        "tables": tables,
        "counts": counts,
    }


def _print_state(label: str, state: dict) -> None:
    """按人类可读格式打印一次数据库状态。"""
    print(f"{label}:")
    print(f"  user_version: {state['user_version']}")
    print(f"  application_id: 0x{state['application_id']:08X}")
    print(f"  数据表: {', '.join(state['tables']) or '(无)'}")
    counts = ", ".join(f"{table}={count}" for table, count in state["counts"].items())
    print(f"  行数: {counts or '(无)'}")


def _journal_versions(data_dir: Path) -> dict[str, int]:
    """读取两本 journal 的版本号，缺失或损坏时返回 -1。"""
    versions: dict[str, int] = {}
    for name in (".import-recovery.json", ".ohmymeme-pull-recovery.json"):
        path = data_dir / name
        if not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            version = record.get("version", -1) if isinstance(record, dict) else -1
        except (OSError, json.JSONDecodeError):
            version = -1
        versions[name] = int(version) if isinstance(version, int) else -1
    return versions


def _convert_manifest(data_dir: Path) -> str | None:
    """把本地旧 manifest 规范化为 v5；不存在则返回 None。"""
    path = data_dir / "meme-index.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version")
    if version == 5:
        return "manifest 已是 v5"
    if version not in (2, 3, 4):
        raise ValueError(f"unsupported_manifest_version:{version}")
    memes = []
    for index, entry in enumerate(data.get("memes", [])):
        if not isinstance(entry, dict):
            raise ValueError("invalid_manifest_entry")
        memes.append(
            {
                "filename": entry["filename"],
                "name": entry.get("name", entry["filename"].rsplit(".", 1)[0]),
                "sha256": entry.get("sha256", ""),
                "file_size": entry.get("file_size", 0),
                "mtime": entry.get("mtime", ""),
                "sort_order": entry.get("sort_order", index),
                "dir": entry.get("dir", ""),
            }
        )
    normalized = {
        "version": 5,
        "memes": memes,
        "collections": data.get("collections", []),
    }
    from ohmymeme.core.manifest_format import ManifestService  # noqa: PLC0415

    ManifestService().parse_data(normalized)
    temp = path.with_name(path.name + ".migrate.tmp")
    temp.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp, path)
    return f"manifest v{version} → v5"


def _dry_run(data_dir: Path, database_path: Path) -> int:
    """只报告当前状态、行数与计划备份位置，不写磁盘。"""
    state = _database_state(database_path)
    print(f"[dry-run] 数据目录: {data_dir}")
    _print_state("当前数据库", state)
    print(f"  备份目标（未创建）: {_backup_target(data_dir)}")
    journals = _journal_versions(data_dir)
    for name, version in journals.items():
        print(f"  journal {name}: version={version}")
    print(
        "  将执行: 备份整个数据目录 → 按当前 schema 升级数据库 "
        f"(user_version {state['user_version']} → {SCHEMA_VERSION}) "
        "→ 本地 manifest 转 v5"
    )
    print("  未写入任何文件；确认后加 --apply。")
    return 0


def _apply(data_dir: Path, database_path: Path) -> int:
    """先整目录备份，再打开仓储触发升级与指纹写入。"""
    journals = _journal_versions(data_dir)
    legacy = [name for name, version in journals.items() if version == 1]
    if legacy:
        print(
            "检测到 journal v1，运行期已不再读取：" + ", ".join(sorted(legacy)),
            file=sys.stderr,
        )
        print("请先用旧版本完成或清理对应任务，再运行本工具。", file=sys.stderr)
        return 2
    before = _database_state(database_path)
    backup = _backup_target(data_dir)
    shutil.copytree(
        data_dir,
        backup,
        ignore=shutil.ignore_patterns(f"{_BACKUP_PREFIX}*"),
    )
    print(f"已备份数据目录: {backup}")
    _print_state("备份前数据库", before)
    try:
        repository = SqliteMemeRepository(database_path)
        try:
            repository.open()
        finally:
            repository.close()
    except Exception:
        print(f"迁移失败，已保留备份: {backup}", file=sys.stderr)
        raise
    after = _database_state(database_path)
    _print_state("迁移后数据库", after)
    manifest_result = _convert_manifest(data_dir)
    if manifest_result:
        print(f"  {manifest_result}")
    if (
        after["user_version"] != SCHEMA_VERSION
        or after["application_id"] != APPLICATION_ID
    ):
        print(f"迁移结果校验失败，已保留备份: {backup}", file=sys.stderr)
        return 1
    print(f"迁移完成：user_version={SCHEMA_VERSION}，备份保留在 {backup}")
    return 0


def _restore(data_dir: Path, backup_dir: Path) -> int:
    """把备份目录内容覆盖回数据目录，不删除备份之外的文件。"""
    if not backup_dir.is_dir():
        print(f"备份目录不存在: {backup_dir}", file=sys.stderr)
        return 2
    shutil.copytree(backup_dir, data_dir, dirs_exist_ok=True)
    print(f"已从 {backup_dir} 恢复到 {data_dir}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="迁移 OhMyMeme 旧版本地数据（默认 dry-run）"
    )
    parser.add_argument("--data-dir", required=True, help="应用数据目录")
    parser.add_argument(
        "--apply", action="store_true", help="先备份再执行迁移（默认只预览）"
    )
    parser.add_argument(
        "--restore-backup", metavar="DIR", help="用指定备份目录覆盖回数据目录"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口：返回进程退出码，不抛出可预期错误。"""
    args = _parser().parse_args(argv)
    data_dir = Path(args.data_dir).expanduser().resolve()
    if args.apply and args.restore_backup:
        print("--apply 与 --restore-backup 不能同时使用", file=sys.stderr)
        return 2
    try:
        if args.restore_backup:
            return _restore(data_dir, Path(args.restore_backup).resolve())
        if not data_dir.is_dir():
            print(f"数据目录不存在: {data_dir}", file=sys.stderr)
            return 2
        database_path = data_dir / "memes.db"
        if not database_path.is_file():
            print(f"未找到数据库文件: {database_path}", file=sys.stderr)
            return 2
        if args.apply:
            return _apply(data_dir, database_path)
        return _dry_run(data_dir, database_path)
    except Exception as error:
        print(f"迁移失败: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
