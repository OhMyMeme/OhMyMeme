import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop import media as desktop_media
from ohmymeme.presentation.desktop.routes import contributors, media, pages, upload


class _Abort(Exception):
    pass


class _App:
    def __init__(self):
        # 直接保存回调，不构建 WSGI 应用或启动服务器
        self.routes = {}

    def route(self, path, method="GET"):
        # 模拟 Bottle 装饰器并保持注册顺序
        def register(callback):
            # 返回原始回调，以便测试直接调用
            self.routes[(path, method)] = callback
            return callback

        return register


def _abort(status, message):
    # 模拟 Bottle 的中断控制流
    raise _Abort(status, message)


@pytest.fixture
def env(tmp_path):
    # 只有临时页面目录和 mock 能力，没有真实 Container/GUI/worker
    html = tmp_path / "webui"
    html.mkdir()
    importer = SimpleNamespace(
        import_batch=Mock(return_value=SimpleNamespace(rejected=0))
    )
    owner = SimpleNamespace(
        _port=17852,
        _html_dir=html,
        _resources_dir=tmp_path / "resources",
        _get_thumbnail_path=Mock(return_value=""),
        _find_meme_file=Mock(return_value=""),
        _meme_filename=Mock(return_value="x.webp"),
        _decode_stego=Mock(),
        _container=SimpleNamespace(create_import_service=Mock(return_value=importer)),
    )
    bottle = SimpleNamespace(
        response=SimpleNamespace(status=200, content_type=""),
        request=SimpleNamespace(headers={}, body=BytesIO(b"{}")),
        static_file=Mock(return_value="static response"),
        abort=_abort,
    )
    return SimpleNamespace(owner=owner, app=_App(), bottle=bottle, importer=importer)


@pytest.mark.parametrize(
    "path,html,bundle,label",
    [
        ("/", "vue.html", "ohmymeme.js", "主窗口"),
        ("/settings/", "vue-settings.html", "settings-vue.js", "设置窗口"),
    ],
)
def test_page_callbacks_keep_missing_build_503_and_vue_entry(
    env, path, html, bundle, label
):
    # 页面已存在但没有 bundle 仍返回原 503，不回退旧页面
    pages.register_page_routes(env.owner, env.app, env.bottle)
    callback = env.app.routes[(path, "GET")]
    (env.owner._html_dir / html).touch()

    assert callback() == (
        f"{label}前端产物缺失：请先构建两个窗口"
        "（vite build 与 vite build --config vite.settings.config.ts）"
    )
    assert env.bottle.response.status == 503
    env.bottle.static_file.assert_not_called()
    (env.owner._html_dir / "dist").mkdir()
    (env.owner._html_dir / "dist" / bundle).touch()
    assert callback() == "static response"
    env.bottle.static_file.assert_called_once_with(html, root=str(env.owner._html_dir))


@pytest.mark.parametrize(
    "filename,mimetype",
    [
        ("dist/App.JS", "text/javascript"),
        ("theme.css", "text/css"),
        ("video.mp4", None),
    ],
)
def test_static_fallback_preserves_forced_or_detected_mime(env, filename, mimetype):
    # 已知扩展名强制 MIME，其他类型保留 Bottle 自动判断
    pages.register_static_routes(env.owner, env.app, env.bottle)

    assert env.app.routes[("/<filepath:path>", "GET")](filename) == "static response"

    expected = {"root": str(env.owner._html_dir)}
    if mimetype:
        expected["mimetype"] = mimetype
    env.bottle.static_file.assert_called_once_with(filename, **expected)


def test_media_callbacks_use_owner_capabilities_and_preserve_missing_response(env):
    # 定位/缩略图生成只调用已经装配的 owner 方法
    media.register_media_routes(env.owner, env.app, env.bottle)
    thumb = env.app.routes[("/api/thumb/<meme_id>/<filename>", "GET")]
    original = env.app.routes[("/api/original/<meme_id>/<filename>", "GET")]
    assert thumb("7", "x.webp") == ""
    assert env.bottle.response.status == 404
    env.owner._get_thumbnail_path.assert_called_once_with(7, "x.webp")
    assert original("7", "x.webp") == ""
    assert env.bottle.response.status == 404
    env.owner._find_meme_file.assert_called_once_with("x.webp", 7)
    assert original("ignored", "x.webp") == ""
    assert env.bottle.response.status == 404
    env.owner._find_meme_file.assert_called_once_with("x.webp", 7)

    path = str(env.owner._html_dir / "7_150.png")
    env.owner._get_thumbnail_path.return_value = path
    assert thumb("7", "x.webp") == "static response"
    env.bottle.static_file.assert_called_with(
        "7_150.png", root=str(env.owner._html_dir), mimetype="image/png"
    )
    with pytest.raises(ValueError):
        thumb("not-an-int", "x.webp")


