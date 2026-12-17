"""旧版本地数据迁移工具：默认 dry-run，--apply 写前强制备份。"""

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from ohmymeme.adapters.sqlite.connection import register_collation  # noqa: E402
from ohmymeme.adapters.sqlite.legacy_migration import (  # noqa: E402
    _BACKUP_PREFIX,
    _MANAGED_ENVIRONMENTS,
    _RECOVERY,
    _apply,
    _atomic_bytes,
    _atomic_copy,
    _backup_target,
    _check_database,
    _clear_recovery,
    _database_state,
    _inventory,
    _journal_versions,
    _verify_snapshot,
    _write_recovery,
)
from ohmymeme.adapters.sqlite.ownership import DatabaseLease  # noqa: E402
from ohmymeme.adapters.sqlite.repository import (  # noqa: E402
    APPLICATION_ID,
    SCHEMA_FINGERPRINT,
    SCHEMA_VERSION,
    SqliteMemeRepository,
)
from ohmymeme.domain.config_defaults import DEFAULTS  # noqa: E402


def _print_state(label: str, state: dict) -> None:
    """按人类可读格式打印一次数据库状态。"""
    print(f"{label}:")
    print(f"  user_version: {state['user_version']}")
    print(f"  application_id: 0x{state['application_id']:08X}")
    print(f"  数据表: {', '.join(state['tables']) or '(无)'}")
    counts = ", ".join(f"{table}={count}" for table, count in state["counts"].items())
    print(f"  行数: {counts or '(无)'}")


def _dry_run(data_dir: Path, database_path: Path) -> int:
    """只报告当前状态、行数与计划备份位置，不写磁盘。"""
    if (data_dir / _RECOVERY).exists():
        raise ValueError(
            "migration_recovery_pending: 请运行 --apply 或 --restore-backup"
        )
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


def _resume_recovery(data_dir):
    marker = data_dir / _RECOVERY
    if not marker.exists():
        return
    record = json.loads(marker.read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or record.get("version") != 1
        or record.get("operation") not in ("apply", "restore")
        or record.get("phase") not in ("installing", "restoring")
        or not isinstance(record.get("backup"), str)
    ):
        raise ValueError("invalid_migration_recovery")
    backup = Path(record["backup"])
    if (
        not backup.is_absolute()
        or backup == data_dir
        or backup in data_dir.parents
        or (data_dir in backup.parents and backup.parent != data_dir)
    ):
        raise ValueError("invalid_migration_recovery_backup")
    _restore_snapshot(data_dir, backup)
    if record["operation"] == "restore":
        _reset_restored_deliveries(data_dir)
    _clear_recovery(data_dir)


def _reset_restored_deliveries(data_dir):
    """用户恢复作废旧投递租约；迁移失败回滚不改快照语义。"""
    connection = sqlite3.connect(str(data_dir / "memes.db"))
    register_collation(connection)
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
        if version != SCHEMA_VERSION or application_id != APPLICATION_ID:
            return
        fingerprint = connection.execute(
            "SELECT value FROM schema_meta WHERE key='fingerprint'"
        ).fetchone()
        if fingerprint is None or fingerprint[0] != SCHEMA_FINGERPRINT:
            raise ValueError("restore_schema_mismatch")
        SqliteMemeRepository.reset_restored_events(connection)
    finally:
        connection.close()


def reencrypt_legacy_xor(ciphertext, machine_id):
    """离线读取旧 XOR 密文并写入 Fernet，不改变运行期策略。"""
    from cryptography.fernet import Fernet

    raw = base64.b64decode(ciphertext, validate=True)
    if len(raw) <= 16 or raw[16:].startswith(b"gAAAA"):
        raise ValueError("invalid_legacy_xor")
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine_id.encode(), raw[:16], 600000)
    )
    try:
        plain = bytes(
            value ^ key[index % len(key)] for index, value in enumerate(raw[16:])
        ).decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("invalid_legacy_xor") from error
    salt = os.urandom(16)
    new_key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine_id.encode(), salt, 600000)
    )
    return base64.b64encode(salt + Fernet(new_key).encrypt(plain.encode())).decode()


def _machine_id():
    node = platform.node()
    for name in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        if Path(name).exists():
            try:
                node += Path(name).read_text().strip()
            except OSError:
                pass
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography"
            ) as key:
                node += winreg.QueryValueEx(key, "MachineGuid")[0]
        except OSError:
            pass
    return node


