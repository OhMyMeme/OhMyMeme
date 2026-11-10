"""旧版本地数据迁移工具：默认 dry-run，--apply 写前强制备份。"""

import argparse
import ast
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
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from ohmymeme.adapters.sqlite.connection import register_collation  # noqa: E402
from ohmymeme.adapters.sqlite.ownership import DatabaseLease  # noqa: E402
from ohmymeme.adapters.sqlite.repository import (  # noqa: E402
    APPLICATION_ID,
    SCHEMA_FINGERPRINT,
    SCHEMA_VERSION,
    SqliteMemeRepository,
)

_BACKUP_PREFIX = "migration-backup-"
_RECOVERY = ".migration-recovery.json"
_SNAPSHOT = ".migration-snapshot.json"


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
    # immutable 避免 SQLite 创建或修改 WAL/SHM；存在 WAL 时不能忽略已提交数据。
    wal = database_path.with_name(database_path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("wal_present: 无法无写入地读取 WAL，请先关闭应用并处理恢复")
    connection = sqlite3.connect(
        database_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    register_collation(connection)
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
                connection.execute(
                    'SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"'
                ).fetchone()[0]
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
    for name in (
        ".import-recovery.json",
        ".ohmymeme-pull-recovery.json",
        ".ohmymeme-storage-recovery.json",
    ):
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
        from ohmymeme.domain.manifest import ManifestService  # noqa: PLC0415

        ManifestService().parse_data(data)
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
    from ohmymeme.domain.manifest import ManifestService  # noqa: PLC0415

    ManifestService().parse_data(normalized)
    temp = path.with_name(path.name + ".migrate.tmp")
    temp.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp, path)
    return f"manifest v{version} → v5"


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


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _inventory(root, excluded=()):
    files, directories = {}, []
    excluded = set(excluded)
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] in excluded:
            continue
        if path.is_symlink():
            raise ValueError(f"symlink_unsupported:{path}")
        if path.is_dir():
            directories.append(relative.as_posix())
        elif path.is_file():
            files[relative.as_posix()] = _digest(path)
        else:
            raise ValueError(f"unsupported_file:{path}")
    return {"files": files, "directories": sorted(directories)}


