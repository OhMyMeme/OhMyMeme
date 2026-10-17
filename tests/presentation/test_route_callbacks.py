import ast
import base64
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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
    assert original("ignored", "x.webp") == ""
    assert env.bottle.response.status == 404
    env.owner._find_meme_file.assert_called_once_with("x.webp")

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
    env.owner._find_meme_file.return_value = str(env.owner._html_dir / "actual.bin")

    callback = env.app.routes[("/api/original/<meme_id>/<filename>", "GET")]
    assert callback("1", filename) == "static response"

    env.bottle.static_file.assert_called_once_with(
        "actual.bin", root=str(env.owner._html_dir), mimetype=mimetype
    )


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


def test_contributors_callback_preserves_fetch_policy_decode_and_no_cache(
    env, monkeypatch
):
    # 两次请求都抓取；失败不返回缓存，也不访问真实网络
    fetch = Mock(
        side_effect=[
            ("<svg>" + contributors.WHITE_BACKGROUND + "</svg>").encode(),
            OSError("offline"),
        ]
    )
    monkeypatch.setattr(
        contributors, "_FETCH_POLICY", SimpleNamespace(fetch_bytes=fetch)
    )
    contributors.register_contributor_routes(env.owner, env.app, env.bottle)
    callback = env.app.routes[("/api/contributors", "GET")]

    assert callback() == "<svg></svg>"
    assert env.bottle.response.content_type == "image/svg+xml; charset=utf-8"
    assert callback() == ""
    assert env.bottle.response.status == 502
    assert fetch.call_count == 2
    fetch.assert_called_with(
        "https://contributor.starsfire.top/TNTXZ/OhMyMeme",
        headers={"User-Agent": "OhMyMeme"},
        max_bytes=1024 * 1024,
    )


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


def test_window_builder_only_assembles_modules_in_original_route_order(env):
    # 只编译 builder AST，避免 import 窗口模块触发平台探测或 GUI 导入
    path = (
        Path(__file__).parents[2]
        / "src/ohmymeme/presentation/desktop/window_manager.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    builder = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "build_bottle_app"
    )
    assert not any(
        isinstance(node, ast.FunctionDef)
        for node in ast.walk(builder)
        if node is not builder
    )
    hooks = Mock()

    def plugins(owner, app, bottle):
        # 插件模块已单独测试，此处只保留其注册槽位
        assert owner is env.owner and bottle is env.bottle
        app.route("/api/plugin-ui")(Mock())

    env.bottle.Bottle = Mock(return_value=env.app)
    namespace = {
        "__package__": "ohmymeme.presentation.desktop",
        "bottle": env.bottle,
        "install_security_hooks": hooks,
        "register_plugin_routes": plugins,
    }
    exec(
        compile(ast.Module(body=[builder], type_ignores=[]), str(path), "exec"),
        namespace,
    )

    assert namespace["build_bottle_app"](env.owner) is env.app

    hooks.assert_called_once_with(env.app, env.bottle, env.owner._port)
    assert list(env.app.routes) == [
        ("/", "GET"),
        ("/settings/", "GET"),
        ("/api/plugin-ui", "GET"),
        ("/api/contributors", "GET"),
        ("/api/thumb/<meme_id>/<filename>", "GET"),
        ("/api/original/<meme_id>/<filename>", "GET"),
        ("/api/upload/", "POST"),
        ("/resources/<filepath:path>", "GET"),
        ("/<filepath:path>", "GET"),
    ]
    for (route, _method), callback in env.app.routes.items():
        if route != "/api/plugin-ui":
            assert callback.__module__.startswith(
                "ohmymeme.presentation.desktop.routes."
            )