def _decrypt_old(ciphertext, machine_id):
    from cryptography.fernet import Fernet

    raw = base64.b64decode(ciphertext, validate=True)
    if len(raw) <= 16:
        raise ValueError("invalid_legacy_secret")
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine_id.encode(), raw[:16], 600000)
    )
    if raw[16:].startswith(b"gAAAA"):
        return Fernet(key).decrypt(raw[16:]).decode()
    return bytes(
        value ^ key[index % len(key)] for index, value in enumerate(raw[16:])
    ).decode()


def _encrypt_new(plaintext, machine_id):
    from cryptography.fernet import Fernet

    salt = os.urandom(16)
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine_id.encode(), salt, 600000)
    )
    return base64.b64encode(salt + Fernet(key).encrypt(plaintext.encode())).decode()


def _config_keys():
    # 直接使用声明，冻结应用无需访问 Python 源文件。
    return set(DEFAULTS)


def _descriptors(root):
    result = {}
    for path in sorted(root.glob("*/plugin.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        plugin_id = data.get("id")
        if (
            not isinstance(plugin_id, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", plugin_id)
            or plugin_id.endswith(".")
            or plugin_id == "legacy"
        ):
            raise ValueError(f"invalid_descriptor:{path}")
        if plugin_id in result:
            raise ValueError(f"duplicate_descriptor:{plugin_id}")
        data["_migration_source_dir"] = str(path.parent.resolve())
        result[plugin_id] = data
    return result


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_bytes(
        path,
        json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"),
    )


def _upgrade_stored_secrets(value, machine_id):
    if isinstance(value, dict):
        if set(value) == {"$secret"}:
            encrypted = value["$secret"]
            raw = base64.b64decode(encrypted, validate=True)
            if len(raw) <= 16:
                raise ValueError("invalid_plugin_secret")
            if raw[16:].startswith(b"gAAAA"):
                _decrypt_old(encrypted, machine_id)
                return value, False
            return {"$secret": reencrypt_legacy_xor(encrypted, machine_id)}, True
        result = {}
        changed = False
        for key, item in value.items():
            result[key], updated = _upgrade_stored_secrets(item, machine_id)
            changed |= updated
        return result, changed
    if isinstance(value, list):
        result, changed = [], False
        for item in value:
            converted, updated = _upgrade_stored_secrets(item, machine_id)
            result.append(converted)
            changed |= updated
        return result, changed
    return value, False


def _validate_migration_value(descriptor, rule, value):
    root = Path(descriptor["_migration_source_dir"])
    location = descriptor.get("settings", {}).get("schema")
    if not isinstance(location, str):
        raise ValueError("missing_plugin_settings_schema")
    path = (root / location).resolve()
    if root not in path.parents:
        raise ValueError("unsafe_plugin_settings_schema")
    schema = json.loads(path.read_bytes())
    property_schema = schema.get("properties", {}).get(rule["target"])
    if (
        not isinstance(property_schema, dict)
        or (property_schema.get("x-secret") is True) != rule["secret"]
    ):
        raise ValueError("migration_secret_classification_mismatch")
    expected = property_schema.get("type")
    types = {
        "string": str,
        "boolean": bool,
        "integer": int,
        "number": (int, float),
        "object": dict,
        "array": list,
    }
    if expected in types and (
        not isinstance(value, types[expected])
        or (expected in ("integer", "number") and isinstance(value, bool))
    ):
        raise ValueError("invalid_plugin_migration_value")
    if "enum" in property_schema and value not in property_schema["enum"]:
        raise ValueError("invalid_plugin_migration_value")
    if isinstance(value, str):
        if len(value) < property_schema.get("minLength", 0) or len(
            value
        ) > property_schema.get("maxLength", len(value)):
            raise ValueError("invalid_plugin_migration_value")
        pattern = property_schema.get("pattern")
        if pattern is not None and re.search(pattern, value) is None:
            raise ValueError("invalid_plugin_migration_value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < property_schema.get("minimum", value) or value > property_schema.get(
            "maximum", value
        ):
            raise ValueError("invalid_plugin_migration_value")


def _migrate_configuration(candidate, descriptors):
    path = candidate / "config.json"
    original = path.read_bytes() if path.exists() else b"{}"
    config = json.loads(original)
    if not isinstance(config, dict):
        raise ValueError("invalid_configuration")
    legacy_path = candidate / "plugin-data/legacy/config.v1.json"
    if legacy_path.exists():
        legacy = json.loads(legacy_path.read_bytes())
    elif path.exists():
        legacy = dict(config)
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_bytes(original)
        _write_json(
            legacy_path.with_name("config.v1.meta.json"),
            {"base_keys": sorted(_config_keys())},
        )
    else:
        legacy = {}
    if not isinstance(legacy, dict):
        raise ValueError("invalid_legacy_configuration")
    machine_id = _machine_id()
    plugin_root = candidate / "plugin-data"
    if plugin_root.exists():
        for directory in plugin_root.iterdir():
            if (
                directory.is_dir()
                and directory.name != "legacy"
                and directory.name not in descriptors
            ):
                print(f"缺少插件描述符，原始设置保留: {directory.name}")
    mapped = set()
    for plugin_id, descriptor in descriptors.items():
        plugin_legacy = candidate / "plugin-data" / plugin_id / "legacy/config.v1.json"
        source_values = (
            json.loads(plugin_legacy.read_bytes()) if plugin_legacy.exists() else legacy
        )
        if not isinstance(source_values, dict):
            raise ValueError(f"invalid_legacy_configuration:{plugin_id}")
        settings = candidate / "plugin-data" / plugin_id / "settings.json"
        record = (
            json.loads(settings.read_bytes())
            if settings.exists()
            else {"version": 1, "values": {}, "migrations": {}}
        )
        if (
            not isinstance(record, dict)
            or record.get("version") != 1
            or not isinstance(record.get("values"), dict)
            or not isinstance(record.get("migrations"), dict)
        ):
            raise ValueError(f"invalid_plugin_settings:{plugin_id}")
        record["values"], changed = _upgrade_stored_secrets(
            record["values"], machine_id
        )
        for migration in descriptor.get("migrations", []):
            if migration.get("from") != "legacy-flat-config-v1":
                continue
            for rule in migration.get("rules", []):
                source, target = rule["source"], rule["target"]
                identity = json.dumps(rule, sort_keys=True)
                mapped.add(source)
                if (
                    source not in source_values
                    or record["migrations"].get(identity) == "done"
                ):
                    continue
                value = source_values[source]
                if rule.get("secret"):
                    if not isinstance(value, str):
                        raise ValueError(f"invalid_legacy_secret:{plugin_id}:{source}")
                    if not value:
                        continue
                    plain = _decrypt_old(value, machine_id)
                    _validate_migration_value(descriptor, rule, plain)
                    value = {
                        "$secret": _encrypt_new(
                            json.dumps(plain, ensure_ascii=False), machine_id
                        )
                    }
                else:
                    _validate_migration_value(descriptor, rule, value)
                if target in record["values"]:
                    raise ValueError(
                        f"plugin_migration_target_conflict:{plugin_id}:{target}"
                    )
                record["values"][target] = value
                record["migrations"][identity] = "done"
                changed = True
        if changed:
            _write_json(settings, record)
    if "copy_resize_mode" not in config:
        if config.get("experimental_stego") is True:
            config["copy_resize_mode"] = 3
        elif config.get("copy_resize_enabled") is False:
            config["copy_resize_mode"] = 0
    archived = config.get("archived_settings", {})
    if not isinstance(archived, dict):
        raise ValueError("invalid_archived_settings")
    known = _config_keys() | {"archived_settings"}
    for key in list(config):
        if key not in known:
            value = config.pop(key)
            if key not in mapped:
                if key in archived and archived[key] != value:
                    raise ValueError(f"archive_conflict:{key}")
                archived[key] = value
    if archived:
        config["archived_settings"] = archived
    registry_path = candidate / "plugins/installed.json"
    registry = (
        json.loads(registry_path.read_bytes()).get("plugins", {})
        if registry_path.exists()
        else {}
    )
    connection = config.get("sync_connection")
    if connection is None:
        matches = []
        for plugin_id, descriptor in descriptors.items():
            for migration in descriptor.get("migrations", []):
                if migration.get("from") != "legacy-service-selection-v1":
                    continue
                old_value = legacy.get(migration.get("source"))
                aliases = migration.get("aliases", {})
                if isinstance(old_value, str) and old_value in aliases:
                    matches.append((plugin_id, migration, aliases[old_value]))
        if len(matches) > 1:
            raise ValueError("ambiguous_legacy_sync_selection")
        if matches:
            plugin_id, migration, patch = matches[0]
            if plugin_id in registry:
                settings = candidate / "plugin-data" / plugin_id / "settings.json"
                record = (
                    json.loads(settings.read_bytes())
                    if settings.exists()
                    else {"version": 1, "values": {}, "migrations": {}}
                )
                for key, value in patch.items():
                    if key in record["values"] and record["values"][key] != value:
                        raise ValueError("legacy_sync_selection_conflict")
                    record["values"][key] = value
                if patch:
                    _write_json(settings, record)
                connection = {
                    "plugin_id": plugin_id,
                    "service_id": migration["service"],
                    "arguments": {},
                }
                config["sync_connection"] = connection
            else:
                print(f"旧同步插件未安装，连接未设置: {plugin_id}")
    if connection is not None:
        plugin_id = (
            connection.get("plugin_id") if isinstance(connection, dict) else None
        )
        service_id = (
            connection.get("service_id") if isinstance(connection, dict) else None
        )
        descriptor = descriptors.get(plugin_id)
        if (
            plugin_id not in registry
            or descriptor is None
            or not any(
                s.get("id") == service_id and s.get("protocol") == "object-store"
                for s in descriptor.get("services", [])
            )
        ):
            print(f"未知同步连接已清空: {plugin_id}/{service_id}")
            config["sync_connection"] = None
    if path.exists():
        _write_json(path, config)


def _migrate_installed(candidate):
    path = candidate / "plugins/installed.json"
    if not path.exists():
        return
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        raise ValueError("invalid_installed_registry")
    for plugin_id, record in data["plugins"].items():
        if not isinstance(record, dict) or not isinstance(record.get("versions"), dict):
            raise ValueError(f"invalid_installed_plugin:{plugin_id}")
        for version in record["versions"].values():
            if not isinstance(version, dict):
                raise ValueError(f"invalid_installed_plugin:{plugin_id}")
            if version.get("schema_version") != 3:
                version["plugin_upgrade_required"] = True
                print(f"插件需要升级: {plugin_id}")
    _write_json(path, data)


def _convert_flat_backup(source, destination):
    from ohmymeme.domain.paths import is_safe_dir, is_safe_filename

    if source.resolve() == destination.resolve() or destination.exists():
        raise ValueError("backup_output_exists_or_is_source")
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or len(names) > 100000:
            raise ValueError("invalid_backup_entries")
        if "backup.json" not in names or "db/memes.db" not in names:
            raise ValueError("legacy_package_unsupported")
        if (
            any(entry.file_size > 64 * 1024 * 1024 for entry in entries)
            or sum(entry.file_size for entry in entries) > 20 * 1024**3
        ):
            raise ValueError("backup_too_large")
        if any(
            entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            for entry in entries
        ):
            raise ValueError("invalid_backup_compression")
        if any(
            name.startswith("/")
            or "\\" in name
            or any(part in ("..", ".") for part in name.split("/"))
            for name in names
        ):
            raise ValueError("unsafe_backup_path")
        manifest = json.loads(archive.read("backup.json"))
        if not isinstance(manifest, dict) or "file_count" not in manifest:
            raise ValueError("legacy_package_unsupported")
        image_names = [
            name
            for name in names
            if name.startswith("files/") and not name.endswith("/")
        ]
        if any(
            "/" in name[len("files/") :] or not is_safe_filename(name[len("files/") :])
            for name in image_names
        ):
            raise ValueError("legacy_package_not_flat")
        if manifest["file_count"] != len(image_names):
            raise ValueError("backup_file_count_mismatch")
        with tempfile.TemporaryDirectory(
            prefix="ohmymeme-backup-", dir=destination.parent
        ) as temp:
            db = Path(temp) / "memes.db"
            db.write_bytes(archive.read("db/memes.db"))
            _check_database(db)
            connection = sqlite3.connect(db)
            register_collation(connection)
            try:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(memes)")
                }
                rows = (
                    connection.execute(
                        "SELECT filename, rel_path FROM memes"
                    ).fetchall()
                    if "rel_path" in columns
                    else []
                )
            finally:
                connection.close()
            paths = {}
            for name, directory in rows:
                directory = directory or ""
                if (
                    not is_safe_filename(name)
                    or (directory and not is_safe_dir(directory))
                    or (name in paths and paths[name] != directory)
                ):
                    raise ValueError("ambiguous_backup_path")
                paths[name] = directory
            staged = Path(temp) / "converted.zip"
            with zipfile.ZipFile(staged, "w") as output:
                for entry in entries:
                    name = entry.filename
                    if name in image_names:
                        filename = name[len("files/") :]
                        directory = paths.get(filename, "")
                        name = (
                            "files/" + (directory + "/" if directory else "") + filename
                        )
                    if entry.is_dir():
                        continue
                    with archive.open(entry) as src, output.open(name, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
            os.replace(staged, destination)
    print(f"旧备份已转换: {destination}")


def _restore_snapshot(data_dir, backup):
    inventory = _verify_snapshot(backup)
    protected = {_RECOVERY, "memes.db.lease"}
    # 旧快照若已包含环境目录，仍按原库存恢复。
    if _MANAGED_ENVIRONMENTS not in inventory["directories"] and (
        _MANAGED_ENVIRONMENTS not in inventory["files"]
    ):
        protected.add(_MANAGED_ENVIRONMENTS)
    protected.update(
        p.name for p in data_dir.iterdir() if p.name.startswith(_BACKUP_PREFIX)
    )
    if backup.parent == data_dir:
        protected.add(backup.name)
    if protected.intersection(inventory["files"]) or protected.intersection(
        inventory["directories"]
    ):
        raise ValueError("snapshot_protected_name_conflict")
    for relative in inventory["directories"]:
        target = data_dir / relative
        if target.is_symlink():
            target.unlink()
        if target.exists() and not target.is_dir():
            target.unlink()
        target.mkdir(parents=True, exist_ok=True)
    for relative in inventory["files"]:
        target = data_dir / relative
        if target.is_symlink():
            target.unlink()
        if target.is_dir():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_copy(backup / relative, target)
    expected = set(inventory["files"]) | set(inventory["directories"])
    for path in sorted(data_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        relative = path.relative_to(data_dir)
        if relative.parts[0] in protected or relative.as_posix() in expected:
            continue
        if path.is_dir() and not path.is_symlink():
            path.rmdir()
        else:
            path.unlink()
    if _inventory(data_dir, protected) != inventory:
        raise ValueError("restore_verification_failed")
    _check_database(data_dir / "memes.db")


def _restore(data_dir: Path, backup_dir: Path) -> int:
    """验证快照并恢复完整数据目录。"""
    if not data_dir.is_dir() or not backup_dir.is_dir():
        raise ValueError("backup_or_data_directory_missing")
    if (
        backup_dir == data_dir
        or backup_dir in data_dir.parents
        or (data_dir in backup_dir.parents and backup_dir.parent != data_dir)
    ):
        raise ValueError("unsupported_backup_location")
    with DatabaseLease(data_dir / "memes.db"):
        _resume_recovery(data_dir)
        _verify_snapshot(backup_dir)
        _write_recovery(data_dir, backup_dir, "restore")
        _restore_snapshot(data_dir, backup_dir)
        _reset_restored_deliveries(data_dir)
        _clear_recovery(data_dir)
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
        "--plugin-descriptors", default=str(_ROOT / "plugins"), help="插件描述符目录"
    )
    parser.add_argument("--remote-manifest", help="数据目录内的远端清单本地副本")
    parser.add_argument("--legacy-backup", help="旧版扁平备份 ZIP（需离线转换）")
    parser.add_argument("--output", help="旧备份转换后的新 ZIP 路径")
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
        if args.legacy_backup:
            if not args.output or not args.apply:
                print("旧备份转换需指定 --apply --output", file=sys.stderr)
                return 2
            _convert_flat_backup(
                Path(args.legacy_backup).resolve(), Path(args.output).resolve()
            )
            return 0
        if args.restore_backup:
            return _restore(data_dir, Path(args.restore_backup).resolve())
        if not data_dir.is_dir():
            print(f"数据目录不存在: {data_dir}", file=sys.stderr)
            return 2
        database_path = data_dir / "memes.db"
        if not database_path.is_file() and not (
            args.apply and (data_dir / _RECOVERY).is_file()
        ):
            print(f"未找到数据库文件: {database_path}", file=sys.stderr)
            return 2
        if args.apply:
            descriptors = _descriptors(Path(args.plugin_descriptors))

            def migrate_config(candidate):
                # ?????????????????
                _migrate_configuration(candidate, descriptors)
                _migrate_installed(candidate)

            return _apply(
                data_dir,
                database_path,
                Path(args.remote_manifest).resolve() if args.remote_manifest else None,
                recover=_resume_recovery,
                migrate_config=migrate_config,
            )
        return _dry_run(data_dir, database_path)
    except Exception as error:
        print(f"迁移失败: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
