import copy
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

from ohmymeme_plugin_sdk import load_descriptor
from ohmymeme_plugin_sdk.validation import validate_json

from ohmymeme.adapters.config_store import locked_file

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 20000
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.I)


class PackageStoreError(ValueError):
    # 保留稳定错误原因，供宿主展示安装失败。
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# 单段名称同时遵守 Windows 与 POSIX 路径边界。
def _segment(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 160
        and value not in (".", "..")
        and not value.endswith((".", " "))
        and not any(ord(char) < 32 or char in '/\\:<>"|?*' for char in value)
        and not _RESERVED.fullmatch(value.split(".")[0])
    )


# ID 必须是可安全作为目录名的独立命名空间，不推断插件种类。
def _plugin_id(value):
    if not _segment(value) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", value):
        raise PackageStoreError("invalid_plugin_id")
    if value in {"installed.json", "installed.json.lock"}:
        raise PackageStoreError("invalid_plugin_id")
    return value


# 严格解析状态 JSON，重复键与非有限数字均不得覆盖既有状态。
def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageStoreError("duplicate_json_key")
        result[key] = value
    return result


# 拒绝 JSON 规范之外的数字。
def _constant(value):
    raise PackageStoreError("invalid_json_number")


# 旧库存可能曾照抄 ZIP 的同名字段。相同值不能作为宿主发布的依据。
def _trusted_environment_base(value, raw):
    if (
        isinstance(value, str)
        and re.fullmatch("[a-f0-9]{32}", value)
        and raw["runtime"].get("environment") is not None
        and value != raw.get("environment_base")
    ):
        return value
    return None


# 目录内容指纹不依赖 ZIP 排序或时间戳。
def _fingerprint(root):
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise PackageStoreError("unsafe_package_path")
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(b"d" if path.is_dir() else b"f")
        if path.is_file():
            digest.update(path.stat().st_size.to_bytes(8, "big"))
            with path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
    return digest.hexdigest()


# revision 取指纹前 16 位十六进制以缩短安装路径，避免原生依赖超出 Windows 260 字符。
def _revision(version, root):
    return version + "-" + _fingerprint(root)[:16]


class PreparedPackage:
    # 原始 JSON 与归一化描述符独立保留，临时目录只由本对象清理。
    def __init__(self, temporary, descriptor, raw_descriptor, data_dir):
        self._temporary = temporary
        self._data_dir = data_dir
        self.descriptor = descriptor
        self.raw_descriptor = raw_descriptor
        self.plugin_id = _plugin_id(descriptor["id"])
        self.version = descriptor["version"]
        if (
            not _segment(self.version)
            or self.version.startswith(".")
            or len(self.version) > 64
        ):
            raise PackageStoreError("invalid_version")
        self.revision = _revision(self.version, self.package_dir)

    @property
    # 暴露暂存根，不将永久安装路径交给 cleanup。
    def package_dir(self):
        return Path(self._temporary.name)

    # 物化改变暂存内容后重算描述符与指纹，临时目录仍归本对象所有。
    def refresh(self):
        self.descriptor = load_descriptor(self.package_dir)
        # revision 含 payload 指纹，同一 ZIP 在不同平台物化后 revision 不同属预期。
        self.revision = _revision(self.version, self.package_dir)
        return self

    # 上下文退出后自动回收未提交的解包数据。
    def __enter__(self):
        return self

    # 无论提交是否成功，都只回收自身临时目录。
    def __exit__(self, exc_type, exc_value, traceback):
        self.cleanup()

    # 允许宿主显式结束准备事务。
    def cleanup(self):
        self._temporary.cleanup()


