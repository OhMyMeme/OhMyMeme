"""OhMyMeme 核心模块测试"""

import json
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock as mock
import zipfile
from pathlib import Path
from unittest.mock import patch

# 确保 src 在导入路径中
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ohmymeme import __app_name__, __version__
from ohmymeme.adapters.filesystem.assets import AssetPaths, is_safe_dir
from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.security.secret_box import decrypt_data, encrypt_data
from ohmymeme.adapters.sqlite.store import MemeDB


class TestVersion(unittest.TestCase):
    def test_version(self):
        self.assertIsNotNone(re.match(r"\d+\.\d+\.\d+", __version__))
        self.assertEqual(__app_name__, "OhMyMeme")


class TestCrypto(unittest.TestCase):
    def test_encrypt_decrypt(self):
        original = "test_secret_key_123!@#"
        enc = encrypt_data(original)
        self.assertNotEqual(enc, original)
        dec = decrypt_data(enc)
        self.assertEqual(dec, original)

    def test_empty(self):
        self.assertEqual(decrypt_data(""), "")
        self.assertEqual(encrypt_data(""), "")

    def test_invalid(self):
        self.assertEqual(decrypt_data("invalid!@#base64!!"), "")


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.config_path = self.tmp_dir / "config.json"

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_defaults(self):
        cfg = Config(self.config_path)
        self.assertEqual(cfg.get("hotkey"), "Ctrl+Alt+N")
        self.assertIs(cfg.get("hotkey_show_at_mouse"), False)
        self.assertEqual(cfg.get("sync_auto_fetch_index"), False)
        self.assertEqual(cfg.get("sync_auto_sync"), False)
        self.assertIsNone(cfg.get("sync_connection"))
        self.assertEqual(cfg.get("cache_max_size_mb"), 500)

    def test_set_get(self):
        cfg = Config(self.config_path)
        cfg.set("hotkey", "Ctrl+Shift+X")
        self.assertEqual(cfg.get("hotkey"), "Ctrl+Shift+X")

    def test_connection_reference_persists_through_bulk_update(self):
        cfg = Config(self.config_path)
        connection = {"plugin_id": "unknown.store", "service_id": "objects", "arguments": {}}
        cfg.update_from_dict({"sync_connection": connection})
        cfg.save()

        self.assertEqual(Config(self.config_path).get("sync_connection"), connection)

    def test_unknown_legacy_bytes_remain_opaque_when_host_saves(self):
        # 宿主保存公共选项时不解释或丢弃插件待迁移的旧字段。
        encrypted = encrypt_data("plugin-secret")
        self.config_path.write_text(json.dumps({"unknown_legacy_field": encrypted}), encoding="utf-8")
        cfg = Config(self.config_path)
        self.assertIsNone(cfg.get("unknown_legacy_field"))
        self.assertNotIn("unknown_legacy_field", cfg.to_dict())
        cfg.set("hotkey", "Ctrl+Shift+X")
        cfg.save()
        self.assertEqual(json.loads(self.config_path.read_text("utf-8"))["unknown_legacy_field"], encrypted)

    def test_save_load(self):
        cfg = Config(self.config_path)
        cfg.set("hotkey", "Ctrl+Alt+N")
        cfg.set("record_recent_use", False)
        cfg.save()

        cfg2 = Config(self.config_path)
        self.assertEqual(cfg2.get("hotkey"), "Ctrl+Alt+N")
        self.assertIs(cfg2.get("record_recent_use"), False)

    def test_save_replace_failure_preserves_original_bytes_and_cleans_temp(self):
        self.config_path.write_bytes(b'{"hotkey":"old"}\n')
        cfg = Config(self.config_path)
        cfg.set("hotkey", "new")

        with patch("ohmymeme.adapters.config_store.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                cfg.save()

        self.assertEqual(self.config_path.read_bytes(), b'{"hotkey":"old"}\n')
        self.assertFalse(self.config_path.with_name("config.json.tmp").exists())
        self.assertTrue(cfg._dirty)

    def test_hotkey_show_at_mouse_old_config_defaults_false(self):
        self.config_path.write_text('{"hotkey": "Ctrl+Shift+X"}', encoding="utf-8")

        cfg = Config(self.config_path)

        self.assertIs(cfg.get("hotkey_show_at_mouse"), False)

    def test_hotkey_show_at_mouse_persists_and_resets(self):
        cfg = Config(self.config_path)
        cfg.set("hotkey_show_at_mouse", True)
        cfg.save()

        reloaded = Config(self.config_path)
        self.assertIs(reloaded.get("hotkey_show_at_mouse"), True)

        reloaded.reset()
        reloaded.save()

        reset = Config(self.config_path)
        self.assertIs(reset.get("hotkey_show_at_mouse"), False)

    def test_removed_auto_paste_setting_is_not_retained(self):
        self.config_path.write_text('{"auto_paste_meme": true}', encoding="utf-8")

        cfg = Config(self.config_path)

        self.assertNotIn("auto_paste_meme", cfg.to_dict())
        cfg.save()
        self.assertNotIn(
            "auto_paste_meme", self.config_path.read_text(encoding="utf-8")
        )

    def test_property_access(self):
        cfg = Config(self.config_path)
        cfg.auto_start = True
        self.assertTrue(cfg.auto_start)

    def test_cache_dir_default_empty(self):
        cfg = Config(self.config_path)
        self.assertEqual(cfg.get("cache_dir"), "")

    def test_cache_dir_custom(self):
        cfg = Config(self.config_path)
        custom = self.tmp_dir / "my_memes"
        cfg.set("cache_dir", str(custom))
        self.assertEqual(cfg.cache_dir, custom.resolve())
        self.assertTrue(custom.exists())
        cfg.save()
        cfg2 = Config(self.config_path)
        self.assertEqual(cfg2.cache_dir, custom.resolve())

    def test_cache_dir_resolve(self):
        cfg = Config(self.config_path)
        raw = self.tmp_dir / "a" / ".." / "my_memes"
        cfg.set("cache_dir", str(raw))
        self.assertEqual(cfg.cache_dir, (self.tmp_dir / "my_memes").resolve())
        self.assertTrue((self.tmp_dir / "my_memes").exists())

    def test_cache_dir_unavailable_falls_back_to_default(self):
        # 存储盘缺席或路径不可创建时回退默认目录，保留用户配置原值
        blocker = self.tmp_dir / "blocker"
        blocker.write_text("x", encoding="utf-8")
        data_dir = self.tmp_dir / "data"
        unavailable = str(blocker / "memes")
        cfg = Config(self.config_path, data_dir)
        cfg.set("cache_dir", unavailable)

        with self.assertLogs("ohmymeme.adapters.config_store", level="WARNING"):
            resolved = cfg.cache_dir

        self.assertEqual(resolved, data_dir / "cache")
        self.assertTrue(resolved.is_dir())
        self.assertEqual(cfg.get("cache_dir"), unavailable)

    def test_cache_dir_after_fallback_switch(self):
        # 回退结果不缓存为唯一答案，改为可用目录后立即生效
        blocker = self.tmp_dir / "blocker"
        blocker.write_text("x", encoding="utf-8")
        data_dir = self.tmp_dir / "data"
        cfg = Config(self.config_path, data_dir)
        cfg.set("cache_dir", str(blocker / "memes"))
        self.assertEqual(cfg.cache_dir, data_dir / "cache")

        available = self.tmp_dir / "memes"
        cfg.set("cache_dir", str(available))

        self.assertEqual(cfg.cache_dir, available.resolve())
        self.assertTrue(available.is_dir())

    def test_archived_ciphertext_can_be_decoded_without_root_field_mapping(self):
        ciphertext = encrypt_data("legacy-secret")
        self.assertEqual(decrypt_data(ciphertext), "legacy-secret")


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.db_path = self.tmp_dir / "test.db"
        self.db = MemeDB(self.db_path)

    def tearDown(self):
        self.db.close()
        import shutil

        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_add_meme(self):
        mid = self.db.add_meme("test.png", file_hash="abc123", width=100, height=200)
        self.assertIsNotNone(mid)
        meme = self.db.get_by_id(mid)
        self.assertEqual(meme["filename"], "test.png")
        self.assertEqual(meme["file_hash"], "abc123")

    def test_delete_meme(self):
        mid = self.db.add_meme("test.png")
        self.db.delete_meme(mid)
        self.assertIsNone(self.db.get_by_id(mid))

    def test_delete_memes(self):
        m1 = self.db.add_meme("a.png", tags=["shared", "only1"])
        m2 = self.db.add_meme("b.png", tags=["shared"])
        m3 = self.db.add_meme("c.png", tags=["only2"])
        cid = self.db.create_collection("g")
        self.db.add_to_collection(m1, cid)
        self.db.toggle_favorite(m2)
        self.db.delete_memes([m1, m2])
        self.assertIsNone(self.db.get_by_id(m1))
        self.assertIsNone(self.db.get_by_id(m2))
        self.assertIsNotNone(self.db.get_by_id(m3))
        # 孤儿标签一次性修剪
        self.assertEqual(set(self.db.get_all_tags()), {"only2"})
        # 外键级联清理分组成员关系
        rows = (
            self.db._get_conn()
            .execute("SELECT 1 FROM meme_collections WHERE meme_id=?", (m1,))
            .fetchall()
        )
        self.assertEqual(len(rows), 0)
        self.assertFalse(self.db.is_favorite(m2))

    def test_delete_memes_empty_list(self):
        self.db.delete_memes([])  # 空列表不炸

    def test_search(self):
        self.db.add_meme("cat.png", tags=["cat", "funny"])
        self.db.add_meme("dog.png", tags=["dog"])
        self.db.add_meme("cat_dog.png", tags=["cat", "dog"])

        results = self.db.search(keyword="cat")
        self.assertEqual(len(results), 2)

        results = self.db.search(tags=["cat"])
        self.assertEqual(len(results), 2)

        results = self.db.search(keyword="dog")
        self.assertEqual(len(results), 2)

    def test_search_keyword_matches_tag(self):
        self.db.add_meme("img1.png", tags=["小猫"])
        self.db.add_meme("img2.png", tags=["小狗"])
        # 搜索词命中标签名也能搜到
        results = self.db.search(keyword="小猫")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["filename"], "img1.png")
        self.assertEqual(self.db.count(keyword="小狗"), 1)
        self.assertEqual(self.db.count(keyword="不存在的标签"), 0)

    def test_add_tags_to_memes_merge(self):
        mid1 = self.db.add_meme("a.png", tags=["old"])
        mid2 = self.db.add_meme("b.png")
        count = self.db.add_tags_to_memes([mid1, mid2], ["new", " old "])
        self.assertEqual(count, 2)
        self.assertEqual(set(self.db.get_meme_tags(mid1)), {"old", "new"})
        self.assertEqual(set(self.db.get_meme_tags(mid2)), {"old", "new"})
        self.assertEqual(set(self.db.get_all_tags()), {"old", "new"})
        # 空参数不产生变更
        self.assertEqual(self.db.add_tags_to_memes([], ["x"]), 0)
        self.assertEqual(self.db.add_tags_to_memes([mid1], []), 0)
        self.assertEqual(self.db.add_tags_to_memes([mid1], ["  "]), 0)

    def test_add_tags_to_memes_missing_ids(self):
        # 混合有效与不存在的 id：只对存在的表情生效，不抛异常、不部分写入
        mid = self.db.add_meme("a.png")
        count = self.db.add_tags_to_memes([mid, 99999], ["t1"])
        self.assertEqual(count, 1)
        self.assertEqual(set(self.db.get_meme_tags(mid)), {"t1"})
        self.assertEqual(set(self.db.get_all_tags()), {"t1"})
        # 全部 id 不存在：返回 0 且不产生任何标签
        self.assertEqual(self.db.add_tags_to_memes([88888, 99999], ["t2"]), 0)
        self.assertEqual(set(self.db.get_all_tags()), {"t1"})

    def test_add_memes_to_collection_batch(self):
        mid1 = self.db.add_meme("a.png")
        mid2 = self.db.add_meme("b.png")
        cid = self.db.create_collection("g")
        # 混合有效与不存在的 id：只对存在的表情生效
        count = self.db.add_memes_to_collection([mid1, mid2, 99999], cid)
        self.assertEqual(count, 2)
        self.assertEqual(len(self.db.search(collection_id=cid)), 2)
        # 重复加入同一分组：不产生重复关联，计数为 0
        self.assertEqual(self.db.add_memes_to_collection([mid1], cid), 0)
        self.assertEqual(len(self.db.search(collection_id=cid)), 2)
        # 目标分组不存在：抛异常且不产生部分写入
        with self.assertRaises(ValueError):
            self.db.add_memes_to_collection([mid1], 424242)
        self.assertEqual(len(self.db.search(collection_id=cid)), 2)

    def test_move_memes_to_collection_scope_and_dedup(self):
        mid1 = self.db.add_meme("a.png")  # 属于源分组
        mid2 = self.db.add_meme("b.png")  # 不属于源分组，仅属于其他分组
        mid3 = self.db.add_meme("c.png")  # 属于源分组且已在目标分组
        src = self.db.create_collection("src")
        other = self.db.create_collection("other")
        target = self.db.create_collection("t")
        self.db.add_to_collection(mid1, src)
        self.db.add_to_collection(mid3, src)
        self.db.add_to_collection(mid3, target)
        self.db.add_to_collection(mid2, other)

        moved = self.db.move_memes_to_collection([mid1, mid2, mid3], [src], target)
        # 仅 mid1 实际新增目标关联；mid3 重复加入不计；mid2 非源成员不受影响
        self.assertEqual(moved, 1)
        self.assertEqual(self.db.search(collection_id=src), [])
        self.assertEqual(len(self.db.search(collection_id=target)), 2)
        self.assertEqual(len(self.db.search(collection_id=other)), 1)

    def test_move_cascades_empty_group_cleanup(self):
        mid1 = self.db.add_meme("a.png")
        mid2 = self.db.add_meme("b.png")
        parent = self.db.create_collection("p")
        child = self.db.create_collection("c", parent_id=parent)
        keep = self.db.create_collection("keep")  # 源子树外的空分组
        target = self.db.create_collection("t")
        self.db.add_to_collection(mid1, child)
        self.db.add_to_collection(mid2, parent)

        moved = self.db.move_memes_to_collection([mid1, mid2], [parent, child], target)
        self.assertEqual(moved, 2)
        # 源子树内 child 先空、parent 后空，级联清理；子树外的空分组保留
        ids = {c[0] for c in self.db.get_collections()}
        self.assertEqual(ids, {target, keep})

    def test_move_memes_to_collection_batch(self):
        mid1 = self.db.add_meme("a.png")
        mid2 = self.db.add_meme("b.png")  # 仅属于子分组
        parent = self.db.create_collection("p")
        child = self.db.create_collection("c", parent_id=parent)
        self.db.add_to_collection(mid1, parent)
        self.db.add_to_collection(mid2, child)
        target = self.db.create_collection("t")
        # 从源子树整体移出：仅属于子分组的成员也会被移走
        count = self.db.move_memes_to_collection(
            [mid1, mid2, 99999], [parent, child], target
        )
        self.assertEqual(count, 2)
        self.assertEqual(self.db.search(collection_id=parent), [])
        self.assertEqual(self.db.search(collection_id=child), [])
        self.assertEqual(len(self.db.search(collection_id=target)), 2)
        # 目标分组不存在：抛异常且不产生部分写入
        with self.assertRaises(ValueError):
            self.db.move_memes_to_collection([mid1], [parent], 424242)
        self.assertEqual(len(self.db.search(collection_id=target)), 2)

    def test_tags(self):
        mid = self.db.add_meme("test.png", tags=["a", "b", "c"])
        tags = self.db.get_meme_tags(mid)
        self.assertEqual(set(tags), {"a", "b", "c"})

        self.db.set_meme_tags(mid, ["x", "y"])
        tags = self.db.get_meme_tags(mid)
        self.assertEqual(set(tags), {"x", "y"})

    def test_tags_prune_orphans(self):
        mid1 = self.db.add_meme("a.png", tags=["shared", "only1"])
        mid2 = self.db.add_meme("b.png", tags=["shared"])
        # mid1 换成新标签：only1 成为孤儿被清理，shared 仍被 mid2 使用
        self.db.set_meme_tags(mid1, ["other"])
        self.assertEqual(set(self.db.get_all_tags()), {"shared", "other"})
        # 删除 mid2：shared 成为孤儿被清理
        self.db.delete_meme(mid2)
        self.assertEqual(self.db.get_all_tags(), ["other"])

    def test_favorites(self):
        mid = self.db.add_meme("test.png")
        self.assertFalse(self.db.is_favorite(mid))
        self.db.toggle_favorite(mid)
        self.assertTrue(self.db.is_favorite(mid))
        self.db.toggle_favorite(mid)
        self.assertFalse(self.db.is_favorite(mid))

    def test_collections(self):
        mid = self.db.add_meme("test.png")
        cid = self.db.create_collection("my_collection")
        self.db.add_to_collection(mid, cid)

        results = self.db.search(collection_id=cid)
        self.assertEqual(len(results), 1)

        collections = self.db.get_collections()
        self.assertEqual(len(collections), 1)

    def test_collection_member_reorder(self):
        # 分组内拖拽排序：按 meme_collections.sort_order 生效
        mid1 = self.db.add_meme("a.png")
        mid2 = self.db.add_meme("b.png")
        mid3 = self.db.add_meme("c.png")
        cid = self.db.create_collection("group")
        for m in (mid1, mid2, mid3):
            self.db.add_to_collection(m, cid)

        self.db.reorder_collection_members(cid, [mid3, mid1, mid2])
        results = self.db.search(collection_id=cid)
        self.assertEqual([r["id"] for r in results], [mid3, mid1, mid2])

        # 子分组独立排序，不影响父分组
        sub = self.db.create_collection("sub", cid)
        self.db.add_to_collection(mid2, sub)
        self.db.add_to_collection(mid3, sub)
        self.db.reorder_collection_members(sub, [mid3, mid2])
        parent_results = self.db.search(collection_id=cid)
        self.assertEqual([r["id"] for r in parent_results], [mid3, mid1, mid2])
        sub_results = self.db.search(collection_id=sub)
        self.assertEqual([r["id"] for r in sub_results], [mid3, mid2])

    def test_global_reorder_independent_of_collection(self):
        # 全局拖拽排序不受分组排序影响
        mid1 = self.db.add_meme("a.png")
        mid2 = self.db.add_meme("b.png")
        cid = self.db.create_collection("group")
        self.db.add_to_collection(mid1, cid)
        self.db.add_to_collection(mid2, cid)
        self.db.reorder_collection_members(cid, [mid2, mid1])
        self.db.reorder_memes([mid1, mid2])
        results = self.db.search()
        self.assertEqual([r["id"] for r in results], [mid1, mid2])

    def test_apply_remote_metadata_rolls_back_collection_and_order(self):
        first = self.db.add_meme("first.png")
        second = self.db.add_meme("second.png")
        self.db.reorder_memes([first, second])

        with self.assertRaises(KeyError):
            self.db.apply_remote_metadata(
                {
                    "collections": [
                        {"name": "remote", "filenames": ["first.png"]},
                        {"filenames": []},
                    ],
                    "memes": [{"filename": "second.png"}],
                }
            )

        self.assertEqual(self.db.get_collections(), [])
        self.assertEqual([row["id"] for row in self.db.search()], [first, second])

    def test_hash_dedup(self):
        mid1 = self.db.add_meme("a.png", file_hash="hash1")
        mid2 = self.db.add_meme("b.png", file_hash="hash1")
        # 允许重复hash入库，但上层应用应去重
        self.assertIsNotNone(mid1)
        self.assertIsNotNone(mid2)

    def test_add_meme_tag_failure_rolls_back_meme(self):
        original = self.db._set_tags

        def fail_tags(conn, meme_id, tags):
            original(conn, meme_id, tags)
            raise sqlite3.OperationalError("tags disk full")

        with patch.object(self.db, "_set_tags", side_effect=fail_tags):
            with self.assertRaises(sqlite3.OperationalError):
                self.db.add_meme("partial.png", tags=["broken"])

        self.assertIsNone(self.db.get_by_filename("partial.png"))
        self.assertEqual(self.db.get_all_tags(), [])

    def test_add_meme_non_sql_failure_rolls_back_meme(self):
        def fail_tags(conn, meme_id, tags):
            conn.execute("INSERT INTO tags(name) VALUES ('partial')")
            raise RuntimeError("injected failure")

        with patch.object(self.db, "_set_tags", side_effect=fail_tags):
            with self.assertRaises(RuntimeError):
                self.db.add_meme("partial.png", tags=["broken"])

        self.assertIsNone(self.db.get_by_filename("partial.png"))
        self.assertEqual(self.db.get_all_tags(), [])
        self.assertFalse(self.db._get_conn().in_transaction)

    def test_init_db_raises_for_non_duplicate_migration_error(self):
        db_path = self.tmp_dir / "broken-migration.db"
        original_connect = sqlite3.connect

        class BrokenConnection:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, *args):
                if sql.startswith("ALTER TABLE"):
                    raise sqlite3.OperationalError("database disk image is malformed")
                return self.connection.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self.connection, name)

        with patch(
            "ohmymeme.adapters.sqlite.store.sqlite3.connect",
            side_effect=lambda *args, **kwargs: BrokenConnection(
                original_connect(*args, **kwargs)
            ),
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, "malformed"):
                MemeDB(db_path)

    def test_legacy_database_opens_with_wal_and_schema(self):
        legacy_path = self.tmp_dir / "legacy.db"
        legacy = sqlite3.connect(legacy_path)
        legacy.execute("""CREATE TABLE memes (
                id INTEGER PRIMARY KEY,
                filename TEXT NOT NULL,
                file_hash TEXT NOT NULL DEFAULT '',
                original_name TEXT NOT NULL DEFAULT '',
                width INTEGER DEFAULT 0,
                height INTEGER DEFAULT 0,
                file_size INTEGER DEFAULT 0,
                mime_type TEXT DEFAULT 'image/png',
                created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )""")
        legacy.execute("INSERT INTO memes (filename) VALUES ('legacy.png')")
        legacy.commit()
        legacy.close()

        from ohmymeme.adapters.sqlite.repository import SqliteMemeRepository

        candidate = SqliteMemeRepository(legacy_path)
        candidate.open(migrate=True)
        candidate.close()
        db = MemeDB(legacy_path)

        journal_mode = db._get_conn().execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(journal_mode, "wal")
        self.assertEqual(db.get_by_filename("legacy.png")["filename"], "legacy.png")

    def test_empty_search(self):
        results = self.db.search()
        self.assertEqual(len(results), 0)
        self.assertEqual(self.db.count(), 0)

    def _make_memes(self, orders, times=None):
        # 创建与 orders 等量的独立表情并直接设置排序值与更新时间，返回 id 列表
        conn = self.db._get_conn()
        ids = [
            self.db.add_meme(f"{chr(ord('A') + i)}.png") for i in range(len(orders))
        ]
        if times is None:
            times = [
                f"2026-01-{len(orders) - i:02d} 00:00:00" for i in range(len(orders))
            ]
        for mid, order, ts in zip(ids, orders, times):
            conn.execute(
                "UPDATE memes SET sort_order=?, updated_at=? WHERE id=?",
                (order, ts, mid),
            )
        conn.commit()
        return ids

    def _set_member_orders(self, cid, ids, orders):
        # 直接写入分组成员的排序值（测试基线，不经过待测方法）
        conn = self.db._get_conn()
        conn.executemany(
            "UPDATE meme_collections SET sort_order=? "
            "WHERE meme_id=? AND collection_id=?",
            ((order, mid, cid) for mid, order in zip(ids, orders)),
        )
        conn.commit()

    def _member_orders(self, cid):
        # 读取分组成员的 meme_id → sort_order 映射
        rows = self.db._get_conn().execute(
            "SELECT meme_id, sort_order FROM meme_collections WHERE collection_id=?",
            (cid,),
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def _global_orders(self):
        # 读取 memes 表的 id → sort_order 映射
        rows = self.db._get_conn().execute(
            "SELECT id, sort_order FROM memes"
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def test_reorder_memes_partial_permutation_preserves_slots(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        a, b, c, d, e, f = ids

        self.assertIsNone(self.db.reorder_memes([e, b, d]))

        order = [r["id"] for r in self.db.search(limit=6)]
        self.assertEqual(order, [a, e, c, b, d, f])
        self.assertEqual([r["id"] for r in self.db.get_all(limit=6)], order)
        self.assertEqual(order.index(a), 0)
        self.assertEqual(order.index(c), 2)
        self.assertEqual(order.index(f), 5)
        self.assertEqual(sorted(order.index(mid) for mid in (e, b, d)), [1, 3, 4])
        self.assertEqual(
            [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
        )

    def test_reorder_collection_members_partial_permutation_preserves_slots(self):
        ids = self._make_memes([0, 0, 0, 0, 0, 0])
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [10, 20, 30, 40, 50, 60])

        self.assertIsNone(self.db.reorder_collection_members(cid, [e, b, d]))

        order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
        self.assertEqual(order, [a, e, c, b, d, f])
        self.assertEqual(order.index(a), 0)
        self.assertEqual(order.index(c), 2)
        self.assertEqual(order.index(f), 5)
        self.assertEqual(sorted(order.index(mid) for mid in (e, b, d)), [1, 3, 4])
        member_orders = self._member_orders(cid)
        self.assertEqual(set(member_orders), set(ids))
        self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_reorder_memes_default_zero_orders_preserve_unrequested_items(self):
        ids = self._make_memes([0, 0, 0, 0, 0, 0])
        a, b, c, d, e, f = ids

        # 排序值全为 0：固定时间倒序使读取顺序为 [A..F]
        self.assertEqual([r["id"] for r in self.db.search(limit=6)], [a, b, c, d, e, f])

        self.db.reorder_memes([c, a, b])

        order = [r["id"] for r in self.db.search(limit=6)]
        self.assertEqual(order, [c, a, b, d, e, f])
        self.assertEqual(order[3:], [d, e, f])
        self.assertEqual(
            [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
        )

    def test_reorder_collection_members_default_zero_orders_preserve_unrequested_items(
        self,
    ):
        ids = self._make_memes([0, 0, 0, 0, 0, 0])
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)

        # 分组成员排序值全为 0：固定时间倒序使读取顺序为 [A..F]
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=cid, limit=6)],
            [a, b, c, d, e, f],
        )

        self.db.reorder_collection_members(cid, [c, a, b])

        order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
        self.assertEqual(order, [c, a, b, d, e, f])
        self.assertEqual(order[3:], [d, e, f])
        member_orders = self._member_orders(cid)
        self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_reorder_memes_page_two_preserves_page_one(self):
        conn = self.db._get_conn()
        ids = [self.db.add_meme(f"{i}.png") for i in range(205)]
        conn.executemany(
            "UPDATE memes SET sort_order=? WHERE id=?",
            ((i, mid) for i, mid in enumerate(ids)),
        )
        conn.commit()

        self.db.reorder_memes(list(reversed(ids[200:])))

        results = self.db.search(limit=205)
        order = [r["id"] for r in results]
        self.assertEqual(order[:200], ids[:200])
        self.assertEqual(order[200:], list(reversed(ids[200:])))
        # 按最终排序顺序核验连续编号：末五项反转后沿该顺序编号恰为 0..204
        self.assertEqual([r["sort_order"] for r in results], list(range(205)))

    def test_reorder_collection_members_page_two_preserves_page_one(self):
        conn = self.db._get_conn()
        ids = [self.db.add_meme(f"{i}.png") for i in range(205)]
        cid = self.db.create_collection("group")
        conn.executemany(
            "INSERT INTO meme_collections (meme_id, collection_id, sort_order) "
            "VALUES (?, ?, ?)",
            ((mid, cid, i) for i, mid in enumerate(ids)),
        )
        conn.commit()

        self.db.reorder_collection_members(cid, list(reversed(ids[200:])))

        order = [r["id"] for r in self.db.search(collection_id=cid, limit=205)]
        self.assertEqual(order[:200], ids[:200])
        self.assertEqual(order[200:], list(reversed(ids[200:])))
        member_orders = self._member_orders(cid)
        self.assertEqual(len(member_orders), 205)
        self.assertEqual(sorted(member_orders.values()), list(range(205)))

    def test_reorder_memes_full_list_is_backward_compatible(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        a, b, c, d, e, f = ids
        requested = [f, a, e, b, d, c]

        self.db.reorder_memes(requested)

        self.assertEqual([r["id"] for r in self.db.search(limit=6)], requested)
        self.assertEqual(
            [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
        )

    def test_reorder_collection_members_full_list_is_backward_compatible(self):
        ids = self._make_memes([0, 0, 0, 0, 0, 0])
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [10, 20, 30, 40, 50, 60])
        requested = [f, a, e, b, d, c]

        self.db.reorder_collection_members(cid, requested)

        order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
        self.assertEqual(order, requested)
        member_orders = self._member_orders(cid)
        self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_reorder_empty_and_invalid_ids_are_noop(self):
        ids = self._make_memes([5, 5, 40, 40, 40, 900])
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [3, 3, 7, 7, 900, 900])
        conn = self.db._get_conn()
        global_rows = [
            tuple(r)
            for r in conn.execute(
                "SELECT id, sort_order FROM memes ORDER BY id"
            ).fetchall()
        ]
        member_rows = [
            tuple(r)
            for r in conn.execute(
                "SELECT meme_id, sort_order FROM meme_collections "
                "WHERE collection_id=? ORDER BY meme_id",
                (cid,),
            ).fetchall()
        ]
        global_order = [r["id"] for r in self.db.search(limit=6)]
        member_order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]

        self.assertIsNone(self.db.reorder_memes([]))
        self.assertIsNone(self.db.reorder_memes([999999]))
        self.assertIsNone(self.db.reorder_collection_members(cid, []))
        self.assertIsNone(self.db.reorder_collection_members(cid, [999999]))

        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT id, sort_order FROM memes ORDER BY id"
                ).fetchall()
            ],
            global_rows,
        )
        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT meme_id, sort_order FROM meme_collections "
                    "WHERE collection_id=? ORDER BY meme_id",
                    (cid,),
                ).fetchall()
            ],
            member_rows,
        )
        self.assertEqual([r["id"] for r in self.db.search(limit=6)], global_order)
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=cid, limit=6)],
            member_order,
        )
        self.assertFalse(conn.in_transaction)

    def test_reorder_duplicate_and_missing_ids_use_first_occurrence(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [10, 20, 30, 40, 50, 60])
        expected = [a, e, c, b, d, f]

        with self.subTest(scope="global"):
            self.db.reorder_memes([e, 999999, b, e, d, b])
            self.assertEqual([r["id"] for r in self.db.search(limit=6)], expected)
            self.assertEqual(
                [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
            )

        with self.subTest(scope="collection"):
            self.db.reorder_collection_members(cid, [e, 999999, b, e, d, b])
            order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
            self.assertEqual(order, expected)
            member_orders = self._member_orders(cid)
            self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_reorder_single_id_normalizes_entire_scope(self):
        ids = self._make_memes([5, 5, 40, 40, 40, 900])
        c = ids[2]
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [3, 3, 7, 7, 900, 900])

        with self.subTest(scope="global"):
            before = [r["id"] for r in self.db.search(limit=6)]
            self.assertIsNone(self.db.reorder_memes([c]))
            self.assertEqual([r["id"] for r in self.db.search(limit=6)], before)
            self.assertEqual(
                [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
            )

        with self.subTest(scope="collection"):
            before = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
            self.assertIsNone(self.db.reorder_collection_members(cid, [c]))
            order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
            self.assertEqual(order, before)
            member_orders = self._member_orders(cid)
            self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_reorder_missing_or_empty_collection_is_noop(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        empty = self.db.create_collection("empty")
        conn = self.db._get_conn()
        global_before = self._global_orders()
        associations_before = [
            tuple(r)
            for r in conn.execute(
                "SELECT meme_id, collection_id, sort_order FROM meme_collections"
            ).fetchall()
        ]

        self.assertIsNone(self.db.reorder_collection_members(empty, ids[:2]))
        self.assertIsNone(self.db.reorder_collection_members(424242, ids[2:]))

        self.assertEqual(self._member_orders(empty), {})
        self.assertEqual(self._global_orders(), global_before)
        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT meme_id, collection_id, sort_order FROM meme_collections"
                ).fetchall()
            ],
            associations_before,
        )
        self.assertFalse(conn.in_transaction)

    def test_reorder_collection_members_ignores_nonmembers_and_child_members(self):
        ids = self._make_memes([0, 0, 0, 0, 0, 0])
        a, b, c, d, e, _ = ids
        target = self.db.create_collection("target")
        child = self.db.create_collection("child", parent_id=target)
        other = self.db.create_collection("other")
        self.db.add_to_collection(a, target)
        self.db.add_to_collection(b, target)
        self.db.add_to_collection(d, target)
        self.db.add_to_collection(c, child)
        self.db.add_to_collection(e, other)
        self._set_member_orders(child, [c], [7])
        self._set_member_orders(other, [e], [9])

        self.db.reorder_collection_members(target, [d, c, e, a])

        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=target, limit=3)],
            [d, b, a],
        )
        self.assertEqual(self._member_orders(target), {d: 0, b: 1, a: 2})
        self.assertEqual(self._member_orders(child), {c: 7})
        self.assertEqual(self._member_orders(other), {e: 9})

    def test_reorder_scopes_do_not_modify_each_other(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        a, b, c, d, e, f = ids
        parent = self.db.create_collection("parent")
        child = self.db.create_collection("child", parent_id=parent)
        for mid in ids:
            self.db.add_to_collection(mid, parent)
            self.db.add_to_collection(mid, child)
        self._set_member_orders(parent, ids, [10, 20, 30, 40, 50, 60])
        self._set_member_orders(child, ids, [60, 50, 40, 30, 20, 10])
        parent_before = self._member_orders(parent)
        child_before = self._member_orders(child)

        self.db.reorder_memes([f, a])

        # 全局置换不改任何成员编号
        self.assertEqual(self._member_orders(parent), parent_before)
        self.assertEqual(self._member_orders(child), child_before)
        self.assertEqual([r["id"] for r in self.db.search(limit=6)], [f, b, c, d, e, a])

        global_before = self._global_orders()
        self.db.reorder_collection_members(parent, [f, a])

        # 目标分组置换不改全局或其他分组编号
        self.assertEqual(self._global_orders(), global_before)
        self.assertEqual(self._member_orders(child), child_before)
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=parent, limit=6)],
            [f, b, c, d, e, a],
        )

    def test_reorder_queries_use_timestamp_then_id_tiebreakers(self):
        ids = self._make_memes(
            [0, 0, 0, 0],
            times=[
                "2026-01-01 00:00:00",
                "2026-01-01 00:00:00",
                "2026-01-02 00:00:00",
                "2026-01-02 00:00:00",
            ],
        )
        a, b, c, d = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        expected = [c, d, a, b]

        self.assertEqual([r["id"] for r in self.db.search(limit=4)], expected)
        self.assertEqual([r["id"] for r in self.db.get_all(limit=4)], expected)
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=cid, limit=4)], expected
        )

        self.db.reorder_memes([b, d])

        result = [r["id"] for r in self.db.search(limit=4)]
        self.assertEqual(result, [c, b, a, d])
        self.assertEqual(result.index(c), 0)
        self.assertEqual(result.index(a), 2)

        # 分组路径同样以更新时间倒序、再按 id 升序作为回退键
        self.db.reorder_collection_members(cid, [b, d])

        member_result = [r["id"] for r in self.db.search(collection_id=cid, limit=4)]
        self.assertEqual(member_result, [c, b, a, d])
        self.assertEqual(member_result.index(c), 0)
        self.assertEqual(member_result.index(a), 2)

    def test_reorder_identical_sort_keys_use_id_ascending(self):
        ids = self._make_memes([0, 0, 0, 0, 0, 0], times=["2026-01-01 00:00:00"] * 6)
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)

        # 排序值与更新时间完全相同：按 id 升序形成基线
        self.assertEqual([r["id"] for r in self.db.search(limit=6)], ids)
        self.assertEqual([r["id"] for r in self.db.get_all(limit=6)], ids)
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=cid, limit=6)], ids
        )

        expected = [a, e, c, b, d, f]
        self.db.reorder_memes([e, b, d])
        self.assertEqual([r["id"] for r in self.db.search(limit=6)], expected)
        self.db.reorder_collection_members(cid, [e, b, d])
        self.assertEqual(
            [r["id"] for r in self.db.search(collection_id=cid, limit=6)], expected
        )

    def test_reorder_is_idempotent_and_preserves_timestamps(self):
        conn = self.db._get_conn()
        ids = [self.db.add_meme(f"{chr(ord('A') + i)}.png") for i in range(6)]
        for mid, order in zip(ids, (5, 5, 40, 40, 40, 900)):
            conn.execute(
                "UPDATE memes SET sort_order=?, created_at=?, updated_at=? WHERE id=?",
                (order, "2026-01-01 00:00:00", "2026-01-02 00:00:00", mid),
            )
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [5, 5, 40, 40, 40, 900])
        timestamps = [
            tuple(r)
            for r in conn.execute(
                "SELECT id, created_at, updated_at FROM memes ORDER BY id"
            ).fetchall()
        ]
        request = [ids[4], ids[1], ids[3]]  # [E, B, D]

        self.db.reorder_memes(request)
        first = self._global_orders()
        self.db.reorder_memes(request)
        self.assertEqual(self._global_orders(), first)

        self.db.reorder_collection_members(cid, request)
        first_members = self._member_orders(cid)
        self.db.reorder_collection_members(cid, request)
        self.assertEqual(self._member_orders(cid), first_members)

        self.assertEqual(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT id, created_at, updated_at FROM memes ORDER BY id"
                ).fetchall()
            ],
            timestamps,
        )

    def test_reorder_memes_includes_hidden_carrier_rows(self):
        conn = self.db._get_conn()
        a = self.db.add_meme("A.png")
        h = self.db.add_meme("H.png", stego_of_hash="carrier-hash")
        b = self.db.add_meme("B.png")
        c = self.db.add_meme("C.png")
        for mid, order in zip((a, h, b, c), (10, 20, 30, 40)):
            conn.execute(
                "UPDATE memes SET sort_order=?, updated_at=? WHERE id=?",
                (order, "2026-01-01 00:00:00", mid),
            )
        conn.commit()

        self.assertEqual([r["id"] for r in self.db.get_all(limit=4)], [a, h, b, c])

        self.db.reorder_memes([c, a])

        order = [r["id"] for r in self.db.get_all(limit=4)]
        self.assertEqual(order, [c, h, b, a])
        self.assertEqual(order.index(h), 1)
        self.assertEqual(
            [r["sort_order"] for r in self.db.get_all(limit=4)], list(range(4))
        )
        self.assertEqual([r["id"] for r in self.db.search(limit=4)], [c, b, a])

    def test_reorder_update_failure_rolls_back_entire_scope(self):
        class FailingConnection:
            def __init__(self, connection):
                self.connection = connection

            def executemany(self, sql, parameters):
                params = iter(parameters)
                self.connection.execute(sql, next(params))
                raise sqlite3.OperationalError("simulated update failure")

            def __getattr__(self, name):
                return getattr(self.connection, name)

        ids = self._make_memes([5, 5, 40, 40, 40, 900])
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [3, 3, 7, 7, 900, 900])
        conn = self.db._get_conn()
        global_before = [
            tuple(r)
            for r in conn.execute(
                "SELECT id, sort_order FROM memes ORDER BY id"
            ).fetchall()
        ]
        member_before = [
            tuple(r)
            for r in conn.execute(
                "SELECT meme_id, sort_order FROM meme_collections "
                "WHERE collection_id=? ORDER BY meme_id",
                (cid,),
            ).fetchall()
        ]

        with self.subTest(scope="global"):
            proxy = FailingConnection(conn)
            with patch.object(self.db, "_get_conn", return_value=proxy):
                with self.assertRaisesRegex(
                    sqlite3.OperationalError, "simulated update failure"
                ):
                    self.db.reorder_memes([ids[2], ids[0], ids[1]])

            self.assertFalse(conn.in_transaction)
            self.assertEqual(
                [
                    tuple(r)
                    for r in conn.execute(
                        "SELECT id, sort_order FROM memes ORDER BY id"
                    ).fetchall()
                ],
                global_before,
            )
            other = sqlite3.connect(self.db_path)
            try:
                other_rows = other.execute(
                    "SELECT id, sort_order FROM memes ORDER BY id"
                ).fetchall()
            finally:
                other.close()
            self.assertEqual(other_rows, global_before)

            self.db.reorder_memes([ids[2], ids[0], ids[1]])
            self.assertEqual(
                [r["id"] for r in self.db.search(limit=6)],
                [ids[2], ids[0], ids[1], ids[3], ids[4], ids[5]],
            )

        with self.subTest(scope="collection"):
            proxy = FailingConnection(conn)
            with patch.object(self.db, "_get_conn", return_value=proxy):
                with self.assertRaisesRegex(
                    sqlite3.OperationalError, "simulated update failure"
                ):
                    self.db.reorder_collection_members(cid, [ids[2], ids[0], ids[1]])

            self.assertFalse(conn.in_transaction)
            self.assertEqual(
                [
                    tuple(r)
                    for r in conn.execute(
                        "SELECT meme_id, sort_order FROM meme_collections "
                        "WHERE collection_id=? ORDER BY meme_id",
                        (cid,),
                    ).fetchall()
                ],
                member_before,
            )
            other = sqlite3.connect(self.db_path)
            try:
                other_rows = other.execute(
                    "SELECT meme_id, sort_order FROM meme_collections "
                    "WHERE collection_id=? ORDER BY meme_id",
                    (cid,),
                ).fetchall()
            finally:
                other.close()
            self.assertEqual(other_rows, member_before)

            self.db.reorder_collection_members(cid, [ids[2], ids[0], ids[1]])
            self.assertEqual(
                [r["id"] for r in self.db.search(collection_id=cid, limit=6)],
                [ids[2], ids[0], ids[1], ids[3], ids[4], ids[5]],
            )

    def test_reorder_reads_and_writes_inside_lock_and_transaction(self):
        class RecordingConnection:
            def __init__(self, connection, lock, events):
                self.connection = connection
                self.lock = lock
                self.events = events

            def execute(self, sql, *args):
                self.events.append(
                    (sql.split()[0], self.lock.locked(), self.connection.in_transaction)
                )
                return self.connection.execute(sql, *args)

            def executemany(self, sql, parameters):
                self.events.append(
                    (
                        "executemany",
                        self.lock.locked(),
                        self.connection.in_transaction,
                    )
                )
                return self.connection.executemany(sql, parameters)

            def commit(self):
                self.events.append(
                    ("commit", self.lock.locked(), self.connection.in_transaction)
                )
                return self.connection.commit()

            def __getattr__(self, name):
                return getattr(self.connection, name)

        def assert_locked_transaction(events):
            self.assertEqual(
                [kind for kind, _, _ in events],
                ["BEGIN", "SELECT", "executemany", "commit"],
            )
            for kind, locked, in_transaction in events:
                self.assertTrue(locked)
                if kind != "BEGIN":
                    self.assertTrue(in_transaction)

        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [10, 20, 30, 40, 50, 60])
        conn = self.db._get_conn()
        lock = self.db._lock

        global_events = []
        proxy = RecordingConnection(conn, lock, global_events)
        with patch.object(self.db, "_get_conn", return_value=proxy):
            self.db.reorder_memes([ids[2], ids[0], ids[1]])
        assert_locked_transaction(global_events)
        self.assertFalse(conn.in_transaction)
        self.assertFalse(lock.locked())

        member_events = []
        proxy = RecordingConnection(conn, lock, member_events)
        with patch.object(self.db, "_get_conn", return_value=proxy):
            self.db.reorder_collection_members(cid, [ids[2], ids[0], ids[1]])
        assert_locked_transaction(member_events)
        self.assertFalse(conn.in_transaction)
        self.assertFalse(lock.locked())

    def test_reorder_concurrent_disjoint_subsets_are_serialized(self):
        ids = self._make_memes([10, 20, 30, 40, 50, 60])
        a, b, c, d, e, f = ids
        cid = self.db.create_collection("group")
        for mid in ids:
            self.db.add_to_collection(mid, cid)
        self._set_member_orders(cid, ids, [10, 20, 30, 40, 50, 60])

        def run_concurrent(call):
            barrier = threading.Barrier(2)
            errors = []

            def worker(mid_list):
                try:
                    barrier.wait(timeout=5)
                    call(mid_list)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    self.db.close()

            threads = [
                threading.Thread(target=worker, args=([c, a],)),
                threading.Thread(target=worker, args=([f, d],)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            return errors

        with self.subTest(scope="global"):
            self.assertEqual(run_concurrent(self.db.reorder_memes), [])
            order = [r["id"] for r in self.db.search(limit=6)]
            self.assertEqual(order, [c, b, a, f, e, d])
            self.assertEqual(len(set(order)), 6)
            self.assertEqual(
                [r["sort_order"] for r in self.db.get_all(limit=6)], list(range(6))
            )

        with self.subTest(scope="collection"):
            self.assertEqual(
                run_concurrent(lambda m: self.db.reorder_collection_members(cid, m)),
                [],
            )
            order = [r["id"] for r in self.db.search(collection_id=cid, limit=6)]
            self.assertEqual(order, [c, b, a, f, e, d])
            member_orders = self._member_orders(cid)
            self.assertEqual([member_orders[mid] for mid in order], list(range(6)))

    def test_rel_path_migrates_legacy_database_idempotently(self):
        legacy_path = self.tmp_dir / "legacy-rel-path.db"
        legacy = sqlite3.connect(legacy_path)
        legacy.execute("""CREATE TABLE memes (
                id INTEGER PRIMARY KEY,
                filename TEXT NOT NULL,
                file_hash TEXT NOT NULL DEFAULT '',
                original_name TEXT NOT NULL DEFAULT '',
                width INTEGER DEFAULT 0,
                height INTEGER DEFAULT 0,
                file_size INTEGER DEFAULT 0,
                mime_type TEXT DEFAULT 'image/png',
                created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )""")
        legacy.execute("INSERT INTO memes (filename) VALUES ('legacy.png')")
        legacy.commit()
        legacy.close()

        from ohmymeme.adapters.sqlite.repository import SqliteMemeRepository

        candidate = SqliteMemeRepository(legacy_path)
        candidate.open(migrate=True)
        candidate.close()
        db = MemeDB(legacy_path)
        try:
            columns = {
                row[1]
                for row in db._get_conn().execute("PRAGMA table_info(memes)").fetchall()
            }
            self.assertIn("rel_path", columns)
            self.assertEqual(db.get_by_filename("legacy.png")["rel_path"], "")
        finally:
            db.close()

        reopened = MemeDB(legacy_path)
        try:
            self.assertEqual(reopened.get_by_filename("legacy.png")["rel_path"], "")
        finally:
            reopened.close()

    def test_restore_required_columns_match_migrated_memes_schema(self):
        from ohmymeme.adapters.sqlite.schema import FINAL_COLUMNS
        from ohmymeme.adapters.sqlite.store import _RESTORE_REQUIRED_COLUMNS

        self.assertEqual(
            _RESTORE_REQUIRED_COLUMNS["memes"], set(FINAL_COLUMNS["memes"])
        )

    def test_add_meme_records_rel_path_and_scoped_lookup(self):
        first = self.db.add_meme("same.png", file_hash="h1", rel_path="a")
        second = self.db.add_meme("same.png", file_hash="h2", rel_path="b")

        self.assertEqual(self.db.get_by_id(first)["rel_path"], "a")
        self.assertEqual(self.db.get_by_id(second)["rel_path"], "b")
        self.assertEqual(self.db.get_by_filename("same.png", "a")["id"], first)
        self.assertEqual(self.db.get_by_filename("same.png", "b")["id"], second)
        self.assertIsNone(self.db.get_by_filename("same.png", ""))
        rows = {row["id"]: row["rel_path"] for row in self.db.search(limit=10)}
        self.assertEqual(rows, {first: "a", second: "b"})

    def test_backup_restore_roundtrip_migrates_candidate(self):
        # 候选库预迁移与恢复后迁移必须走真实迁移入口（回归 _migrate 缺失崩溃）
        mid = self.db.add_meme("roundtrip.png", file_hash="hash-rt", rel_path="folder")
        backup_path = self.tmp_dir / "backup.db"
        self.db.backup_to(str(backup_path))
        target = MemeDB(self.tmp_dir / "target.db")
        try:
            target.prepare_restore_source(str(backup_path))
            target.restore_from(str(backup_path))
            row = target.get_by_filename("roundtrip.png")
            self.assertEqual(row["id"], mid)
            self.assertEqual(row["rel_path"], "folder")
        finally:
            target.close()


class TestAssetPathSafety(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_is_safe_dir_accepts_root_and_nested_segments(self):
        for value in (
            "",
            "a",
            "a/b",
            "分组/子组",
            "x" * 64,
            "a" * 64 + "/" + "b" * 64,
        ):
            self.assertTrue(is_safe_dir(value), value)

    def test_is_safe_dir_rejects_traversal_and_illegal_shapes(self):
        for value in (
            "/abs",
            "/",
            "a/",
            "a//b",
            ".",
            "..",
            "../a",
            "a/../b",
            ".hidden",
            "a/.hidden",
            "a/b\\c",
            "a\\b",
            "C:",
            "C:/x",
            "a:b",
            "x" * 65,
            "a" * 64 + "/" + "b" * 65,
            "a" * 130 + "/" + "b" * 130,
            "bad\nname",
            "bad\x7fname",
            123,
            None,
        ):
            self.assertFalse(is_safe_dir(value), repr(value))

    def test_resolve_and_locate_use_cache_root_and_rel_path(self):
        assets = AssetPaths(self.tmp_dir / "data", self.tmp_dir / "cache")
        cache_dir = self.tmp_dir / "cache"

        self.assertEqual(assets.resolve("x.png"), cache_dir / "x.png")
        self.assertEqual(
            assets.resolve("x.png", "a/b"), cache_dir / "a" / "b" / "x.png"
        )
        self.assertIsNone(assets.resolve("../x.png"))
        self.assertIsNone(assets.resolve("x.png", "../a"))
        self.assertIsNone(assets.resolve("x.png", "a/../b"))
        self.assertIsNone(assets.resolve("x.png", "/abs"))

        nested = cache_dir / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "y.png").write_bytes(b"img")
        self.assertEqual(assets.locate("y.png", "a/b"), nested / "y.png")
        self.assertEqual(assets.locate("y.png"), nested / "y.png")
        self.assertIsNone(assets.locate("missing.png"))


class TestHotkeyWatchdog(unittest.TestCase):
    """GlobalHotkey 键盘监听线程守护：自动重注册逻辑（mock keyboard 模块）"""

    def _fake_keyboard_module(self, should_raise=False, hook_raises=False):
        class FakeModule(object):
            add_raises = False
            hook_raises = False
            add_calls = 0
            remove_calls = 0

            @classmethod
            def add_hotkey(cls, *a, **kw):
                cls.add_calls += 1
                if cls.add_raises:
                    raise RuntimeError("inject-fail")

            @classmethod
            def remove_hotkey(cls, *a, **kw):
                cls.remove_calls += 1

            @classmethod
            def hook(cls, *a, **kw):
                if cls.hook_raises:
                    raise RuntimeError("hook-fail")

            @classmethod
            def unhook(cls, *a, **kw):
                pass

        FakeModule.add_raises = should_raise
        FakeModule.hook_raises = hook_raises
        return FakeModule

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_file_logger_disabled_under_pytest(self):
        """pytest 下禁用热键文件日志，测试夹具错误不得写入真实 hotkey.log。"""
        from ohmymeme.adapters.platform import hotkey

        self.assertIs(hotkey.GlobalHotkey()._get_file_logger(), hotkey.logger)

    def _fresh_hotkey(self):
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        hk = GlobalHotkey()
        self.addCleanup(self._unregister_fake_hotkey, hk)
        hk._hotkey = "Ctrl+Alt+N"
        hk._safe_callback = lambda: None
        hk._backend = "keyboard"
        hk._watchdog_stop = threading.Event()
        hk._hook_last_seen = 0.0
        hk._hook_observer = lambda event: None  # 模拟观察者已注册
        return hk

    def _unregister_fake_hotkey(self, hotkey):
        # 隔离测试对象的清理，避免真实键盘后端和迟到的析构注销。
        with mock.patch.dict("sys.modules", {"keyboard": self._fake_keyboard_module()}):
            hotkey.unregister()
            hotkey._backend = None

    def test_hook_health_check_uses_passive_system_input(self):
        from ohmymeme.adapters.platform import hotkey

        hk = self._fresh_hotkey()
        with mock.patch.object(hotkey, "_get_last_input_tick", return_value=10) as tick:
            self.assertFalse(hk._hook_health_check(now=100.0))
            self.assertFalse(hk._hook_health_check(now=200.0))
            self.assertIsNone(hk._input_pending_at)

            tick.return_value = 11
            self.assertFalse(hk._hook_health_check(now=205.0))
            self.assertEqual(hk._input_pending_at, 205.0)

            hk._hook_last_seen = 205.5
            self.assertFalse(hk._hook_health_check(now=210.0))
            self.assertIsNone(hk._input_pending_at)

            tick.return_value = 12
            self.assertFalse(hk._hook_health_check(now=240.0))
            self.assertFalse(hk._hook_health_check(now=250.0))
            self.assertTrue(hk._hook_health_check(now=255.0))
            self.assertIsNone(hk._input_pending_at)
            self.assertFalse(hk._hook_health_check(now=260.0))

    @mock.patch("sys.platform", "win32")
    def test_keyboard_observes_f15_without_suppression(self):
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        keyboard = mock.Mock()
        hk = GlobalHotkey()
        with mock.patch.dict("sys.modules", {"keyboard": keyboard}):
            self.assertTrue(hk.register("Ctrl+Alt+N", lambda: None))
            observer = hk._hook_observer
            keyboard.hook.assert_called_once_with(observer, suppress=False)
            hk._input_pending_at = 100.0
            with mock.patch("time.monotonic", return_value=101.0):
                observer(mock.Mock(name="f15", scan_code=-126))
            self.assertEqual(hk._hook_last_seen, 101.0)
            hk.unregister()
            keyboard.unhook.assert_called_once_with(observer)

    def test_hook_health_check_clears_pending_without_system_input_sample(self):
        from ohmymeme.adapters.platform import hotkey

        hk = self._fresh_hotkey()
        hk._input_pending_at = 100.0
        with mock.patch.object(hotkey, "_get_last_input_tick", return_value=None):
            self.assertFalse(hk._hook_health_check(now=120.0))
        self.assertIsNone(hk._input_pending_at)

    def test_restart_keyboard_listener_reinstalls_hook(self):
        """钩子失效重启：结束旧线程→重装钩子→重挂热键；成功后清 pending。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def is_alive(self):
                return False

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread()
            started = False

            def start_if_necessary(self):
                self.started = True

        hk = self._fresh_hotkey()
        hk._reregister_pending = True  # 此前一次重启失败遗留
        hk._kill_listening_thread = lambda listener: None

        listener = FakeListener()
        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._restart_keyboard_listener(listener)

        self.assertTrue(ok)
        self.assertFalse(hk._reregister_pending)
        self.assertEqual(fake_mod.remove_calls, 1)
        self.assertTrue(listener.started)
        self.assertEqual(fake_mod.add_calls, 1)

    def test_kill_listening_thread_posts_only_to_native_thread(self):
        import ctypes

        hk = self._fresh_hotkey()
        listener = mock.Mock()
        thread = listener.listening_thread
        thread.native_id = 123
        thread.is_alive.side_effect = [True, False]
        with mock.patch.object(ctypes, "windll", create=True) as windll:
            hk._kill_listening_thread(listener)
            windll.user32.PostThreadMessageW.assert_called_once_with(123, 0, 0, 0)
        thread.join.assert_called_once_with(timeout=3)

    def test_restart_keyboard_listener_keeps_healthy_processing_thread(self):
        """处理线程健康时仅替换监听线程，不产生重复的事件消费者。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def __init__(self, alive):
                self._alive = alive

            def is_alive(self):
                return self._alive

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread(False)  # kill 之后的残留状态
            processing_thread = FakeThread(True)
            started = False
            listened = False

            def start_if_necessary(self):
                self.started = True

            def listen(self):
                self.listened = True

        hk = self._fresh_hotkey()
        hk._kill_listening_thread = lambda listener: None
        original_pt = FakeListener.processing_thread

        listener = FakeListener()
        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._restart_keyboard_listener(listener)
            if listener.listening_thread is not None:
                listener.listening_thread.join(timeout=2)

        self.assertTrue(ok)
        self.assertFalse(listener.started)  # 未走 start_if_necessary
        self.assertTrue(listener.listening)
        self.assertTrue(listener.listened)  # 新监听线程已启动
        # 原处理线程对象被保留（未新建重复消费者）
        self.assertIs(listener.processing_thread, original_pt)
        self.assertEqual(fake_mod.add_calls, 1)

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    @mock.patch("sys.platform", "win32")
    def test_try_keyboard_hook_failure_degrades_gracefully(self):
        """hook 观察者注册失败：保留 keyboard 后端仅降级心跳，不回落 pynput
        造成双后端重复触发。"""
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module(hook_raises=True)
        hk = GlobalHotkey()
        try:
            with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
                ok = hk._try_keyboard("Ctrl+Alt+N", lambda: None)

            self.assertTrue(ok)
            self.assertEqual(hk._backend, "keyboard")
            self.assertIsNone(hk._hook_observer)
            self.assertEqual(fake_mod.add_calls, 1)
        finally:
            hk.unregister()

    def test_hook_health_check_disabled_without_observer(self):
        from ohmymeme.adapters.platform import hotkey

        hk = self._fresh_hotkey()
        hk._hook_observer = None
        with mock.patch.object(hotkey, "_get_last_input_tick") as tick:
            self.assertFalse(hk._hook_health_check(now=1000.0))
            tick.assert_not_called()

    def test_reregister_listening_only_death_starts_listen_thread(self):
        """仅监听线程死亡：保留处理线程，单独启动新监听线程（不重建存活线程）。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def __init__(self, alive):
                self._alive = alive

            def is_alive(self):
                return self._alive

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread(False)  # 仅监听线程死亡
            processing_thread = FakeThread(True)  # 处理线程存活
            restarted = False
            listened = False

            def start_if_necessary(self):
                self.restarted = True

            def listen(self):
                self.listened = True

        hk = self._fresh_hotkey()
        original_pt = FakeListener.processing_thread

        listener = FakeListener()
        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._reregister_keyboard(listener)
            listener.listening_thread.join(timeout=2)

        self.assertTrue(ok)
        self.assertFalse(listener.restarted)  # 未全量重启
        self.assertTrue(listener.listened)  # 单独启动了新监听线程
        self.assertIs(listener.processing_thread, original_pt)  # 处理线程保留
        self.assertEqual(fake_mod.add_calls, 1)

    def test_reregister_processing_only_death_starts_process_thread(self):
        """仅处理线程死亡：保留监听线程（钩子仍在），单独启动新处理线程。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def __init__(self, alive):
                self._alive = alive

            def is_alive(self):
                return self._alive

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread(True)  # 监听线程存活（钩子仍在）
            processing_thread = FakeThread(False)  # 仅处理线程死亡
            restarted = False
            processed = False

            def start_if_necessary(self):
                self.restarted = True

            def process(self):
                self.processed = True

        hk = self._fresh_hotkey()
        original_lt = FakeListener.listening_thread

        listener = FakeListener()
        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._reregister_keyboard(listener)
            listener.processing_thread.join(timeout=2)

        self.assertTrue(ok)
        self.assertFalse(listener.restarted)  # 未全量重启（避免双钩子）
        self.assertTrue(listener.processed)  # 单独启动了新处理线程
        self.assertIs(listener.listening_thread, original_lt)  # 监听线程未重建
        self.assertEqual(fake_mod.add_calls, 1)

    def test_watchdog_tick_retries_pending_reregistration(self):
        """add_hotkey 失败置 pending 后，看门狗轮询必须重试（否则热键永久失效）。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def is_alive(self):
                return True

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread()  # 线程已补齐：pending 场景的常态
            processing_thread = FakeThread()

        hk = self._fresh_hotkey()
        hk._reregister_pending = True  # 上轮 add_hotkey 失败遗留

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            hk._watchdog_tick(FakeListener(), hk._watchdog_gen)

        self.assertFalse(hk._reregister_pending)  # 重试成功
        self.assertEqual(fake_mod.add_calls, 1)

    @mock.patch("ohmymeme.adapters.platform.hotkey._get_last_input_tick", return_value=10)
    def test_watchdog_tick_healthy_state_is_noop(self, _input_tick):
        """线程存活、无 pending、观察者存活时单轮检查不做任何动作。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0

        class FakeThread(object):
            def is_alive(self):
                return True

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread()
            processing_thread = FakeThread()

        hk = self._fresh_hotkey()
        hk._reregister_pending = False
        hk._hook_last_seen = time.monotonic()
        hk._restart_keyboard_listener = mock.Mock()

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            hk._watchdog_tick(FakeListener(), hk._watchdog_gen)

        self.assertEqual(fake_mod.add_calls, 0)
        hk._restart_keyboard_listener.assert_not_called()

    def test_restart_keyboard_listener_failure_sets_pending(self):
        """旧监听线程无法退出时中止重启（避免双钩子），置 pending 待下轮重试。"""
        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeThread(object):
            def is_alive(self):
                return True

        class FakeListener(object):
            listening = True
            listening_thread = FakeThread()

            def start_if_necessary(self):
                raise AssertionError("不应重装钩子")

        hk = self._fresh_hotkey()

        def refuse(listener):
            raise RuntimeError("旧监听线程未能退出")

        hk._kill_listening_thread = refuse

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._restart_keyboard_listener(FakeListener())

        self.assertFalse(ok)
        self.assertTrue(hk._reregister_pending)
        self.assertEqual(fake_mod.add_calls, 0)

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_reregister_restarts_listener_and_reattaches(self):
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeListener(object):
            listening = True
            start_calls = 0

            def start_if_necessary(self):
                self.start_calls += 1

        listener = FakeListener()

        hk = GlobalHotkey()
        hk._hotkey = "Ctrl+Alt+N"
        hk._safe_callback = lambda: None
        hk._backend = "keyboard"
        hk._watchdog_stop = threading.Event()  # 模拟守护已启动

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._reregister_keyboard(listener)

        self.assertTrue(ok)
        self.assertFalse(hk._reregister_pending)
        self.assertEqual(fake_mod.remove_calls, 1)
        self.assertEqual(listener.start_calls, 1)
        self.assertFalse(listener.listening)
        self.assertEqual(fake_mod.add_calls, 1)

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_reregister_add_failure_sets_pending_and_not_success(self):
        """重注册 add_hotkey 失败：返回 False、置 pending，绝不记录成功/停止重试。"""
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module(should_raise=True)
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeListener(object):
            listening = True
            start_calls = 0

            def start_if_necessary(self):
                self.start_calls += 1

        hk = GlobalHotkey()
        hk._hotkey = "Ctrl+Alt+N"
        hk._safe_callback = lambda: None
        hk._backend = "keyboard"
        hk._watchdog_stop = threading.Event()

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            ok = hk._reregister_keyboard(FakeListener())

        self.assertFalse(ok)
        self.assertTrue(hk._reregister_pending)  # 守护下轮会继续重试

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_reregister_after_unregister_does_not_add(self):
        """注销后重注册不得重新挂热键（同锁 + 停止标志/回调清空兜底）。"""
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0
        fake_mod.remove_calls = 0

        class FakeListener(object):
            listening = True

            def start_if_necessary(self):
                pass

        hk = GlobalHotkey()
        hk._hotkey = "Ctrl+Alt+N"
        hk._safe_callback = lambda: None
        hk._backend = "keyboard"

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            # 1) 已注销：watchdog_stop 置位后 unregister 清空回调
            hk._watchdog_stop = threading.Event()
            hk.unregister()  # stop.set() + _safe_callback=None
            # 2) 守护线程若此刻想重注册，应直接返回 False 且不再 add
            ok = hk._reregister_keyboard(FakeListener())

        self.assertFalse(ok)
        self.assertEqual(fake_mod.add_calls, 0)  # 注销后不得重新挂热键

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_stale_generation_cannot_touch_after_reregister(self):
        """注销后重新注册：旧代次 watchdog 的重注册操作不得作用到新生命周期。"""
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module()
        fake_mod.add_calls = 0

        class FakeListener(object):
            listening = True

            def start_if_necessary(self):
                pass

        hk = GlobalHotkey()
        hk._backend = "keyboard"
        hk._hotkey = "Ctrl+Alt+N"

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            # 第一次注册（代次 0）→ 注销（代次 -> 1）→ 立即重新注册（新代次 1）
            hk._watchdog_stop = threading.Event()
            hk.unregister()
            old_gen = 0  # 旧 watchdog 捕获的代次
            # 重新注册：赋新回调并启动新守护（当前代次已是 1）
            hk._safe_callback = lambda: None
            self.assertEqual(hk._watchdog_gen, 1)
            # 旧代次 watchdog 调重注册：应被拒，不得 add
            stale = hk._reregister_keyboard(FakeListener(), gen=old_gen)
            self.assertFalse(stale)
            self.assertEqual(fake_mod.add_calls, 0)
            # 新代次（当前 gen）可以正常重注册
            fresh = hk._reregister_keyboard(FakeListener(), gen=hk._watchdog_gen)
            self.assertTrue(fresh)
            self.assertEqual(fake_mod.add_calls, 1)

    @mock.patch.dict("sys.modules", {"keyboard": None}, clear=False)
    def test_unregister_stops_watchdog(self):
        from ohmymeme.adapters.platform.hotkey import GlobalHotkey

        fake_mod = self._fake_keyboard_module()
        fake_mod.remove_hotkey = mock.Mock()

        hk = GlobalHotkey()
        hk._backend = "keyboard"
        hk._hotkey = "Ctrl+Shift+F12"
        hk._safe_callback = lambda: None
        self.addCleanup(self._unregister_fake_hotkey, hk)

        with mock.patch.dict("sys.modules", {"keyboard": fake_mod}):
            stop = mock.MagicMock()
            hk._watchdog_stop = stop
            hk.unregister()

        # watchdog 应被停止，safe_callback 清空，remove_hotkey 被调用
        stop.set.assert_called_once()
        self.assertIsNone(hk._watchdog_stop)
        self.assertIsNone(hk._safe_callback)
        self.assertEqual(
            fake_mod.remove_hotkey.call_args_list.count(mock.call(hk._hotkey)), 1
        )