def _atomic_bytes(path, content):
    # 同目录临时文件保证 replace 同卷；每次重试都可覆盖未完成的临时文件。
    fd, name = tempfile.mkstemp(prefix=".migration-tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _sync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _atomic_copy(source, target):
    fd, name = tempfile.mkstemp(prefix=".migration-tmp-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as dest, source.open("rb") as src:
            shutil.copyfileobj(src, dest, length=1024 * 1024)
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(name, target)
        _sync_dir(target.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _sync_dir(path):
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_recovery(data_dir, backup, operation):
    record = {
        "version": 1,
        "backup": str(backup.resolve()),
        "operation": operation,
        "phase": "restoring" if operation == "restore" else "installing",
    }
    _atomic_bytes(data_dir / _RECOVERY, json.dumps(record).encode("utf-8"))


def _clear_recovery(data_dir):
    (data_dir / _RECOVERY).unlink()
    _sync_dir(data_dir)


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
    # 只读取当前配置声明，不实例化配置或调用运行期写入口。
    tree = ast.parse((_SRC / "ohmymeme/domain/config_defaults.py").read_text(encoding="utf-8"))
    assignment = next(
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in n.targets)
    )
    return set(ast.literal_eval(assignment.value))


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


def _snapshot(data_dir, database_path, backup):
    # 目录资产与 SQLite 快照分开复制；不复制 WAL 或共享内存。
    if (data_dir / _SNAPSHOT).exists():
        raise ValueError("reserved_snapshot_name_exists")
    backup.mkdir()
    for item in data_dir.iterdir():
        if item == backup or item.name.startswith(_BACKUP_PREFIX):
            continue
        if item.name in {
            database_path.name,
            database_path.name + "-wal",
            database_path.name + "-shm",
            database_path.name + ".lease",
            _RECOVERY,
            _SNAPSHOT,
        }:
            continue
        if item.is_symlink():
            raise ValueError(f"symlink_unsupported:{item}")
        if item.is_dir():
            shutil.copytree(item, backup / item.name, symlinks=True)
            if any(p.is_symlink() for p in (backup / item.name).rglob("*")):
                raise ValueError(f"symlink_unsupported:{item}")
        else:
            shutil.copy2(item, backup / item.name)
    source = sqlite3.connect(database_path.resolve().as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(backup / database_path.name)
    try:
        register_collation(source)
        register_collation(target)
        source.backup(target)
    finally:
        target.close()
        source.close()
    _check_database(backup / database_path.name)
    inventory = _inventory(backup)
    _atomic_bytes(backup / _SNAPSHOT, json.dumps(inventory, sort_keys=True).encode())
    _verify_snapshot(backup)


def _verify_snapshot(backup):
    marker = backup / _SNAPSHOT
    inventory = json.loads(marker.read_text(encoding="utf-8"))
    if (
        not isinstance(inventory, dict)
        or not isinstance(inventory.get("files"), dict)
        or not isinstance(inventory.get("directories"), list)
        or "memes.db" not in inventory["files"]
    ):
        raise ValueError("invalid_snapshot")
    if _inventory(backup, {_SNAPSHOT}) != inventory:
        raise ValueError("snapshot_mismatch")
    _check_database(backup / "memes.db")
    return inventory


def _check_database(path):
    connection = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    register_collation(connection)
    try:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity_check_failed")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("foreign_key_check_failed")
    finally:
        connection.close()


def _restore_snapshot(data_dir, backup):
    inventory = _verify_snapshot(backup)
    protected = {_RECOVERY, "memes.db.lease"}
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


def _apply(data_dir: Path, database_path: Path, descriptors=None, remote=None) -> int:
    """备份后在隔离目录升级并核验，再换入。"""
    with DatabaseLease(database_path):
        _resume_recovery(data_dir)
        journals = _journal_versions(data_dir)
        if journals:
            for name, version in journals.items():
                try:
                    record = json.loads((data_dir / name).read_text(encoding="utf-8"))
                    phase = record.get("phase", record.get("stage", "unknown"))
                except (OSError, ValueError, AttributeError):
                    phase = "unknown"
                print(
                    f"未完成 journal 阻止迁移: {data_dir / name} "
                    f"version={version} phase={phase}",
                    file=sys.stderr,
                )
            return 2
        backup = _backup_target(data_dir)
        _snapshot(data_dir, database_path, backup)
        print(f"已备份数据目录: {backup}")
        before = _database_state(backup / "memes.db")
        with tempfile.TemporaryDirectory(
            prefix="ohmymeme-migration-", dir=data_dir.parent
        ) as temp:
            candidate = Path(temp)
            shutil.copy2(backup / "memes.db", candidate / "memes.db")
            for name in ("config.json", "plugin-data", "plugins/installed.json"):
                source = backup / name
                target = candidate / name
                if source.is_dir():
                    shutil.copytree(source, target)
                elif source.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            _migrate_configuration(candidate, descriptors or {})
            _migrate_installed(candidate)
            manifest = backup / "meme-index.json"
            if manifest.exists():
                shutil.copy2(manifest, candidate / manifest.name)
                _convert_manifest(candidate)
            manifest_digest = (
                _digest(candidate / manifest.name) if manifest.exists() else None
            )
            remote_relative = None
            if remote is not None:
                try:
                    remote_relative = remote.relative_to(data_dir)
                except ValueError:
                    raise ValueError(
                        "remote_manifest_must_be_inside_data_dir"
                    ) from None
                if (
                    remote_relative == Path("meme-index.json")
                    or not (backup / remote_relative).is_file()
                ):
                    raise ValueError("invalid_remote_manifest_path")
                remote_dir = candidate / ".remote-conversion"
                remote_dir.mkdir()
                shutil.copy2(backup / remote_relative, remote_dir / "meme-index.json")
                _convert_manifest(remote_dir)
                print("远端清单已转换：请先 push 再 pull")
            repository = SqliteMemeRepository(candidate / "memes.db")
            try:
                repository.open(migrate=True)
            finally:
                repository.close()
            _check_database(candidate / "memes.db")
            after = _database_state(candidate / "memes.db")
            if any(
                after["counts"].get(k) != v
                for k, v in before["counts"].items()
                if k != "schema_meta"
            ):
                raise ValueError("row_count_mismatch")
            if (
                after["user_version"] != SCHEMA_VERSION
                or after["application_id"] != APPLICATION_ID
            ):
                raise ValueError("schema_identity_mismatch")
            con = sqlite3.connect(candidate / "memes.db")
            try:
                register_collation(con)
                row = con.execute(
                    "SELECT value FROM schema_meta WHERE key='fingerprint'"
                ).fetchone()
                if not row or row[0] != SCHEMA_FINGERPRINT:
                    raise ValueError("schema_fingerprint_mismatch")
            finally:
                con.close()
            _write_recovery(data_dir, backup, "apply")
            for suffix in ("-wal", "-shm"):
                sidecar = data_dir / ("memes.db" + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            os.replace(candidate / "memes.db", database_path)
            if manifest.exists():
                os.replace(candidate / manifest.name, data_dir / manifest.name)
            for name in ("config.json", "plugin-data", "plugins/installed.json"):
                source = candidate / name
                if source.is_file():
                    target = data_dir / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _atomic_copy(source, target)
                elif source.is_dir():
                    for entry in sorted(source.rglob("*")):
                        target = data_dir / entry.relative_to(candidate)
                        if entry.is_dir():
                            target.mkdir(parents=True, exist_ok=True)
                        elif entry.is_file():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            _atomic_copy(entry, target)
            if remote_relative is not None:
                _atomic_copy(
                    candidate / ".remote-conversion/meme-index.json",
                    data_dir / remote_relative,
                )
            _check_database(database_path)
            if _database_state(database_path) != after:
                raise ValueError("installed_database_mismatch")
            if manifest_digest is not None and manifest_digest != _digest(
                data_dir / manifest.name
            ):
                raise ValueError("installed_manifest_mismatch")
            _clear_recovery(data_dir)
        print(f"迁移完成，备份保留在 {backup}")
    return 0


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
            return _apply(
                data_dir,
                database_path,
                _descriptors(Path(args.plugin_descriptors)),
                Path(args.remote_manifest).resolve() if args.remote_manifest else None,
            )
        return _dry_run(data_dir, database_path)
    except Exception as error:
        print(f"迁移失败: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