@pytest.mark.parametrize(
    "filename,mimetype",
    [("x.WEBP", "image/webp"), ("x.bmp", "application/octet-stream")],
)
def test_original_callback_preserves_mime_mapping(env, filename, mimetype):
    # 请求文件名决定原有 MIME 映射，实际文件路径由 owner 决定
    media.register_media_routes(env.owner, env.app, env.bottle)
    env.owner._meme_filename.return_value = filename
    env.owner._find_meme_file.return_value = str(env.owner._html_dir / "actual.bin")

    callback = env.app.routes[("/api/original/<meme_id>/<filename>", "GET")]
    assert callback("1", filename) == "static response"

    env.bottle.static_file.assert_called_once_with(
        "actual.bin", root=str(env.owner._html_dir), mimetype=mimetype
    )


def test_original_callback_rejects_a_filename_that_belongs_to_another_meme(env):
    # id 与 URL 文件名不一致时按 404 拒绝，不返回同名字典外的文件
    media.register_media_routes(env.owner, env.app, env.bottle)
    env.owner._meme_filename.return_value = "b.png"
    env.owner._find_meme_file.return_value = str(env.owner._html_dir / "a.png")

    callback = env.app.routes[("/api/original/<meme_id>/<filename>", "GET")]

    assert callback("8", "a.png") == ""
    assert env.bottle.response.status == 404
    env.owner._find_meme_file.assert_not_called()
    env.bottle.static_file.assert_not_called()


def test_resource_callback_keeps_basename_root_and_abort(env):
    # 保留原来的路径处理，不在职责拆分中增加策略
    media.register_resource_routes(env.owner, env.app, env.bottle)
    callback = env.app.routes[("/resources/<filepath:path>", "GET")]
    assert callback("nested/OhMyMeme.mp4") == "static response"
    env.bottle.static_file.assert_called_once_with(
        "OhMyMeme.mp4", root=str(env.owner._resources_dir)
    )
    with pytest.raises(_Abort) as raised:
        callback("")
    assert raised.value.args == (404, "Not Found")


@pytest.fixture
def contributor_cache():
    # 模块级缓存跨用例共享，进入与退出都清空以保持隔离
    contributors.reset_contributor_cache()
    yield
    contributors.reset_contributor_cache()


def _register_contributors(env, monkeypatch, fetch):
    # 注入假抓取并返回已注册的回调，不访问网络
    contributors.register_contributor_routes(
        env.owner, env.app, env.bottle, fetch_bytes=fetch
    )
    return env.app.routes[("/api/contributors", "GET")]


def test_contributors_callback_caches_decoded_svg_and_strips_white_background(
    env, monkeypatch, contributor_cache
):
    # 首次抓取并解码，第二次命中 1h 缓存不再抓取
    fetch = Mock(
        return_value=("<svg>" + contributors.WHITE_BACKGROUND + "</svg>").encode()
    )
    callback = _register_contributors(env, monkeypatch, fetch)

    assert callback() == "<svg></svg>"
    assert env.bottle.response.content_type == "image/svg+xml; charset=utf-8"
    assert callback() == "<svg></svg>"
    assert fetch.call_count == 1
    fetch.assert_called_with(
        contributors.CONTRIBUTORS_URL,
        headers={"User-Agent": "OhMyMeme"},
        max_bytes=1024 * 1024,
    )


