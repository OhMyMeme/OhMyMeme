"""sync.push() 远端 manifest 一致性回归测试

覆盖 push() 的修复：
- 任一普通图片上传失败 → 抛 SyncError，心跳只包含已确认项
- manifest 上传失败 → 抛 SyncError
- 上传失败不删除远端文件
- delete_remote=False 时远端仍保留的文件合并进远端 manifest（避免孤儿）
- 删除失败 / 删除结果未知(unknown) 的远端文件保留在 manifest
- 合并用临时文件，上传后清理，本地 meme-index.json 不被污染

使用 FakeBackend 替换对象存储会话，不访问网络。
"""

import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

# 确保 src 在导入路径中
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.ports.pull_commit import metadata_matches
from ohmymeme.application.sync import plan, pull, push, transfer
from ohmymeme.application.sync import service as sync_service
from ohmymeme.application.sync.service import SyncError
from ohmymeme.adapters.config_store import Config
from ohmymeme.domain.manifest import INDEX_FILENAME
from ohmymeme.application.library.manifest import write as write_manifest
from ohmymeme.application.library.manifest import build as build_manifest
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.adapters.filesystem.journal import atomic_json_write


class _BoundAlgorithms:
    # 在测试租约内显式提供算法上下文。
    instance = None

    def push(self, delete_remote=None):
        return push.push(self.instance._context(), delete_remote)

    def pull(self, remove_local=None, cancelled=None):
        return pull.pull(self.instance._context(), remove_local, cancelled)

    def __getattr__(self, name):
        if name == "delete_all_remote":
            return sync_service._delete_all_remote_impl
        raise AttributeError(name)


sync = _BoundAlgorithms()
cleanup_remote_orphans = sync_service._cleanup_remote_orphans_impl


def get_sync_progress():
    return sync.instance.get_sync_progress()


def _entry(fname, size=None, sort_order=0):
    return {
        "filename": fname,
        "name": fname,
        "sha256": REMOTE_PNG_HASH,
        "file_size": len(REMOTE_PNG) if type(size) is not int else size,
        "mtime": "",
        "sort_order": sort_order,
        "dir": "",
    }


def _remote_png():
    buffer = io.BytesIO()
    Image.new("RGBA", (1, 1), (255, 0, 0, 255)).save(buffer, "PNG")
    return buffer.getvalue()


REMOTE_PNG = _remote_png()
REMOTE_PNG_HASH = hashlib.sha256(REMOTE_PNG).hexdigest()


class _FakeBackend:
    """内存假后端：记录上传/删除与 manifest 载荷，可配置各操作成败"""

    def __init__(self, meme_ok=True, manifest_ok=True, remote_memes=None):
        self.meme_ok = meme_ok
        self.manifest_ok = manifest_ok
        self._remote_memes = {}
        self.remote_files = set()
        self.remote_memes = remote_memes or {}  # setter 同步 remote_files
        self.upload_paths = []
        self.delete_calls = []
        self.manifest_payload = None
        self.delete_ok = True
        self.exists_overrides = {}  # filename -> bool
        self.raise_on_exists = set()  # filename -> 抛异常(unknown)
        self.manifest_exists = True  # 远端 manifest 是否存在
        self.manifest_download_ok = True  # manifest 下载是否成功
        self.manifest_content = None  # 覆盖 manifest 下载内容（可注入损坏 JSON）
        self.empty_downloads = set()  # 下载后为空的文件
        self.download_paths = []
        self.list_calls = []
        self.upload_raises = set()  # 上传时抛异常的文件（触发 worker 异常路径）

    @property
    def remote_memes(self):
        return self._remote_memes

    @remote_memes.setter
    def remote_memes(self, value):
        self._remote_memes = value or {}
        self.remote_files = set(self._remote_memes.keys())

    @staticmethod
    def _basename(path):
        return str(path).rsplit("/", 1)[-1]

    def connect(self):
        pass

    def ensure_remote_dir(self, path):
        pass

    def file_exists(self, path):
        if str(path).endswith(INDEX_FILENAME):
            return self.manifest_exists
        fname = self._basename(path)
        if fname in self.raise_on_exists:
            raise RuntimeError("file_exists timeout")
        if fname in self.exists_overrides:
            return self.exists_overrides[fname]
        return fname in self.remote_files

    def download_file(self, remote_path, local_path):
        rp = str(remote_path)
        self.download_paths.append(rp)
        if rp.endswith(INDEX_FILENAME):
            if not self.manifest_download_ok:
                return False
            if self.manifest_content is None:
                content = json.dumps(
                    {"version": 5, "memes": [
                        {"dir": "", **entry}
                        for entry in self.remote_memes.values()
                    ]}
                )
            else:
                content = self.manifest_content
            Path(local_path).write_text(content)
            return True
        fname = self._basename(rp)
        if fname not in self.remote_files:
            return False
        if fname in self.empty_downloads:
            Path(local_path).write_bytes(b"")
        else:
            Path(local_path).write_bytes(REMOTE_PNG)
        return True

    def upload_file(self, local_path, remote_path):
        rp = str(remote_path)
        self.upload_paths.append(rp)
        fname = self._basename(rp)
        if fname in self.upload_raises:
            raise RuntimeError("upload boom")
        if rp.endswith(INDEX_FILENAME):
            if self.manifest_ok:
                try:
                    self.manifest_payload = json.loads(
                        Path(local_path).read_text(encoding="utf-8")
                    )
                except Exception:
                    self.manifest_payload = None
            return self.manifest_ok
        if self.meme_ok:
            self.remote_files.add(self._basename(rp))
        return self.meme_ok

    def delete_file(self, path):
        self.delete_calls.append(str(path))
        if not self.delete_ok:
            return False
        self.remote_files.discard(self._basename(path))
        return True

    def list_files(self, path):
        self.list_calls.append(str(path))
        return sorted(self.remote_files)

    def close(self):
        pass


class _FakeDb:
    """build_manifest() 所需的假数据库，避免触碰真实数据"""

    def __init__(self, rows=None):
        self.rows = (
            list(rows)
            if rows
            else [
                {
                    "filename": "test.png",
                    "original_name": "test",
                    "file_hash": REMOTE_PNG_HASH,
                    "file_size": len(REMOTE_PNG),
                }
            ]
        )
        self.order = []  # reorder_memes 记录的 id 顺序
        self.collections = []
        self.deleted_collections = []

    def search(self, keyword="", tags=None, limit=999999, collection_id=None):
        return list(self.rows)

    def get_collections(self):
        return list(self.collections)

    def delete_collection(self, collection_id):
        self.deleted_collections.append(collection_id)

    def get_by_filename(self, filename):
        for i, r in enumerate(self.rows):
            if r["filename"] == filename:
                return {"id": i + 1, **r}
        return None

    def get_by_hash(self, file_hash):
        for index, row in enumerate(self.rows):
            if row["file_hash"] == file_hash:
                return {"id": index + 1, **row}
        return None

    def reorder_memes(self, meme_ids):
        id_to_name = {r.get("id", i + 1): r["filename"] for i, r in enumerate(self.rows)}
        self.order = [id_to_name.get(i) for i in meme_ids]

    def add_meme(
        self,
        filename,
        file_hash="",
        width=0,
        height=0,
        file_size=0,
        mime_type="image/png",
        original_name="",
        tags=None,
    ):
        self.rows.append(
            {
                "filename": filename,
                "original_name": original_name,
                "file_hash": file_hash,
                "file_size": file_size,
            }
        )
        return len(self.rows)

    def delete_meme(self, meme_id):
        for index, row in enumerate(self.rows):
            if row.get("id", index + 1) == meme_id:
                del self.rows[index]
                return

    def get_by_id(self, meme_id):
        for index, row in enumerate(self.rows):
            if row.get("id", index + 1) == meme_id:
                return {"id": index + 1, **row}
        return None

    def delete_pull_meme(self, meme_id, filename, file_hash, rel_path):
        row = self.get_by_id(meme_id)
        assert (row["filename"], row["file_hash"], row["rel_path"]) == (
            filename, file_hash, rel_path
        )
        self.delete_meme(meme_id)
        return True

    def create_collection(self, name, parent_id=None):
        return 1

    def add_to_collection(self, meme_id, collection_id):
        pass

    def apply_remote_pull_metadata(self, remote_data):
        for index, row in enumerate(self.rows):
            row.setdefault("id", index + 1)
        self.order = [meme["filename"] for meme in remote_data.get("memes", [])]
        for meme in remote_data.get("memes", []):
            row = next(
                (r for r in self.rows if r["filename"] == meme["filename"]), None
            )
            if row is None:
                next_id = max((row["id"] for row in self.rows), default=0) + 1
                row = {"filename": meme["filename"], "id": next_id}
                self.rows.append(row)
            row.update(
                original_name=meme.get("name", meme["filename"]),
                file_hash=meme["sha256"],
                file_size=meme["file_size"],
                rel_path=meme.get("dir", ""),
            )
        self.rows.sort(
            key=lambda row: (
                self.order.index(row["filename"])
                if row["filename"] in self.order
                else len(self.order)
            )
        )