class PackageStore:
    # 与既有安装器使用同一状态文件与版本根。
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.root = self.data_dir / "plugins"
        self.state_path = self.root / "installed.json"

    # 在任何读取或删除前拒绝符号链接与 Windows junction。
    def _path(self, *parts):
        path = self.data_dir
        for part in ("plugins", *parts):
            path = path / part
            if path.is_symlink() or path.is_junction():
                raise PackageStoreError("unsafe_storage_path")
        return path

    # 缺失是空状态，损坏或未知结构必须明确失败。
    def _read_state(self):
        self._path("installed.json")
        try:
            text = self.state_path.read_text(encoding="utf-8")
            state = json.loads(
                text, object_pairs_hook=_object, parse_constant=_constant
            )
        except FileNotFoundError:
            return {"schema_version": 1, "plugins": {}}
        except (UnicodeError, json.JSONDecodeError) as error:
            raise PackageStoreError("invalid_state") from error
        if (
            not isinstance(state, dict)
            or type(state.get("schema_version")) is not int
            or state.get("schema_version") != 1
            or not isinstance(state.get("plugins"), dict)
        ):
            raise PackageStoreError("invalid_state")
        for plugin_id, record in state["plugins"].items():
            _plugin_id(plugin_id)
            if not isinstance(record, dict) or not isinstance(
                record.get("versions"), dict
            ):
                raise PackageStoreError("invalid_state")
            for revision, version in record["versions"].items():
                if not _segment(revision) or not isinstance(version, dict):
                    raise PackageStoreError("invalid_state")
            if (
                not isinstance(record.get("active"), str)
                or record["active"] not in record["versions"]
            ):
                raise PackageStoreError("invalid_state")
        return state

    # 用唯一临时文件原子切换指针，失败不修改旧状态。
    def _write_state(self, state):
        handle, name = tempfile.mkstemp(prefix=".installed-", dir=self.root)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(state, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.state_path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    # 全量预检路径、重复项、特殊文件和配额后才开始解包。
    def _members(self, archive):
        members = archive.infolist()
        if len(members) > MAX_MEMBERS:
            raise PackageStoreError("member_quota_exceeded")
        names = {}
        total = 0
        for member in members:
            name = member.filename
            parts = name.rstrip("/").split("/")
            mode = member.external_attr >> 16
            if (
                name != member.orig_filename
                or not all(_segment(part) for part in parts)
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (stat.S_ISDIR(mode) and not member.is_dir())
                or member.flag_bits & 1
            ):
                raise PackageStoreError("unsafe_zip_member")
            key = "/".join(parts).casefold()
            if key in names:
                raise PackageStoreError("duplicate_zip_member")
            names[key] = member.is_dir()
            total += member.file_size
            if member.file_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                raise PackageStoreError("size_quota_exceeded")
        for name in names:
            parts = name.split("/")
            for index in range(1, len(parts)):
                if names.get("/".join(parts[:index])) is False:
                    raise PackageStoreError("conflicting_zip_member")
        return members

    # 只在独立临时目录解包并调用 SDK，不修改活动状态、不执行插件。
    def prepare_zip(self, path):
        temporary = tempfile.TemporaryDirectory(prefix="ohmymeme-package-")
        root = Path(temporary.name)
        try:
            with zipfile.ZipFile(path) as archive:
                members = self._members(archive)
                total = 0
                for member in members:
                    target = root.joinpath(*member.filename.rstrip("/").split("/"))
                    if member.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    size = 0
                    with (
                        archive.open(member) as source,
                        target.open("xb") as destination,
                    ):
                        while chunk := source.read(1024 * 1024):
                            size += len(chunk)
                            total += len(chunk)
                            if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                                raise PackageStoreError("size_quota_exceeded")
                            destination.write(chunk)
            raw = json.loads(
                (root / "plugin.json").read_text(encoding="utf-8"),
                object_pairs_hook=_object,
                parse_constant=_constant,
            )
            descriptor = load_descriptor(root)
            return PreparedPackage(temporary, descriptor, raw, self.data_dir)
        except BaseException:
            temporary.cleanup()
            raise

    # 读取 SDK2 包并验证其身份，SDK1 永远不能解析为可运行 spec。
    def _spec(self, plugin_id, record):
        active = record["active"]
        version = record["versions"][active]
        if version.get("schema_version") != 3:
            raise PackageStoreError("upgrade_required")
        package_dir = self._path(plugin_id, active)
        if not package_dir.is_dir():
            raise PackageStoreError("plugin_storage_missing")
        descriptor = load_descriptor(package_dir)
        if descriptor["id"] != plugin_id or descriptor["version"] != version["version"]:
            raise PackageStoreError("package_identity_mismatch")
        return {
            "id": plugin_id,
            "version": descriptor["version"],
            "active": active,
            "package_dir": str(package_dir),
            "schema_version": 3,
            "entry": descriptor["runtime"]["entry_point"]["value"],
            "descriptor": descriptor,
        }

    # 复制到同卷唯一暂存目录后发布不可变版本，最后原子切换状态。
    def commit(
        self,
        prepared,
        source=None,
        *,
        expected_installation=None,
        environment_base=None,
    ):
        if (
            not isinstance(prepared, PreparedPackage)
            or prepared._data_dir != self.data_dir
        ):
            raise PackageStoreError("invalid_prepared_package")
        descriptor = load_descriptor(prepared.package_dir)
        raw = copy.deepcopy(prepared.raw_descriptor)
        if environment_base is not None and not _trusted_environment_base(
            environment_base, raw
        ):
            raise PackageStoreError("environment_identity_invalid")
        if source is not None:
            if not isinstance(source, dict):
                raise PackageStoreError("invalid_source_metadata")
            try:
                validate_json(source)
            except (ValueError, TypeError):
                raise PackageStoreError("invalid_source_metadata") from None
        plugin_id = _plugin_id(descriptor["id"])
        revision = prepared.revision
        if (
            descriptor != prepared.descriptor
            or not _segment(revision)
            or revision != _revision(descriptor["version"], prepared.package_dir)
        ):
            raise PackageStoreError("prepared_package_changed")
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            state = self._read_state()
            if expected_installation is not None:
                current = state["plugins"].get(plugin_id, {})
                active = current.get("active")
                installed = current.get("versions", {}).get(active, {})
                if (
                    active,
                    installed.get("source"),
                    installed.get("version"),
                ) != expected_installation:
                    raise PackageStoreError("repository_preview_changed")
            parent = self._path(plugin_id)
            target = self._path(plugin_id, revision)
            parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if not target.is_dir() or _fingerprint(target) != _fingerprint(
                    prepared.package_dir
                ):
                    raise PackageStoreError("revision_conflict")
            else:
                with tempfile.TemporaryDirectory(
                    prefix=".package-", dir=parent
                ) as staging:
                    candidate = Path(staging) / "payload"
                    shutil.copytree(prepared.package_dir, candidate)
                    os.replace(candidate, target)
            record = state["plugins"].setdefault(plugin_id, {"versions": {}})
            metadata = copy.deepcopy(record["versions"].get(revision, {}))
            base = environment_base or _trusted_environment_base(
                metadata.pop("environment_base", None), raw
            )
            raw.pop("environment_base", None)
            metadata.update(raw)
            metadata["entry"] = descriptor["runtime"]["entry_point"]["value"]
            metadata["api_version"] = 3
            metadata["origin"] = "installed"
            if source is not None:
                metadata["source"] = copy.deepcopy(source)
            if base is not None:
                metadata["environment_base"] = base
            record["versions"][revision] = metadata
            record.update(active=revision, origin="installed")
            spec = self._spec(plugin_id, record)
            self._write_state(state)
            return spec

    # 首代环境与包修订共享同一次 installed.json 提交。
    def environment_base(self, plugin_id, revision):
        _plugin_id(plugin_id)
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            record = self._read_state()["plugins"].get(plugin_id, {})
            version = record.get("versions", {}).get(revision, {})
            base = version.get("environment_base")
            if version.get("schema_version") != 3 or base is None:
                return None
            manifest = self._path(plugin_id, revision, "plugin.json")
            raw = json.loads(
                manifest.read_text("utf-8"),
                object_pairs_hook=_object,
                parse_constant=_constant,
            )
            return _trusted_environment_base(base, raw)

    # 只解析当前活动指针，不启动 worker。
    def resolve(self, plugin_id):
        _plugin_id(plugin_id)
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            state = self._read_state()
            if plugin_id not in state["plugins"]:
                raise PackageStoreError("plugin_missing")
            return self._spec(plugin_id, state["plugins"][plugin_id])

    # 纯状态投影保留通用 metadata，SDK1 仅显示升级提示。
    def list(self):
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            state = self._read_state()
            rows = []
            for plugin_id, record in state["plugins"].items():
                version = record["versions"][record["active"]]
                row = copy.deepcopy(version)
                row.pop("environment_base", None)
                row.update(
                    id=plugin_id,
                    active=record["active"],
                    versions=sorted(record["versions"]),
                    upgrade_required=version.get("schema_version") != 3,
                )
                rows.append(row)
            return rows

    # 允许激活旧记录但只返回管理投影，SDK1 仍不能 resolve。
    def activate(self, plugin_id, revision):
        _plugin_id(plugin_id)
        if not _segment(revision):
            raise PackageStoreError("invalid_revision")
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            state = self._read_state()
            record = state["plugins"].get(plugin_id)
            if record is None or revision not in record["versions"]:
                raise PackageStoreError("plugin_missing")
            if not self._path(plugin_id, revision).is_dir():
                raise PackageStoreError("plugin_storage_missing")
            record["active"] = revision
            if record["versions"][revision].get("schema_version") == 3:
                result = self._spec(plugin_id, record)
            else:
                result = {"id": plugin_id, "active": revision, "upgrade_required": True}
            self._write_state(state)
            return result

    # 先持久化移除指针，随后只删除插件版本根，保留 plugin-data。
    def uninstall(self, plugin_id):
        _plugin_id(plugin_id)
        self._path("installed.json.lock")
        with locked_file(self.state_path):
            state = self._read_state()
            if plugin_id not in state["plugins"]:
                raise PackageStoreError("plugin_missing")
            target = self._path(plugin_id)
            del state["plugins"][plugin_id]
            self._write_state(state)
            if target.exists():
                shutil.rmtree(target)
            return True