def test_contributors_cache_serves_stale_svg_during_failure_backoff(
    env, monkeypatch, contributor_cache
):
    # 过期后刷新失败仍返回旧内容，退避期内不再抓取
    fetch = Mock(side_effect=[b"<svg>ok</svg>", OSError("offline")])
    callback = _register_contributors(env, monkeypatch, fetch)

    assert callback() == "<svg>ok</svg>"
    contributors._cache_at -= contributors.CACHE_TTL + 1
    assert callback() == "<svg>ok</svg>"
    assert fetch.call_count == 2
    assert callback() == "<svg>ok</svg>"
    assert fetch.call_count == 2


def test_contributors_cache_returns_502_and_backs_off_after_failure(
    env, monkeypatch, contributor_cache
):
    # 无旧缓存时失败返回空 502，退避期结束后允许重试
    fetch = Mock(side_effect=OSError("offline"))
    callback = _register_contributors(env, monkeypatch, fetch)

    assert callback() == ""
    assert env.bottle.response.status == 502
    assert callback() == ""
    assert fetch.call_count == 1

    contributors._backoff_until = contributors.time.monotonic() - 1
    fetch.side_effect = [b"<svg/>"]
    assert callback() == "<svg/>"
    assert fetch.call_count == 2


def test_contributors_cache_refreshes_once_for_concurrent_requests(
    env, monkeypatch, contributor_cache
):
    # 单飞：第二个并发请求等待首个刷新完成，不重复抓取
    started = threading.Event()
    release = threading.Event()
    calls = []

    def fetch(*args, **kwargs):
        calls.append(1)
        started.set()
        release.wait(5)
        return b"<svg/>"

    callback = _register_contributors(env, monkeypatch, fetch)
    results = []
    first = threading.Thread(target=lambda: results.append(callback()))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: results.append(callback()))
    second.start()
    release.set()
    first.join(5)
    second.join(5)

    assert results == ["<svg/>", "<svg/>"]
    assert len(calls) == 1


def test_media_locator_uses_injected_paths_and_preserves_fallback(tmp_path):
    # 先使用数据库目录中的直连，缺失时使用注入的递归查找。
    direct = tmp_path / "group" / "image.png"
    fallback = tmp_path / "fallback.png"
    fallback.write_bytes(b"fallback")
    resolver = Mock(return_value=direct)
    locator = Mock(return_value=fallback)
    db = SimpleNamespace(get_by_filename=lambda _: {"rel_path": "group"})
    webui = SimpleNamespace(
        _container=SimpleNamespace(db=db), _resolve_media=resolver,
        _locate_media=locator,
    )
    assert desktop_media.find_meme_file(webui, "image.png") == str(fallback)
    locator.assert_called_once_with("image.png", "group")
    direct.parent.mkdir()
    direct.write_bytes(b"direct")
    assert desktop_media.find_meme_file(webui, "image.png") == str(direct)


def test_thumbnail_path_writes_atomically_without_residue(tmp_path, monkeypatch):
    # 缩略图最终落盘且不留下临时文件
    image_module = pytest.importorskip("PIL.Image")
    source = tmp_path / "source.png"
    image_module.new("RGB", (400, 300), "red").save(source)
    thumbs = tmp_path / "thumbs"
    webui = SimpleNamespace(_cfg=SimpleNamespace(thumbnail_dir=thumbs))
    monkeypatch.setattr(desktop_media, "find_meme_file", lambda *args: str(source))

    result = desktop_media.thumbnail_path(webui, 1, "x.png", 50)

    assert result == str(thumbs / "1_50.png")
    with image_module.open(result) as image:
        assert max(image.size) <= 50
    assert [entry.name for entry in thumbs.iterdir()] == ["1_50.png"]


def test_thumbnail_path_concurrent_calls_leave_a_readable_file(tmp_path, monkeypatch):
    # 并发生成同一缩略图后文件完整可读
    image_module = pytest.importorskip("PIL.Image")
    source = tmp_path / "source.png"
    image_module.new("RGB", (400, 300), "blue").save(source)
    thumbs = tmp_path / "thumbs"
    webui = SimpleNamespace(_cfg=SimpleNamespace(thumbnail_dir=thumbs))
    monkeypatch.setattr(desktop_media, "find_meme_file", lambda *args: str(source))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: desktop_media.thumbnail_path(webui, 2, "y.png", 40), range(4)
            )
        )

    assert set(results) == {str(thumbs / "2_40.png")}
    assert [entry.name for entry in thumbs.iterdir()] == ["2_40.png"]
    with image_module.open(results[0]) as image:
        image.load()