class TestSyncPush(unittest.TestCase):
    """push() manifest 一致性回归测试"""

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

        self.data_dir = self.tmp_dir / "data"
        cache_dir = self.data_dir / "cache"
        thumb_dir = self.data_dir / "thumbnails"
        cache_dir.mkdir(parents=True, exist_ok=True)
        thumb_dir.mkdir(parents=True, exist_ok=True)

        self.cfg = Config(self.tmp_dir / "config.json")
        self.cfg.set(
            "sync_connection",
            {"plugin_id": "synthetic.store", "service_id": "objects", "arguments": {}},
        )
        self.cfg.set("sync_threads", 1)

        # 将 data_dir / get_config / get_db / _get_backend 全部指向临时环境
        self._start_patch(
            patch("ohmymeme.adapters.config_store._get_data_dir", return_value=self.data_dir)
        )
        self.fake_db = _FakeDb()
        self.assets = AssetPaths(self.data_dir, cache_dir)
        self.manifest_files = ManifestFiles(self.assets, atomic_json_write)
        coordinator = LibraryWriteGate(self.data_dir)
        self.addCleanup(coordinator.close)
        lease = self.enterContext(coordinator.mutation("test.sync"))
        self.pull_commit = PullCommitService(
            self.assets,
            lambda projection: self.fake_db.apply_remote_pull_metadata(projection.to_data()),
            lambda projection: write_manifest(projection.to_data(), self.manifest_files),
            lambda: build_manifest(self.fake_db, self.manifest_files),
            lambda record: metadata_matches(self.fake_db, record),
            lambda filename: (self.fake_db.get_by_filename(filename) or {}).get("rel_path"),
        )
        self.sync_instance = sync_service.SyncService(
            self.cfg, self.fake_db,
            lambda: build_manifest(self.fake_db, self.manifest_files),
            lambda value: write_manifest(value, self.manifest_files), coordinator,
            self.pull_commit, self.assets.locate,
        )
        self.fake_backend = _FakeBackend()
        self.enterContext(self.sync_instance._bind(lease, lambda: self.fake_backend))
        sync.instance = self.sync_instance

        # 默认一个本地文件 test.png
        self._set_local_memes([{"filename": "test.png"}])

    def _start_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def _set_local_memes(self, memes):
        """设置本地 memes（同步本地清单 / cache 文件 / FakeDb）"""
        normalized = [
            {
                "filename": meme["filename"],
                "sha256": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
            }
            for meme in memes
        ]
        manifest = {
            "version": 5,
            "memes": [
                {
                    "filename": m["filename"],
                    "name": m["filename"],
                    "sha256": m["sha256"],
                    "file_size": m.get("file_size", 8),
                    "mtime": "",
                    "sort_order": index,
                    "dir": "",
                }
                for index, m in enumerate(normalized)
            ],
            "collections": [],
        }
        (self.data_dir / INDEX_FILENAME).write_text(json.dumps(manifest))
        for m in normalized:
            fp = self.data_dir / "cache" / m["filename"]
            if not fp.exists():
                fp.write_bytes(REMOTE_PNG)
        self.fake_db.rows = [
            {
                "filename": m["filename"],
                "original_name": m["filename"],
                "file_hash": m["sha256"],
                "file_size": m.get("file_size", 8),
                "rel_path": "",
            }
            for m in normalized
        ]

    def _manifest_filenames(self):
        self.assertIsNotNone(self.fake_backend.manifest_payload)
        return {m["filename"] for m in self.fake_backend.manifest_payload["memes"]}

    # ─── 既有用例（止血修复） ───

    def test_meme_upload_failure_aborts_manifest(self):
        """普通图片上传失败时：抛 SyncError、心跳不声明失败项。"""
        self.fake_backend.meme_ok = False
        with self.assertRaises(SyncError) as ctx:
            sync.push()
        self.assertIn("上传失败", str(ctx.exception))
        self.assertEqual(self.fake_backend.manifest_payload["memes"], [])
        self.assertEqual(get_sync_progress()["status"], "error")

    def test_manifest_upload_failure_reports_partial(self):
        """图片上传成功但 manifest 上传失败时保留部分成功与错误。"""
        self.fake_backend.manifest_ok = False
        result = sync.push()
        self.assertTrue(result["committed"])
        self.assertTrue(result["partial"])
        self.assertFalse(result["final_manifest_committed"])
        self.assertGreater(result["errors"], 0)
        self.assertTrue(result["failed_files"])
        self.assertTrue(
            any(p.endswith(INDEX_FILENAME) for p in self.fake_backend.upload_paths)
        )
        self.assertEqual(get_sync_progress()["status"], "error")

    def test_delete_remote_not_called_on_error(self):
        """delete_remote=True 且图片上传失败时：不删除任何远端文件"""
        self.fake_backend.meme_ok = False
        self.fake_backend.remote_memes = {"ghost.png": _entry("ghost.png", "x")}
        self.cfg.set("sync_delete_remote", True)
        with self.assertRaises(SyncError):
            sync.push()
        self.assertEqual(self.fake_backend.delete_calls, [])

    def test_full_success_uploads_manifest(self):
        """全部上传成功时：正常返回、上传 manifest、状态为 done"""
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(result["errors"], 0)
        self.assertTrue(
            any(p.endswith(INDEX_FILENAME) for p in self.fake_backend.upload_paths)
        )
        self.assertEqual(get_sync_progress()["status"], "done")

    # ─── PR1 新增用例 ───

    def test_push_keeps_remote_only_files_in_manifest(self):
        """远端 A,B 本地 B,C，push(delete_remote=False) → 远端 manifest=A,B,C"""
        self._set_local_memes(
            [
                {"filename": "b.png", "sha256": "abc"},
                {"filename": "c.png", "sha256": "def"},
            ]
        )
        self.fake_backend.remote_memes = {
            "a.png": _entry("a.png", "x", sort_order=0),
            "b.png": _entry("b.png", "abc", sort_order=1),
        }
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)  # c.png
        self.assertEqual(result["skipped"], 1)  # b.png
        self.assertEqual(self._manifest_filenames(), {"a.png", "b.png", "c.png"})
        self.assertEqual(
            [m["sort_order"] for m in self.fake_backend.manifest_payload["memes"]],
            [0, 1, 2],
        )
        # 本地 meme-index.json 未被污染：仍只含本地文件
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual({m["filename"] for m in local["memes"]}, {"b.png", "c.png"})

    def test_direct_push_rejects_portable_alias_before_remote_mutation(self):
        # 清理远端别名可能同时删除刚上传的文件。
        self._set_local_memes([{"filename": "Café.png"}])
        alias = "Cafe\u0301.PNG"
        self.fake_backend.remote_memes = {alias: _entry(alias, sort_order=0)}
        with self.assertRaisesRegex(SyncError, "同身份"):
            sync.push(delete_remote=True)
        self.assertFalse(self.fake_backend.upload_paths)
        self.assertFalse(self.fake_backend.delete_calls)

    def test_direct_push_rebuilds_stale_v5_before_remote_mutation(self):
        # 磁盘索引仍为 v5，数据库已给根目录原图追加显式成员。
        self._set_local_memes([{"filename": "local.png"}])
        self.fake_db.collections = [(1, "pack", None, 0)]
        self.fake_backend.remote_memes = {"old.png": _entry("old.png", sort_order=0)}
        with self.assertRaisesRegex(SyncError, "确认升级"):
            sync.push(delete_remote=True)
        self.assertFalse(self.fake_backend.upload_paths)
        self.assertFalse(self.fake_backend.delete_calls)

    def test_push_requires_approval_before_upgrading_v4(self):
        old = _entry("old.png", sort_order=0)
        old.pop("dir")
        self.fake_backend.manifest_content = json.dumps({
            "version": 4,
            "memes": [old],
            "collections": [{"name": "old", "filenames": ["old.png"]}],
        })
        with self.assertRaisesRegex(SyncError, "确认升级"):
            sync.push()
        self.assertFalse((self.data_dir / "sync-index-backups").exists())

    def test_push_delete_failure_keeps_remote_in_manifest(self):
        """delete_remote=True 且删除失败（复核仍在）→ 远端 manifest 保留该文件"""
        self.fake_backend.remote_memes = {"ghost.png": _entry("ghost.png", "x")}
        self.fake_backend.delete_ok = False
        self.fake_backend.exists_overrides["ghost.png"] = False
        self.cfg.set("sync_delete_remote", True)
        result = sync.push()
        self.assertIn("ghost.png", self._manifest_filenames())
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(result["committed"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["failed_files"][0]["filename"], "ghost.png")
        self.assertEqual(result["failed_files"][0]["status"], "error")

    def test_push_delete_verified_absent_counts_deleted(self):
        """删除返回 False 但复核确认已删 → 计 deleted、不进 manifest"""
        self.fake_backend.remote_memes = {"ghost.png": _entry("ghost.png", "x")}
        self.fake_backend.delete_ok = False
        self.fake_backend.remote_files.clear()
        self.cfg.set("sync_delete_remote", True)
        result = sync.push()
        self.assertNotIn("ghost.png", self._manifest_filenames())
        self.assertEqual(result["deleted"], 1)

    def test_push_delete_unknown_keeps_remote_in_manifest(self):
        """删除复核异常(unknown) → 保留在远端 manifest，等待下次重查"""
        self.fake_backend.remote_memes = {
            "ghost.png": _entry("ghost.png", "x"),
            "other.png": _entry("other.png", "x", sort_order=1),
        }
        self.fake_backend.delete_ok = False
        self.fake_backend.exists_overrides.update({"ghost.png": False, "other.png": False})
        self.cfg.set("sync_delete_remote", True)
        with patch.object(self.fake_backend, "list_files", side_effect=OSError("no listing")) as listing:
            result = sync.push()
        listing.assert_called_once_with("/memes")
        self.assertEqual(result["errors"], 2)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["failed_files"][0]["status"], "unknown")
        self.assertTrue({"ghost.png", "other.png"}.issubset(self._manifest_filenames()))

    def test_push_manifest_failure_cleans_temp_merged(self):
        """manifest 上传失败时合并临时文件被清理，不残留"""
        self.fake_backend.remote_memes = {"a.png": _entry("a.png", "x")}
        self.fake_backend.manifest_ok = False
        result = sync.push()
        self.assertTrue(result["partial"])
        self.assertFalse(result["final_manifest_committed"])
        leftovers = [
            p for p in self.data_dir.iterdir() if p.name.startswith(".remote-merged-")
        ]
        self.assertEqual(leftovers, [])

    # ─── PR2 新增用例 ───

    def test_pull_partial_failure_raises(self):
        """pull 部分下载失败 → 抛 SyncError、status=error、本地清单不含失败项"""
        self.fake_backend.remote_memes = {
            "test.png": _entry("test.png", "abc", sort_order=0),
            "missing.png": _entry("missing.png", "x", sort_order=1),
        }
        self.fake_backend.remote_files = {"test.png"}  # missing.png 物理缺失
        with self.assertRaises(SyncError) as ctx:
            sync.pull()
        self.assertIn("下载失败", str(ctx.exception))
        self.assertEqual(get_sync_progress()["status"], "error")
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertNotIn("missing.png", {m["filename"] for m in local["memes"]})

    def test_pull_re_downloads_missing_local_cache(self):
        """本地清单有记录但 cache 缺失 → pull 重新下载"""
        (self.data_dir / "cache" / "test.png").unlink()
        self.fake_backend.remote_memes = {"test.png": _entry("test.png", "abc")}
        result = sync.pull()
        self.assertEqual(result["downloaded"], 1)
        self.assertEqual(result["errors"], 0)
        self.assertTrue((self.data_dir / "cache" / "test.png").exists())

    def test_pull_applies_remote_manifest_order(self):
        """pull 按远端 manifest 顺序重排本地 sort_order，保留云端排序"""
        self._set_local_memes([])  # 本地空，pull 全部远端文件
        self.fake_backend.remote_memes = {
            "b.png": _entry("b.png", "2", sort_order=0),
            "a.png": _entry("a.png", "1", sort_order=1),
            "c.png": _entry("c.png", "3", sort_order=2),
        }
        sync.pull()
        # _apply_remote_order 按远端 memes 顺序调用 reorder_memes
        self.assertEqual(self.fake_db.order, ["b.png", "a.png", "c.png"])
        # 本地清单重建后顺序与远端一致
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(
            [m["filename"] for m in local["memes"]], ["b.png", "a.png", "c.png"]
        )

    def test_push_uploads_manifest_in_local_sort_order(self):
        """push 上传的远端 manifest 顺序与本地清单顺序一致"""
        # 本地清单顺序 b,a（拖拽排序结果）
        manifest = {
            "version": 5,
            "memes": [
                {
                    "filename": "b.png",
                    "name": "b",
                    "sha256": REMOTE_PNG_HASH,
                    "file_size": len(REMOTE_PNG),
                    "mtime": "",
                    "sort_order": 0,
                    "dir": "",
                },
                {
                    "filename": "a.png",
                    "name": "a",
                    "sha256": REMOTE_PNG_HASH,
                    "file_size": len(REMOTE_PNG),
                    "mtime": "",
                    "sort_order": 1,
                    "dir": "",
                },
            ],
            "collections": [],
        }
        (self.data_dir / INDEX_FILENAME).write_text(json.dumps(manifest))
        self._set_local_memes(
            [
                {"filename": "b.png", "sha256": "2"},
                {"filename": "a.png", "sha256": "1"},
            ]
        )
        self.fake_backend.remote_memes = {}
        sync.push()
        order = [m["filename"] for m in self.fake_backend.manifest_payload["memes"]]
        self.assertEqual(order, ["b.png", "a.png"])

    def test_pull_manifest_corrupted_raises(self):
        """远端 manifest 损坏 JSON → pull 抛 SyncError，不做文件操作"""
        self.fake_backend.manifest_content = "{ this is not json"
        with self.assertRaises(SyncError):
            sync.pull()
        self.assertFalse(
            any(
                not p.endswith(INDEX_FILENAME) for p in self.fake_backend.download_paths
            )
        )

    def test_push_manifest_corrupted_raises(self):
        """远端 manifest 损坏 JSON → push 抛 SyncError，不上传任何文件"""
        self.fake_backend.manifest_content = "{ this is not json"
        with self.assertRaises(SyncError):
            sync.push()
        self.assertEqual(self.fake_backend.upload_paths, [])

    def test_push_no_remote_manifest_first_sync(self):
        """首次同步（远端无 manifest）→ push 正常上传全部本地文件"""
        self.fake_backend.manifest_exists = False
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(get_sync_progress()["status"], "done")

    def test_push_manifest_download_failure_raises(self):
        """远端 manifest 存在但下载失败 → push 抛 SyncError（区分于首次同步）"""
        self.fake_backend.manifest_download_ok = False
        with self.assertRaises(SyncError):
            sync.push()
        self.assertEqual(self.fake_backend.upload_paths, [])

    def test_pull_empty_download_counts_error(self):
        """远端下载到空文件 → 计 error，不入本地 manifest"""
        self.fake_backend.remote_memes = {"empty.png": _entry("empty.png", "x")}
        self.fake_backend.empty_downloads.add("empty.png")
        with self.assertRaises(SyncError):
            sync.pull()
        self.assertEqual(get_sync_progress()["status"], "error")
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertNotIn("empty.png", {m["filename"] for m in local["memes"]})

    def test_pull_rejects_malformed_image_through_shared_import_service(self):
        self._set_local_memes([])
        self.fake_backend.remote_memes = {"bad.png": _entry("bad.png", "bad")}
        self.fake_backend.remote_files = {"bad.png"}
        original_download = self.fake_backend.download_file

        def malformed(remote_path, local_path):
            if str(remote_path).endswith(INDEX_FILENAME):
                return original_download(remote_path, local_path)
            Path(local_path).write_bytes(b"not an image")
            return True

        self.fake_backend.download_file = malformed

        result = sync.pull()

        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["skipped"], 0)
        self.assertFalse((self.data_dir / "cache" / "bad.png").exists())
        self.assertIsNone(self.fake_db.get_by_filename("bad.png"))

    def test_pull_rejects_invalid_remote_hash_without_mutation(self):
        # 清单缺失或短哈希及内容哈希不匹配都不能发布任何状态。
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        original_rows = list(self.fake_db.rows)
        for digest in (None, "a" * 63, "a" * 64):
            with self.subTest(digest=digest):
                entry = _entry("invalid.png")
                if digest is None:
                    del entry["sha256"]
                else:
                    entry["sha256"] = digest
                self.fake_backend.remote_memes = {"invalid.png": entry}
                if digest == "a" * 64:
                    assert sync.pull()["errors"] == 1
                else:
                    with self.assertRaises(SyncError):
                        sync.pull()
                assert self.fake_db.rows == original_rows
                assert (
                    self.data_dir / INDEX_FILENAME
                ).read_bytes() == original_manifest
                assert not (self.data_dir / "cache" / "invalid.png").exists()

    def test_production_pull_cancelled_before_commit_leaves_no_mutation(self):
        # Given: an otherwise valid remote pull and a cancellation callback
        self._set_local_memes([])
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        self.fake_backend.remote_memes = {"remote.png": _entry("remote.png", "ok")}

        # When: production pull reaches the PullCommit pre-commit boundary
        result = sync.pull(cancelled=lambda: True)

        # Then: cancellation is distinct and leaves no file, row or journal
        assert result["cancelled"] is True
        assert result["errors"] == 0
        assert self.fake_db.rows == []
        assert not (self.data_dir / "cache" / "remote.png").exists()
        assert (self.data_dir / INDEX_FILENAME).read_bytes() == original_manifest
        assert not (self.data_dir / ".ohmymeme-pull-recovery.json").exists()

    def test_pull_failure_does_not_apply_metadata_or_rebuild_manifest(self):
        self.fake_backend.remote_memes = {
            "test.png": _entry("test.png", "abc", sort_order=0),
            "missing.png": _entry("missing.png", "x", sort_order=1),
        }
        self.fake_backend.remote_files = {"test.png"}
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()

        with (
            patch.object(self.fake_db, "apply_remote_pull_metadata") as apply,
            patch.object(self.sync_instance, "_build_manifest") as rebuild,
        ):
            with self.assertRaises(SyncError):
                sync.pull()

        apply.assert_not_called()
        rebuild.assert_not_called()
        self.assertEqual(
            (self.data_dir / INDEX_FILENAME).read_bytes(), original_manifest
        )

    def test_pull_partial_failure_keeps_new_rows_and_files_out_of_state(self):
        self._set_local_memes([])
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        self.fake_backend.remote_memes = {
            "new.png": _entry("new.png", "new", sort_order=0),
            "missing.png": _entry("missing.png", "missing", sort_order=1),
        }
        self.fake_backend.remote_files = {"new.png"}

        with self.assertRaises(SyncError):
            sync.pull()

        self.assertEqual(self.fake_db.rows, [])
        self.assertFalse((self.data_dir / "cache" / "new.png").exists())
        self.assertEqual(
            (self.data_dir / INDEX_FILENAME).read_bytes(), original_manifest
        )

    def test_pull_partial_failure_restores_overwritten_cache_bytes(self):
        original_cache = (self.data_dir / "cache" / "test.png").read_bytes()
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        original_rows = list(self.fake_db.rows)
        self.fake_backend.remote_memes = {
            "test.png": _entry("test.png", "changed", sort_order=0),
            "missing.png": _entry("missing.png", "missing", sort_order=1),
        }
        self.fake_backend.remote_files = {"test.png"}

        with self.assertRaises(SyncError):
            sync.pull()

        self.assertEqual(
            (self.data_dir / "cache" / "test.png").read_bytes(), original_cache
        )
        self.assertEqual(self.fake_db.rows, original_rows)
        self.assertEqual(
            (self.data_dir / INDEX_FILENAME).read_bytes(), original_manifest
        )

    def test_pull_metadata_failure_restores_manifest_and_new_state(self):
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        original_rows = list(self.fake_db.rows)
        original_order = list(self.fake_db.order)
        original_collections = list(self.fake_db.collections)
        self.fake_backend.remote_memes = {"new.png": _entry("new.png", "new")}
        self.fake_backend.remote_files = {"new.png"}

        with patch.object(
            self.pull_commit, "_apply_metadata",
            side_effect=RuntimeError("db failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "db failure"):
                sync.pull()

        self.assertEqual(self.fake_db.rows, original_rows)
        self.assertEqual(self.fake_db.order, original_order)
        self.assertEqual(self.fake_db.collections, original_collections)
        self.assertFalse((self.data_dir / "cache" / "new.png").exists())
        self.assertEqual(
            (self.data_dir / INDEX_FILENAME).read_bytes(), original_manifest
        )

    def test_pull_failure_does_not_remove_local_before_commit_boundary(self):
        self._set_local_memes([{"filename": "old.png", "sha256": "old"}])
        self.fake_backend.remote_memes = {
            "missing.png": _entry("missing.png", "missing")
        }
        self.fake_backend.remote_files = set()

        with self.assertRaises(SyncError):
            sync.pull(remove_local=True)

        self.assertIsNotNone(self.fake_db.get_by_filename("old.png"))
        self.assertTrue((self.data_dir / "cache" / "old.png").exists())

    def test_pull_remove_local_commits_remote_manifest_before_deleting(self):
        self._set_local_memes([{"filename": "old.png", "sha256": "old"}])
        self.fake_backend.remote_memes = {"remote.png": _entry("remote.png", "remote")}
        self.fake_backend.remote_files = {"remote.png"}

        result = sync.pull(remove_local=True)

        self.assertEqual(result["removed_local"], 1)
        self.assertIsNone(self.fake_db.get_by_filename("old.png"))
        self.assertFalse((self.data_dir / "cache" / "old.png").exists())
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual([m["filename"] for m in local["memes"]], ["remote.png"])

    def test_manifest_replace_failure_keeps_empty_collections(self):
        self.fake_db.rows = []
        self.fake_db.collections = [(1, "empty", None, 0)]
        with patch(
            "ohmymeme.adapters.filesystem.journal.os.replace", side_effect=OSError("disk full")
        ):
            from ohmymeme.application.library.manifest import build as _build

            with self.assertRaises(OSError):
                _build(self.fake_db, self.manifest_files)

        self.assertEqual(self.fake_db.deleted_collections, [])

    def test_pull_manifest_replace_failure_reverts_new_rows_and_files(self):
        self._set_local_memes([])
        original_manifest = (self.data_dir / INDEX_FILENAME).read_bytes()
        self.fake_backend.remote_memes = {"new.png": _entry("new.png", "new")}
        with patch(
            "ohmymeme.adapters.filesystem.journal.os.replace", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                sync.pull()

        self.assertEqual(self.fake_db.rows, [])
        self.assertFalse((self.data_dir / "cache" / "new.png").exists())
        self.assertEqual(
            (self.data_dir / INDEX_FILENAME).read_bytes(), original_manifest
        )

    def test_build_manifest_atomic_replace_preserves_old_on_failure(self):
        """build_manifest 原子替换：os.replace 失败时旧清单完好"""
        old = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        with patch(
            "ohmymeme.adapters.filesystem.journal.os.replace", side_effect=OSError("disk full")
        ):
            from ohmymeme.application.library.manifest import build as _build

            with self.assertRaises(OSError):
                _build(self.fake_db, self.manifest_files)
        after = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(after, old)

    def test_build_manifest_replace_failure_propagates_and_cleans_temp(self):
        old = (self.data_dir / INDEX_FILENAME).read_bytes()
        with patch(
            "ohmymeme.adapters.filesystem.journal.os.replace", side_effect=OSError("disk full")
        ):
            from ohmymeme.application.library.manifest import build as _build

            with self.assertRaises(OSError):
                _build(self.fake_db, self.manifest_files)

        self.assertEqual((self.data_dir / INDEX_FILENAME).read_bytes(), old)
        self.assertFalse((self.data_dir / f"{INDEX_FILENAME}.tmp").exists())

    # ─── PR3 新增用例 ───

    def test_push_skips_consistent_remote_file(self):
        """远端真实存在且 hash 一致 → 跳过"""
        self.fake_backend.remote_memes = {"test.png": _entry("test.png", "abc")}
        result = sync.push()
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["uploaded"], 0)

    def test_push_reuploads_when_remote_file_missing(self):
        """远端清单声称一致但真实文件缺失 → push 重新上传（污染自愈）"""
        # 远端清单有 test.png(同hash)，但物理文件缺失
        self.fake_backend.remote_memes = {"test.png": _entry("test.png", "abc")}
        self.fake_backend.remote_files = set()  # 物理缺失
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)  # 重新上传而非 skip
        self.assertEqual(result["skipped"], 0)
        self.assertIn("test.png", self.fake_backend.remote_files)  # 已补传

    def test_push_reuploads_when_existence_check_fails(self):
        """file_exists 复核异常 → 保守重传（不依赖污染清单）"""
        self.fake_backend.remote_memes = {"test.png": _entry("test.png", "abc")}
        self.fake_backend.raise_on_exists.add("test.png")
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(result["skipped"], 0)

    # ─── PR4 新增用例 ───

    def test_cleanup_remote_orphans_lists(self):
        """远端真实文件多于清单 → 识别孤儿（不删除）"""
        self.fake_backend.remote_memes = {"a.png": _entry("a.png", "x")}
        self.fake_backend.remote_files.add("orphan.png")  # 真实存在但清单无记录
        result = cleanup_remote_orphans(delete=False)
        self.assertTrue(result["ok"])
        self.assertIn("orphan.png", result["orphans"])
        self.assertNotIn("a.png", result["orphans"])

    def test_cleanup_remote_orphans_deletes(self):
        """清理孤儿：delete=True 删除真实孤儿文件"""
        self.fake_backend.remote_memes = {"a.png": _entry("a.png", "x")}
        self.fake_backend.remote_files.add("orphan.png")
        scan = cleanup_remote_orphans()
        result = cleanup_remote_orphans(delete=True, approval=scan["approval"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["removed"], 1)
        self.assertNotIn("orphan.png", self.fake_backend.remote_files)

    def test_delete_all_remote_failure_returns_false_without_counting_deletes(self):
        # Given: a remote file backend that rejects every delete request
        self.fake_backend.remote_memes = {"orphan.png": _entry("orphan.png")}
        self.fake_backend.delete_ok = False

        # When: delete-all is requested through the legacy public export
        result = sync.delete_all_remote()

        # Then: failure is visible and no deletion is counted as successful
        self.assertFalse(result["ok"])
        self.assertEqual(result["deleted"], 0)

    def test_cleanup_remote_orphans_failure_returns_false_and_zero_removed(self):
        # Given: an orphan and a backend whose DELETE operation fails
        self.fake_backend.remote_memes = {}
        self.fake_backend.remote_files = {"orphan.png"}
        self.fake_backend.delete_ok = False

        # When: cleanup attempts the orphan deletion
        scan = cleanup_remote_orphans()
        result = cleanup_remote_orphans(delete=True, approval=scan["approval"])

        # Then: the response reports the failed mutation accurately
        self.assertFalse(result["ok"])
        self.assertEqual(result["removed"], 0)

    def test_cleanup_remote_orphans_requires_enumeration(self):
        """后端无法枚举时返回扫描失败。"""
        self.fake_backend.remote_memes = {"a.png": _entry("a.png", "x")}
        with patch.object(
            self.fake_backend, "list_files", side_effect=NotImplementedError
        ):
            result = cleanup_remote_orphans(delete=False)
        self.assertFalse(result["ok"])
        self.assertIn("无法枚举", result["error"])

    # ─── PR5 新增用例 ───

    def test_cleanup_stale_temp_files(self):
        """启动清理：删除中断遗留临时文件，保留正式清单"""
        (self.data_dir / ".remote-index-abc.json").write_text("x")
        (self.data_dir / ".remote-merged-def.json").write_text("x")
        (self.data_dir / "meme-index.json.tmp").write_text("x")
        from ohmymeme.adapters.filesystem.sync_temp import cleanup_stale_temp_files

        count = cleanup_stale_temp_files(self.cfg.data_dir)
        self.assertEqual(count, 3)
        self.assertFalse((self.data_dir / ".remote-index-abc.json").exists())
        self.assertFalse((self.data_dir / ".remote-merged-def.json").exists())
        self.assertFalse((self.data_dir / "meme-index.json.tmp").exists())
        self.assertTrue((self.data_dir / "meme-index.json").exists())

    def test_cleanup_stale_temp_files_covers_cache(self):
        """启动清理不删除用户缓存根内未登记的临时文件"""
        cache = self.data_dir / "cache"
        (cache / "abc.png.tmp").write_text("x")
        from ohmymeme.adapters.filesystem.sync_temp import cleanup_stale_temp_files

        count = cleanup_stale_temp_files(self.cfg.data_dir)
        self.assertEqual(count, 0)
        self.assertTrue((cache / "abc.png.tmp").exists())

    def test_download_index_leaves_no_temp(self):
        """download_index 使用唯一临时文件且结束后清理，无残留"""
        self.fake_backend.remote_memes = {"a.png": _entry("a.png", "x")}
        context = self.sync_instance._context()
        data = transfer.download_index(context, context.token)
        self.assertIsNotNone(data)
        leftovers = [
            p for p in self.data_dir.iterdir() if p.name.startswith(".remote-")
        ]
        self.assertEqual(leftovers, [])

    def test_fetch_remote_memes_download_failure_leaves_no_temp(self):
        """远端 manifest 存在但下载失败 → 无 .remote-index-* 残留"""
        self.fake_backend.manifest_download_ok = False
        with self.assertRaises(SyncError):
            sync.push()
        leftovers = [
            p for p in self.data_dir.iterdir() if p.name.startswith(".remote-index-")
        ]
        self.assertEqual(leftovers, [])

    # ─── PR6 新增用例 ───

    def test_push_worker_stats_no_overcount(self):
        """worker 异常路径：errors 不重复计数（2 个文件各计 1 次）"""
        self._set_local_memes(
            [
                {"filename": "a.png", "sha256": "a"},
                {"filename": "b.png", "sha256": "b"},
            ]
        )
        self.fake_backend.meme_ok = False  # 上传失败
        self.fake_backend.upload_raises.add("b.png")  # b.png 上传时抛异常
        with self.assertRaises(SyncError) as ctx:
            sync.push()
        # 旧实现会把 b.png 抛异常的剩余条目重复计数成 3
        self.assertIn("2 个文件上传失败", str(ctx.exception))

    def test_push_get_backend_failure_releases_lock(self):
        """_get_backend 抛异常后运行锁被释放，后续 push 可正常执行"""
        with self.sync_instance._bind(
            sync_service._require_runtime().lease,
            lambda: (_ for _ in ()).throw(SyncError("No sync type configured")),
        ):
            with self.assertRaises(SyncError):
                sync.push()
        # 锁已释放，可再次正常 push
        result = sync.push()
        self.assertEqual(result["uploaded"], 1)

    # ─── PR8 新增用例 ───

    def test_push_failed_items_reported(self):
        """push 上传失败时，实例 failed_items 记录失败文件。"""
        self._set_local_memes(
            [
                {"filename": "a.png", "sha256": "a"},
                {"filename": "b.png", "sha256": "b"},
            ]
        )
        self.fake_backend.meme_ok = False
        with self.assertRaises(SyncError):
            sync.push()
        failed = get_sync_progress().get("failed_items", [])
        self.assertEqual(len(failed), 2)
        for item in failed:
            self.assertEqual(item["status"], "error")
            self.assertIn(item["filename"], {"a.png", "b.png"})

    def test_push_delete_unknown_reported(self):
        """delete_remote=True 删除复核异常 → failed_files 记录 unknown 状态"""
        self.fake_backend.remote_memes = {"ghost.png": _entry("ghost.png", "x")}
        self.fake_backend.delete_ok = False
        self.cfg.set("sync_delete_remote", True)
        with patch.object(self.fake_backend, "list_files", side_effect=OSError("no listing")):
            result = sync.push()
        unknowns = [
            f for f in result.get("failed_files", []) if f["status"] == "unknown"
        ]
        self.assertEqual(len(unknowns), 1)
        self.assertEqual(unknowns[0]["filename"], "ghost.png")

    def test_pull_failed_items_reported(self):
        """pull 部分下载失败时，实例 failed_items 记录失败文件。"""
        self.fake_backend.remote_memes = {
            "test.png": _entry("test.png", "abc", sort_order=0),
            "missing.png": _entry("missing.png", "x", sort_order=1),
        }
        self.fake_backend.remote_files = {"test.png"}
        with self.assertRaises(SyncError):
            sync.pull()
        failed = get_sync_progress().get("failed_items", [])
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["filename"], "missing.png")
        self.assertEqual(failed[0]["status"], "error")

    def test_heartbeat_renumbers_confirmed_and_remote_entries(self):
        local = json.loads((self.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
        remote = {"remote.png": _entry("remote.png", "remote", sort_order=0)}

        heartbeat = transfer.heartbeat_data(local, remote, ["test.png"])

        assert [meme["filename"] for meme in heartbeat["memes"]] == [
            "remote.png",
            "test.png",
        ]
        assert [meme["sort_order"] for meme in heartbeat["memes"]] == [0, 1]

    def test_heartbeat_appends_new_entries_in_local_order(self):
        remote = {
            name: _entry(name, f"remote-{name}", sort_order=index)
            for index, name in enumerate(("b.png", "a.png", "c.png"))
        }
        local = {
            "memes": [
                _entry(name, f"local-{name}", sort_order=index)
                for index, name in enumerate(
                    ("a.png", "new-b.png", "b.png", "pending.png", "new-a.png")
                )
            ]
        }

        entries = transfer.heartbeat_data(
            local, remote, ["new-a.png", "a.png", "new-b.png"]
        )["memes"]

        assert [entry["filename"] for entry in entries] == [
            "b.png", "a.png", "c.png", "new-b.png", "new-a.png"
        ]
        assert [entry["sort_order"] for entry in entries] == list(range(5))
        assert entries[1]["sha256"] == local["memes"][0]["sha256"]
        assert entries[0]["sha256"] == remote["b.png"]["sha256"]

    def test_heartbeat_keeps_implicit_remote_members_before_new_upload(self):
        remote = {
            name: dict(_entry(name, sort_order=i), dir="parent/album")
            for i, name in enumerate(("a.png", "b.png"))
        }
        local = {
            "memes": [dict(_entry("new.png"), dir="parent/album")],
            "collections": [{"name": "parent", "filenames": [], "children": [
                {"name": "album", "filenames": ["new.png"]}
            ]}],
        }
        snapshot = transfer.heartbeat_data(local, remote, ["new.png"])
        album = snapshot["collections"][0]["children"][0]
        assert album["filenames"] == ["a.png", "b.png", "new.png"]

    def test_cancelled_push_keeps_remote_nested_collection_order(self):
        self._set_local_memes([_entry(name) for name in ("new.png", "b.png", "a.png")])
        for row in self.fake_db.rows:
            row["rel_path"] = "parent/child"
        self.fake_db.collections = [(1, "parent", None, 0), (2, "child", 1, 0)]
        rows = self.fake_db.rows
        self.fake_db.search = lambda collection_id=None, **kwargs: {
            None: rows, 1: [], 2: [rows[1], rows[2], rows[0]],
        }[collection_id]
        local = {
            "version": 5,
            "memes": [
                dict(_entry(name, sort_order=index), dir="parent/child")
                for index, name in enumerate(("new.png", "b.png", "a.png"))
            ],
            "collections": [
                {
                    "name": "parent",
                    "filenames": [],
                    "children": [
                        {"name": "child", "filenames": ["b.png", "a.png", "new.png"]},
                    ],
                }
            ],
        }
        remote = {
            "version": 5,
            "memes": [
                dict(_entry(name, sort_order=index), dir=directory)
                for index, (name, directory) in enumerate(
                    (
                        ("a.png", "parent/child"),
                        ("b.png", "parent/child"),
                        ("remote.png", "parent/remote-only"),
                    )
                )
            ],
            "collections": [
                {
                    "name": "parent",
                    "filenames": [],
                    "children": [
                        {"name": "child", "filenames": ["a.png", "b.png"]},
                        {"name": "remote-only", "filenames": ["remote.png"]},
                    ],
                }
            ],
        }
        (self.data_dir / INDEX_FILENAME).write_text(json.dumps(local), encoding="utf-8")
        self.fake_backend.manifest_content = json.dumps(remote)
        upload = self.fake_backend.upload_file
        token = self.sync_instance._context().token

        def cancel_after_upload(path, key):
            result = upload(path, key)
            if key.endswith("/new.png"):
                token.cancel()
            return result

        with patch.object(
            self.fake_backend, "upload_file", side_effect=cancel_after_upload
        ):
            result = sync.push()

        assert result["cancelled"] and result["final_manifest_committed"]
        assert (result["uploaded"], result["skipped"]) == (1, 0)
        expected = remote["collections"]
        expected[0]["children"][0]["filenames"].append("new.png")
        assert self.fake_backend.manifest_payload["collections"] == expected

    def test_cancelled_push_keeps_unconfirmed_members_and_moves_confirmed_member(self):
        self._set_local_memes([_entry(name) for name in ("move.png", "pending.png")])
        for row in self.fake_db.rows:
            row["rel_path"] = "target"
        self.fake_db.collections = [(1, "target", None, 0)]
        rows = self.fake_db.rows
        self.fake_db.search = lambda collection_id=None, **kwargs: (
            rows[::-1] if collection_id else rows
        )
        local = {
            "version": 5,
            "memes": [
                dict(_entry("move.png"), dir="target"),
                dict(_entry("pending.png", sort_order=1), dir="target"),
            ],
            "collections": [
                {"name": "target", "filenames": ["pending.png", "move.png"]}
            ],
        }
        remote = {
            "version": 5,
            "memes": [
                dict(_entry("move.png"), sha256="a" * 64, dir="old"),
                dict(_entry("pending.png", sort_order=1), dir="old"),
                dict(_entry("resident.png", sort_order=2), dir="target"),
            ],
            "collections": [
                {"name": "old", "filenames": ["move.png", "pending.png"]},
                {"name": "target", "filenames": ["resident.png"]},
            ],
        }
        (self.data_dir / INDEX_FILENAME).write_text(json.dumps(local), encoding="utf-8")
        self.fake_backend.manifest_content = json.dumps(remote)
        upload = self.fake_backend.upload_file
        token = self.sync_instance._context().token

        def cancel_after_upload(path, key):
            result = upload(path, key)
            if key.endswith("/move.png"):
                token.cancel()
            return result

        with patch.object(
            self.fake_backend, "upload_file", side_effect=cancel_after_upload
        ):
            result = sync.push()

        assert result["cancelled"] and result["final_manifest_committed"]
        payload = self.fake_backend.manifest_payload
        assert payload["collections"] == [
            {"name": "old", "filenames": ["pending.png"]},
            {"name": "target", "filenames": ["resident.png", "move.png"]},
        ]
        assert {entry["filename"]: entry["dir"] for entry in payload["memes"]} == {
            "move.png": "target",
            "pending.png": "old",
            "resident.png": "target",
        }

    def test_cancelled_push_prunes_confirmed_deletion_from_remote_collection(self):
        self.fake_backend.remote_memes = {
            "a-deleted.png": dict(_entry("a-deleted.png"), dir="parent/pruned"),
            "b-retained.png": dict(
                _entry("b-retained.png", sort_order=1), dir="parent/kept"
            ),
        }
        self.fake_backend.manifest_content = json.dumps(
            {
                "version": 5,
                "memes": list(self.fake_backend.remote_memes.values()),
                "collections": [
                    {
                        "name": "parent",
                        "filenames": [],
                        "children": [
                            {"name": "pruned", "filenames": ["a-deleted.png"]},
                            {"name": "kept", "filenames": ["b-retained.png"]},
                        ],
                    }
                ],
            }
        )
        delete = self.fake_backend.delete_file
        token = self.sync_instance._context().token

        def cancel_after_delete(key):
            result = delete(key)
            token.cancel()
            return result

        with patch.object(
            self.fake_backend, "delete_file", side_effect=cancel_after_delete
        ):
            result = sync.push(delete_remote=True)

        assert result["cancelled"] and result["final_manifest_committed"]
        assert result["deleted"] == 1
        payload = self.fake_backend.manifest_payload
        assert payload["collections"] == [
            {
                "name": "parent",
                "filenames": [],
                "children": [
                    {"name": "kept", "filenames": ["b-retained.png"]},
                ],
            }
        ]
        assert [entry["filename"] for entry in payload["memes"]] == [
            "b-retained.png",
            "test.png",
        ]

    def test_v5_parent_rollup_does_not_upgrade_kept_or_heartbeat(self):
        # v5 的父组汇总不是独立成员，不能触发未审批的升级。
        entry = dict(_entry("old.png", sort_order=0), dir="A/B")
        groups = [{"name": "A", "filenames": ["OLD.PNG"], "children": [
            {"name": "B", "filenames": ["old.png"]}
        ]}]
        local = {"version": 5, "memes": [], "collections": []}
        for data in (
            transfer.heartbeat_data(local, {"old.png": entry}, [], remote_collections=groups),
            transfer.merge_kept_manifest(local, [entry], groups),
        ):
            assert data["version"] == 5
            assert data["collections"][0]["filenames"] == []
            assert data["collections"][0]["children"][0]["filenames"] == ["old.png"]

    def test_heartbeat_reorders_confirmed_items_and_preserves_multi_group_v6(self):
        remote = {
            "r1.png": dict(_entry("r1.png", sort_order=0), dir="pack-a"),
            "a.png": dict(_entry("a.png", sort_order=1), dir="pack-a"),
            "r2.png": dict(_entry("r2.png", sort_order=2), dir="pack-a"),
            "b.png": dict(_entry("b.png", sort_order=3), dir="pack-a"),
        }
        remote_collections = [
            {"name": "pack-a", "filenames": ["r1.png", "a.png", "r2.png", "b.png"]},
            {"name": "pack-b", "filenames": ["r1.png", "a.png"]},
        ]
        local = {
            "version": 6,
            "memes": [
                dict(_entry("b.png", sort_order=0), dir="pack-a"),
                dict(_entry("a.png", sort_order=1), dir="pack-a"),
                dict(_entry("new.png", sort_order=2), dir="pack-b"),
            ],
            "collections": [
                {"name": "pack-a", "filenames": ["b.png", "a.png", "new.png"]},
                {"name": "pack-b", "filenames": ["new.png", "b.png"]},
            ],
        }

        snapshot = transfer.heartbeat_data(
            local,
            remote,
            ["a.png", "b.png", "new.png"],
            remote_collections=remote_collections,
            remote_version=6,
        )

        assert snapshot["version"] == 6
        assert snapshot["collections"] == [
            {
                "name": "pack-a",
                "filenames": ["r1.png", "b.png", "r2.png", "a.png", "new.png"],
            },
            {
                "name": "pack-b",
                "filenames": ["r1.png", "new.png", "b.png"],
            },
        ]

    def test_heartbeat_keeps_inserted_first_member_and_remote_spelling(self):
        # 本地首位新增成员，远端保留项的分组引用使用不同大小写。
        remote = {name: dict(_entry(name, sort_order=i), dir="a")
                  for i, name in enumerate(("old.png", "keep.png"))}
        local = {
            "version": 5,
            "memes": [dict(_entry("new.png", sort_order=0), dir="a"), dict(remote["old.png"], sort_order=1)],
            "collections": [{"name": "a", "filenames": ["new.png", "old.png"]}],
        }
        groups = [{"name": "a", "filenames": ["old.png", "keep.png"]},
                  {"name": "b", "filenames": ["KEEP.PNG"]}]
        result = transfer.heartbeat_data(
            local, remote, ["old.png", "new.png"], remote_collections=groups, remote_version=6
        )
        assert result["collections"][0]["filenames"] == ["new.png", "keep.png", "old.png"]
        assert result["collections"][1]["filenames"] == ["keep.png"]
        assert result["version"] == 6

    def test_push_keeps_remote_only_multi_group_collections_without_migration(self):
        # 本地单组 v5 上传到远端 v6 且 delete_remote=False 时，保留远端独有文件的多组归属并维持 v6。
        self._set_local_memes([{"filename": "local.png"}])
        local = {
            "version": 5,
            "memes": [dict(_entry("local.png", sort_order=0), dir="pack-a")],
            "collections": [{"name": "pack-a", "filenames": ["local.png"]}],
        }
        (self.data_dir / INDEX_FILENAME).write_text(json.dumps(local), encoding="utf-8")
        self.fake_db.rows = [
            {
                "id": 1,
                "filename": "local.png",
                "original_name": "local",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "pack-a",
            }
        ]
        self.fake_db.collections = [(1, "pack-a", None, 0)]
        remote_v6 = {
            "version": 6,
            "memes": [dict(_entry("kept.png", sort_order=0), dir="pack-a")],
            "collections": [
                {"name": "pack-a", "filenames": ["kept.png"]},
                {"name": "pack-b", "filenames": ["kept.png"]},
            ],
        }
        self.fake_backend.manifest_content = json.dumps(remote_v6)
        self.fake_backend.remote_files = {"kept.png"}

        result = sync.push(delete_remote=False)

        assert result["committed"] is True
        payload = self.fake_backend.manifest_payload
        assert payload["version"] == 6
        assert [m["filename"] for m in payload["memes"]] == ["local.png", "kept.png"]
        assert payload["collections"] == [
            {"name": "pack-a", "filenames": ["local.png", "kept.png"]},
            {"name": "pack-b", "filenames": ["kept.png"]},
        ]

    def test_merge_kept_v6_does_not_fabricate_dir_group_for_explicit_v6_entries(self):
        local = {
            "version": 5,
            "memes": [dict(_entry("local.png", sort_order=0), dir="pack-a")],
            "collections": [{"name": "pack-a", "filenames": ["local.png"]}],
        }
        kept = [dict(_entry("kept.png", sort_order=0), dir="pack-old")]
        remote_collections = [{"name": "pack-b", "filenames": ["kept.png"]}]

        merged = transfer.merge_kept_manifest(
            local, kept, remote_collections, remote_version=6
        )

        assert merged["version"] == 6
        assert merged["collections"] == [
            {"name": "pack-a", "filenames": ["local.png"]},
            {"name": "pack-b", "filenames": ["kept.png"]},
        ]

    # ─── manifest v4 目录字段与 pull 落盘 ───

    def test_push_manifest_declares_directory_and_version_5(self):
        """push 写出的远端 manifest 为 v5 并带出每条目的目录"""
        self.fake_db.rows = [
            {
                "id": 1,
                "filename": "test.png",
                "original_name": "test",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "group/sub",
            }
        ]

        sync.push()

        payload = self.fake_backend.manifest_payload
        self.assertEqual(payload["version"], 5)
        self.assertEqual(
            [(m["filename"], m["dir"]) for m in payload["memes"]],
            [("test.png", "group/sub")],
        )

    def test_push_manifest_declares_duplicate_filename_once(self):
        """同名多行只声明一次：取最深目录，深度并列取下 id 最小"""
        (self.data_dir / "cache" / "dup.png").write_bytes(REMOTE_PNG)
        (self.data_dir / "cache" / "tie.png").write_bytes(REMOTE_PNG)
        self.fake_db.rows = [
            {
                "id": 5,
                "filename": "dup.png",
                "original_name": "dup",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "",
            },
            {
                "id": 9,
                "filename": "dup.png",
                "original_name": "dup",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "deep/er",
            },
            {
                "id": 7,
                "filename": "tie.png",
                "original_name": "tie",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "alpha",
            },
            {
                "id": 3,
                "filename": "tie.png",
                "original_name": "tie",
                "file_hash": REMOTE_PNG_HASH,
                "file_size": len(REMOTE_PNG),
                "rel_path": "beta",
            },
        ]

        sync.push()

        memes = self.fake_backend.manifest_payload["memes"]
        self.assertEqual(
            sorted((m["filename"], m["dir"]) for m in memes),
            [("dup.png", "deep/er"), ("tie.png", "beta")],
        )

    def test_pull_lands_file_in_declared_v4_directory(self):
        """远端 v4 manifest 的 dir 决定本地落盘子目录"""
        self._set_local_memes([])
        self.fake_backend.remote_memes = {
            "remote.png": _entry("remote.png", sort_order=0)
        }
        self.fake_backend.manifest_content = json.dumps(
            {
                "version": 5,
                "memes": [
                    {
                        "filename": "remote.png",
                        "name": "remote",
                        "sha256": REMOTE_PNG_HASH,
                        "file_size": len(REMOTE_PNG),
                        "mtime": "",
                        "sort_order": 0,
                        "dir": "group/sub",
                    }
                ],
                "collections": [],
            }
        )

        result = sync.pull()

        self.assertEqual(result["downloaded"], 1)
        self.assertTrue(
            (self.data_dir / "cache" / "group" / "sub" / "remote.png").exists()
        )
        self.assertFalse((self.data_dir / "cache" / "remote.png").exists())

    def test_pull_rejects_legacy_collections_manifest(self):
        """旧版 manifest 必须先迁移或由新版客户端 push。"""
        self._set_local_memes([])
        self.fake_backend.remote_memes = {
            "remote.png": _entry("remote.png", sort_order=0)
        }
        self.fake_backend.manifest_content = json.dumps(
            {
                "version": 4,
                "memes": [
                    {
                        "filename": "remote.png",
                        "name": "remote",
                        "sha256": REMOTE_PNG_HASH,
                        "file_size": len(REMOTE_PNG),
                        "mtime": "",
                        "sort_order": 0,
                    }
                ],
                "collections": [
                    {
                        "name": "A",
                        "filenames": [],
                        "children": [{"name": "B", "filenames": ["remote.png"]}],
                    }
                ],
            }
        )

        with self.assertRaisesRegex(SyncError, "迁移.*push"):
            sync.pull()

        self.assertFalse((self.data_dir / "cache" / "A" / "B" / "remote.png").exists())
        self.assertFalse((self.data_dir / "cache" / "remote.png").exists())


class TestSafeRemoteFname(unittest.TestCase):
    """远端 manifest 文件名安全校验（防路径穿越）"""

    def test_accepts_normal_filenames(self):
        for name in (
            "a.png",
            "abc123.png",
            "表情.webp",
            "a b.gif",
            "ohmm_stego_abcdef.gif",
        ):
            self.assertTrue(plan._safe_remote_fname(name), name)

    def test_rejects_traversal_and_absolute(self):
        for name in (
            "../evil.png",
            "..",
            ".",
            "a/../../b.png",
            "dir/file.png",
            "/etc/passwd",
            "\\windows\\system32\\cmd.exe",
            "~/secret.png",
            "",
            ".hidden",
            123,
            None,
        ):
            self.assertFalse(plan._safe_remote_fname(name), name)


class TestSafeRemoteDir(unittest.TestCase):
    """远端 manifest 目录安全校验（防路径穿越）"""

    def test_accepts_root_and_nested_dirs(self):
        for name in ("", "group", "group/sub", "中文/子目录"):
            self.assertTrue(plan._safe_remote_dir(name), name)

    def test_rejects_traversal_absolute_and_bad_segments(self):
        for name in (
            "/abs",
            "..",
            ".",
            "a/../b",
            "a//b",
            "a\\b",
            "a/./b",
            ".hidden",
            "C:",
            5,
            None,
        ):
            self.assertFalse(plan._safe_remote_dir(name), name)


def test_apply_remote_collections_assigns_duplicate_filename_to_deepest_group():
    """同一文件名出现在多个远端分组时，只加入层级最深的分组"""
    from ohmymeme.application.sync.plan import _apply_remote_collections

    class _Db:
        def __init__(self):
            self.created = []
            self.members = []

        def create_collection(self, name, parent_id=None):
            self.created.append((name, parent_id))
            return len(self.created)

        def get_by_filename(self, filename):
            return {"id": 7} if filename == "dup.png" else None

        def add_to_collection(self, meme_id, collection_id):
            self.members.append((meme_id, collection_id))

    nested = _Db()
    _apply_remote_collections(
        {
            "collections": [
                {
                    "name": "A",
                    "filenames": ["dup.png"],
                    "children": [{"name": "B", "filenames": ["dup.png"]}],
                },
                {"name": "Z", "filenames": ["dup.png"]},
            ]
        },
        nested,
    )

    assert [name for name, _ in nested.created] == ["A", "B", "Z"]
    assert nested.members == [(7, 2)]  # 只加入最深分组 B

    tied = _Db()
    _apply_remote_collections(
        {
            "collections": [
                {"name": "First", "filenames": ["dup.png"]},
                {"name": "Second", "filenames": ["dup.png"]},
            ]
        },
        tied,
    )

    assert tied.members == [(7, 1)]  # 深度并列取先出现者


if __name__ == "__main__":
    unittest.main()