def test_thumbnail_path_removes_temp_file_when_replace_fails(tmp_path, monkeypatch):
    # 替换失败返回空并清理本次临时文件
    image_module = pytest.importorskip("PIL.Image")
    source = tmp_path / "source.png"
    image_module.new("RGB", (20, 20), "green").save(source)
    thumbs = tmp_path / "thumbs"
    webui = SimpleNamespace(_cfg=SimpleNamespace(thumbnail_dir=thumbs))
    monkeypatch.setattr(desktop_media, "find_meme_file", lambda *args: str(source))

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(desktop_media.os, "replace", fail_replace)

    assert desktop_media.thumbnail_path(webui, 3, "z.png", 40) == ""
    assert list(thumbs.iterdir()) == []


@pytest.mark.parametrize("wrapped", [False, True])
def test_upload_callback_keeps_array_object_payload_and_injected_decoder(env, wrapped):
    # JSON 两种公开形状都复用同一导入服务与 decoder
    upload.register_upload_routes(env.owner, env.app, env.bottle)
    files = [{"name": "a.png", "data": base64.b64encode(b"image bytes").decode()}]
    payload = {"files": files} if wrapped else files
    env.bottle.request.body = BytesIO(json.dumps(payload).encode())

    assert env.app.routes[("/api/upload/", "POST")]() == {"ok": True}

    env.owner._container.create_import_service.assert_called_once_with(
        env.owner._decode_stego
    )
    requests = env.importer.import_batch.call_args.args[0]
    assert [(request.original_name, request.data) for request in requests] == [
        ("a.png", b"image bytes")
    ]


@pytest.mark.parametrize(
    "payload,status,error",
    [
        ({"files": 2}, 413, "上传项目超过限制"),
        ({"files": [{}] * 201}, 413, "上传项目超过限制"),
        ([{"name": "a.png", "data": "!!!"}], 400, "文件数据解码失败"),
    ],
)
def test_upload_callback_preserves_validation_errors(env, payload, status, error):
    # 直接调用回调验证公开错误，不经过服务器或真实导入
    upload.register_upload_routes(env.owner, env.app, env.bottle)
    env.bottle.request.body = BytesIO(json.dumps(payload).encode())

    assert env.app.routes[("/api/upload/", "POST")]() == {"ok": False, "error": error}
    assert env.bottle.response.status == status
    env.importer.import_batch.assert_not_called()


def test_upload_callback_preserves_limits_rejection_and_unexpected_error(
    env, monkeypatch
):
    # Content-Length 提前拒绝，读体超限、图片拒绝及内部异常保留旧返回
    upload.register_upload_routes(env.owner, env.app, env.bottle)
    callback = env.app.routes[("/api/upload/", "POST")]
    env.bottle.request.headers["Content-Length"] = str(upload.UPLOAD_BODY_LIMIT + 1)
    stream = Mock()
    env.bottle.request.body = stream
    assert callback() == {"ok": False, "error": "上传内容超过限制"}
    assert env.bottle.response.status == 413
    stream.read.assert_not_called()
    env.bottle.request.headers.clear()
    monkeypatch.setattr(upload, "read_upload_body", Mock(return_value=None))
    assert callback() == {"ok": False, "error": "上传内容超过限制"}
    assert env.bottle.response.status == 413

    payload = b'[{"name":"a.png","data":"eA=="}]'
    monkeypatch.setattr(upload, "read_upload_body", Mock(return_value=payload))
    env.importer.import_batch.return_value = SimpleNamespace(rejected=1)
    assert callback() == {"ok": False, "error": "图片解析失败或超过导入限制"}
    assert env.bottle.response.status == 400
    env.importer.import_batch.side_effect = RuntimeError("fixture failure")
    assert callback() == {"ok": False, "error": "fixture failure"}
    assert env.bottle.response.status == 500


def test_upload_body_helper_keeps_bounded_read_contract():
    # 不分配大请求体也能确认边界读取长度
    stream = Mock(read=Mock(return_value=b"{}"))
    assert upload.read_upload_body(stream) == b"{}"
    stream.read.assert_called_once_with(upload.UPLOAD_BODY_LIMIT + 1)
