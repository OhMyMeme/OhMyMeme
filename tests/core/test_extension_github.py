import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
import zipfile
from contextlib import nullcontext
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme import __repository__
from ohmymeme.adapters.plugins import github_source as github
from ohmymeme.adapters.plugins.isolated_runtime import IsolatedRuntime
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.repository_store import PluginRepositoryStore
from ohmymeme.application.plugin.install import PluginInstaller
from ohmymeme.application.plugin.repositories import PluginRepositories
from ohmymeme.domain.plugin_repository import OFFICIAL_URL, validate_repository_index

REPO = "someone/arbitrary"
IDENTITY = "vendor.unexpected"
VERSION = "1.2.3-alpha"
TAG = "py3-none-any"
NAME = f"OhMyMeme-extension-{IDENTITY}-v{VERSION}-{TAG}.zip"
API = f"https://api.github.com/repos/{REPO}/releases/tags/v2"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
INDEX_ADDRESS = f"https://github.com/{REPO}"
INDEX_API = f"https://api.github.com/repos/{REPO}/contents/index.json"
URL = f"https://github.com/{REPO}/releases/download/v2/{NAME}"
CDN_URL = "https://release-assets.githubusercontent.com/download"
NOW = 1_700_000_000


class Response(io.BytesIO):
    # 所有 HTTP 都由限块内存流替代。
    def __init__(self, data, url, headers=None):
        super().__init__(data)
        self.url = url
        self.headers = headers or {}
        self.status = 200
        self.reads = 0

    def geturl(self):
        return self.url

    def read(self, size=-1):
        self.reads += 1
        return super().read(min(size, 4096))


# 合成有效 SDK3 包和真实静态库存，不执行包内的故意失败入口。
def package(
    identity=IDENTITY,
    version=VERSION,
    payload=True,
    corrupt=False,
    *,
    managed=False,
    code=True,
):
    descriptor = {
        "schema_version": 3,
        "id": identity,
        "version": version,
        "display_name": "Unknown extension",
        "engines": {"host_api": ">=3.0,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": identity,
                "value": "never_execute:create_plugin",
            },
            "payloads": [{"tag": TAG, "root": "payloads/portable"}],
        },
        "actions": [],
    }
    if managed:
        del descriptor["runtime"]["payloads"]
        descriptor["runtime"]["environment"] = {
            "code_root": "python",
            "requirements": [],
        }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("plugin.json", json.dumps(descriptor))
        if managed and code:
            archive.writestr("python/never_execute.py", "raise RuntimeError()")
        if payload and not managed:
            files = {
                "site-packages/never_execute/__init__.py": b"raise RuntimeError()",
                "runtime.env.json": b'{"schema_version":1,"dll_dirs":[]}',
            }
            inventory = {
                name: hashlib.sha256(value).hexdigest() for name, value in files.items()
            }
            if corrupt:
                inventory["runtime.env.json"] = "0" * 64
            for name, value in files.items():
                archive.writestr("payloads/portable/" + name, value)
            archive.writestr(
                "payloads/portable/inventory.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "files": inventory,
                    }
                ),
            )
    return data.getvalue()


# 下载与检查各自返回全新响应，允许断言安装时重新请求了 Release。
def source(tmp_path, data=None, digest=None, asset_patch=None, release_patch=None):
    data = package() if data is None else data
    asset = {"name": NAME, "size": len(data), "browser_download_url": URL}
    if digest is not None:
        asset["digest"] = digest
    asset.update(asset_patch or {})
    release = {
        "id": 17,
        "tag_name": "v2",
        "draft": False,
        "prerelease": False,
        "assets": [asset],
    }
    release.update(release_patch or {})

    def open_url(url):
        if url in (API, LATEST_API):
            return Response(json.dumps(release).encode(), url)
        assert url == URL
        return Response(data, "https://release-assets.githubusercontent.com/download")

    opener = Mock(side_effect=open_url)
    data_dir = tmp_path / "persistent-data"
    return (
        github.GithubSource(data_dir, opener, packages=PackageStore(data_dir)),
        opener,
        release,
    )


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    # 误接默认 opener 会立即失败，不产生真实 HTTP。
    build_opener = urllib.request.build_opener
    monkeypatch.setattr(
        github.urllib.request,
        "build_opener",
        Mock(side_effect=AssertionError("real HTTP prohibited")),
    )
    return build_opener


# 使用标准重定向处理器，仅替换 HTTPS 收发。
def mock_https(monkeypatch, build_opener, send):
    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, request):
            status, headers, body = send(request)
            response = Response(body, request.full_url, headers)
            response.status = response.code = status
            response.msg = "synthetic HTTP response"
            response.info = lambda: response.headers
            return response

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda redirects: build_opener(
            urllib.request.ProxyHandler({}), HTTPS(), redirects
        ),
    )


@pytest.mark.parametrize("token", ["", "synthetic-token"])
def test_bearer_is_scoped_to_same_origin_metadata_requests(
    tmp_path, monkeypatch, no_real_http, token
):
    data = package()
    _, _, release = source(tmp_path, data)
    redirected = "https://api.github.com/repositories/17/releases/tags/v2"
    index = {
        "schema_version": 1,
        "repository": {"name": REPO, "url": INDEX_ADDRESS},
        "plugins": [],
    }
    responses = {
        INDEX_API: (
            200,
            {},
            json.dumps(
                {
                    "type": "file",
                    "path": "index.json",
                    "encoding": "base64",
                    "content": base64.b64encode(json.dumps(index).encode()).decode(),
                }
            ).encode(),
        ),
        API: (302, {"location": redirected}, b""),
        redirected: (200, {}, json.dumps(release).encode()),
        URL: (302, {"location": CDN_URL}, b""),
        CDN_URL: (200, {}, data),
    }
    seen = []

    def send(request):
        seen.append((request.full_url, request.get_header("Authorization")))
        return responses[request.full_url]

    provider = Mock(return_value=token)
    mock_https(monkeypatch, no_real_http, send)
    importer = github.GithubSource(
        tmp_path, packages=PackageStore(tmp_path), token_provider=provider
    )
    assert importer.read_index(INDEX_ADDRESS) == index
    with importer.fetch(REPO, "v2", IDENTITY, NAME) as fetched:
        assert fetched.package_file.read_bytes() == data
    expected = f"Bearer {token}" if token else None
    assert seen == [
        (INDEX_API, expected),
        (API, expected),
        (redirected, expected),
        (URL, None),
        (CDN_URL, None),
    ]
    assert provider.call_count == 2


@pytest.mark.parametrize(
    "target",
    [
        CDN_URL,
        "http://api.github.com/repos/redirected",
        "https://api.github.com:444/repos/redirected",
    ],
)
def test_metadata_redirect_cannot_send_bearer_outside_api(
    tmp_path, monkeypatch, no_real_http, target
):
    send = Mock(return_value=(302, {"location": target}, b""))
    mock_https(monkeypatch, no_real_http, send)
    importer = github.GithubSource(
        tmp_path,
        packages=PackageStore(tmp_path),
        token_provider=lambda: "synthetic-token",
    )
    with pytest.raises(github.GitHubSourceError, match="blocked_github_url"):
        importer.discover(REPO)
    (request,) = send.call_args.args
    assert request.full_url == LATEST_API
    assert request.get_header("Authorization") == "Bearer synthetic-token"
    assert send.call_count == 1


@pytest.mark.parametrize("entry", ["index", "release"])
@pytest.mark.parametrize(
    "status,headers,message,reason,retry_at",
    [
        (429, {}, "", "github_rate_limited", NOW + 60),
        (429, {"Retry-After": "0"}, "", "github_rate_limited", NOW),
        (403, {"retry-after": "12"}, "", "github_rate_limited", NOW + 12),
        (
            429,
            {"Retry-After": formatdate(NOW + 45, usegmt=True)},
            "",
            "github_rate_limited",
            NOW + 45,
        ),
        (
            403,
            {"X-RateLimit-Remaining": "0", "x-ratelimit-reset": str(NOW + 120)},
            "",
            "github_rate_limited",
            NOW + 120,
        ),
        (
            403,
            {
                "Retry-After": "12",
                "x-ratelimit-remaining": "0",
                "X-RateLimit-Reset": str(NOW + 120),
            },
            "",
            "github_rate_limited",
            NOW + 120,
        ),
        (
            403,
            {
                "Retry-After": "bad",
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(NOW - 2),
            },
            "",
            "github_rate_limited",
            NOW + 60,
        ),
        (
            403,
            {"X-RateLimit-Remaining": "17", "X-RateLimit-Reset": str(NOW + 120)},
            "You have exceeded a secondary rate limit",
            "github_rate_limited",
            NOW + 60,
        ),
        (403, {}, "API rate limit exceeded", "github_rate_limited", NOW + 60),
        (403, {}, "Resource not accessible", "github_forbidden", None),
        (401, {"Retry-After": "10"}, "Bad credentials", "github_token_invalid", None),
        (502, {}, "Upstream failure", "github_request_failed", None),
    ],
)
def test_metadata_errors_report_only_stable_reason_and_retry_time(
    tmp_path, monkeypatch, entry, status, headers, message, reason, retry_at
):
    monkeypatch.setattr(github.time, "time", lambda: NOW)
    url = INDEX_API if entry == "index" else LATEST_API
    token = "synthetic-token"
    body = io.BytesIO(json.dumps({"message": f"{message} {token}"}).encode())
    opener = Mock(side_effect=urllib.error.HTTPError(url, status, token, headers, body))
    on_rate_limit = Mock()
    importer = github.GithubSource(
        tmp_path,
        opener,
        packages=PackageStore(tmp_path),
        token_provider=lambda: token,
        on_rate_limit=on_rate_limit,
    )
    with pytest.raises(github.GitHubSourceError) as error:
        if entry == "index":
            importer.read_index(INDEX_ADDRESS)
        else:
            importer.discover(REPO)
    assert error.value.reason == reason
    assert error.value.retry_at == retry_at
    assert str(error.value) == (
        f"{reason}: 502" if status == 502 and entry == "release" else reason
    )
    assert error.value.__cause__ is None
    assert body.closed
    opener.assert_called_once_with(url)
    if retry_at is None:
        on_rate_limit.assert_not_called()
    else:
        on_rate_limit.assert_called_once_with(retry_at)


@pytest.mark.parametrize("entry", ["index", "release"])
def test_token_provider_cooldown_passes_through_without_request_or_callback(
    tmp_path, entry
):
    cooldown = github.GitHubSourceError("github_rate_limited", retry_at=NOW + 60)
    provider = Mock(side_effect=cooldown)
    opener, on_rate_limit = Mock(), Mock()
    importer = github.GithubSource(
        tmp_path,
        opener,
        packages=PackageStore(tmp_path),
        token_provider=provider,
        on_rate_limit=on_rate_limit,
    )
    with pytest.raises(github.GitHubSourceError) as error:
        if entry == "index":
            importer.read_index(INDEX_ADDRESS)
        else:
            importer.discover(REPO)
    assert error.value is cooldown
    provider.assert_called_once_with()
    opener.assert_not_called()
    on_rate_limit.assert_not_called()


def test_inspect_dynamic_identity_and_matching_filename_only(tmp_path):
    importer, opener, release = source(tmp_path)
    release["assets"].extend(
        [
            {"name": "source.zip"},
            {"name": NAME.replace(IDENTITY, "another.identity")},
            {"name": NAME.replace(TAG, "cp399-cp399-other_arch")},
        ]
    )
    result = importer.inspect(REPO, "v2", IDENTITY)
    assert [asset["name"] for asset in result["assets"]] == [NAME]
    assert result["assets"][0]["version"] == VERSION
    assert result["assets"][0]["target_tag"] == TAG
    assert result["source"]["release_verified"] is False
    opener.assert_called_once_with(API)
    assert not importer.data_dir.exists()


def test_discovery_groups_by_dynamic_identity_and_keeps_matching_versions(tmp_path):
    importer, opener, release = source(tmp_path, asset_patch={"label": "  示例插件  "})
    second = NAME.replace(VERSION, "2.0.0")
    another = NAME.replace(IDENTITY, "new.extension")
    release["assets"].extend(
        [
            {
                "name": second,
                "size": 42,
                "browser_download_url": URL.replace(NAME, second),
            },
            {
                "name": another,
                "size": 42,
                "browser_download_url": URL.replace(NAME, another),
            },
            {"name": "source.zip"},
            {"name": NAME.replace(TAG, "cp399-cp399-other_arch")},
            {"name": NAME.replace(VERSION, "2.0.0-v3.0.0")},
        ]
    )
    discovered = importer.discover(REPO)
    assert discovered["ref"] == "v2"
    candidates = discovered["candidates"]
    assert [(row["plugin_id"], row["label"], row["version"]) for row in candidates] == [
        (IDENTITY, "示例插件", VERSION),
        (IDENTITY, None, "2.0.0"),
        ("new.extension", None, VERSION),
    ]
    assert all("url" not in row and len(row["preview"]) == 64 for row in candidates)
    opener.assert_called_once_with(LATEST_API)


@pytest.mark.parametrize(
    "field, value", [("size", 123), ("id", 18), ("label", "changed")]
)
def test_preview_change_is_rejected_before_download(tmp_path, field, value):
    importer, opener, release = source(tmp_path)
    candidate = importer.discover(REPO)["candidates"][0]
    release["assets"][0][field] = value
    with pytest.raises(github.GitHubSourceError, match="release_preview_changed"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME, preview=candidate["preview"]):
            pytest.fail("changed release asset yielded")
    assert [call.args[0] for call in opener.call_args_list] == [LATEST_API, API]


@pytest.mark.parametrize("with_digest", [False, True])
def test_fetch_rechecks_release_prepares_only_and_cleans(tmp_path, with_digest):
    data = package()
    digest = "sha256:" + hashlib.sha256(data).hexdigest() if with_digest else None
    importer, opener, release = source(tmp_path, data, digest)
    discovered = importer.discover(REPO)
    candidate = discovered["candidates"][0]
    open_url = opener.side_effect

    def open_after_new_release(url):
        if url == LATEST_API:
            return Response(json.dumps({**release, "tag_name": "v3"}).encode(), url)
        return open_url(url)

    opener.side_effect = open_after_new_release
    with importer.fetch(
        REPO, discovered["ref"], IDENTITY, NAME, preview=candidate["preview"]
    ) as fetched:
        path = fetched.package_file
        assert path.read_bytes() == data
        assert not path.is_relative_to(importer.data_dir)
        assert fetched.metadata["observed_sha256"] == hashlib.sha256(data).hexdigest()
        assert fetched.metadata["digest_verified"] is with_digest
        assert fetched.metadata["github_digest"] == digest
        assert fetched.metadata["release_verified"] is False
        assert fetched.metadata["repo"] == REPO
        assert fetched.metadata["ref"] == "v2"
    assert not path.exists()
    assert [call.args[0] for call in opener.call_args_list] == [LATEST_API, API, URL]
    assert not importer.data_dir.exists()


def test_consumer_failure_cleans_download_and_preserves_exception(tmp_path):
    importer, _, _ = source(tmp_path)
    with pytest.raises(OSError, match="consumer failure"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME) as fetched:
            path = fetched.package_file
            raise OSError("consumer failure")
    assert not path.exists()
    assert not importer.data_dir.exists()


@pytest.mark.parametrize("ref", ["HEAD", "v2"])
def test_head_or_404_reports_build_required_without_source_archive(tmp_path, ref):
    opener = Mock(side_effect=urllib.error.HTTPError(API, 404, "missing", {}, None))
    data = tmp_path / "data"
    importer = github.GithubSource(data, opener, packages=PackageStore(data))
    result = importer.inspect(REPO, ref, IDENTITY)
    assert result["ref"] == "HEAD"
    assert result["source"]["requested_ref"] == ref
    assert result["error"] == "payload_build_required"
    assert result["assets"] == []
    assert opener.call_count == (0 if ref == "HEAD" else 1)


@pytest.mark.parametrize(
    "patch, reason",
    [
        ({"draft": True}, "invalid_github_metadata"),
        ({"prerelease": True}, "invalid_github_metadata"),
        ({"prerelease": None}, "invalid_github_metadata"),
        ({"tag_name": None}, "invalid_ref"),
        ({"tag_name": "HEAD"}, "release_ref_mismatch"),
        ({"tag_name": "refs/tags/v2"}, "release_ref_mismatch"),
        ({"tag_name": "new-tag"}, "asset_source_mismatch"),
    ],
)
def test_latest_rejects_unstable_release_invalid_tag_or_wrong_asset_tag(
    tmp_path, patch, reason
):
    importer, opener, _ = source(tmp_path, release_patch=patch)
    with pytest.raises(github.GitHubSourceError, match=reason):
        importer.discover(REPO)
    opener.assert_called_once_with(LATEST_API)


def test_missing_latest_does_not_fall_back_to_another_release(tmp_path):
    importer, opener, _ = source(tmp_path)
    opener.side_effect = urllib.error.HTTPError(LATEST_API, 404, "missing", {}, None)
    with pytest.raises(github.GitHubSourceError, match="github_request_failed"):
        importer.discover(REPO)
    opener.assert_called_once_with(LATEST_API)


@pytest.mark.parametrize("ref", [None, ""])
def test_fetch_requires_an_explicit_tag_without_resolving_latest(tmp_path, ref):
    importer, opener, _ = source(tmp_path)
    with pytest.raises(github.GitHubSourceError, match="invalid_ref"):
        with importer.fetch(REPO, ref, IDENTITY, NAME):
            pytest.fail("package yielded without explicit tag")
    opener.assert_not_called()


@pytest.mark.parametrize(
    "data,reason",
    [
        (package(payload=False), "payload_build_required"),
        (package(corrupt=True), "payload_build_required"),
        (package(identity="another.identity"), "package_identity_mismatch"),
        (package(version="different"), "package_identity_mismatch"),
        (b"not a zip", "payload_build_required"),
    ],
)
def test_incomplete_or_wrong_identity_zip_never_installs(tmp_path, data, reason):
    importer, _, _ = source(tmp_path, data)
    with pytest.raises(github.GitHubSourceError, match=reason):
        with importer.fetch(REPO, "v2", IDENTITY, NAME):
            pytest.fail("invalid package yielded")
    assert not importer.data_dir.exists()


def test_wrong_digest_and_size_are_rejected(tmp_path):
    importer, _, _ = source(tmp_path, digest="sha256:" + "0" * 64)
    with pytest.raises(github.GitHubSourceError, match="asset_digest_mismatch"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME):
            pytest.fail("bad digest yielded")
    importer, _, _ = source(tmp_path, asset_patch={"size": len(package()) + 1})
    with pytest.raises(github.GitHubSourceError, match="asset_size_mismatch"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME):
            pytest.fail("bad size yielded")


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/release.zip",
        "http://github.com/x/releases/download/a/b",
        "https://github.com/other/repo/releases/download/v2/" + NAME,
        "https://github.com/" + REPO + "/archive/HEAD.zip",
        "https://github.com@127.0.0.1/releases/download/a/b",
    ],
)
def test_asset_url_must_belong_to_repo_release(tmp_path, url):
    importer, _, _ = source(tmp_path, asset_patch={"browser_download_url": url})
    with pytest.raises(github.GitHubSourceError):
        importer.inspect(REPO, "v2", IDENTITY)


def test_fetch_does_not_accept_frontend_url_or_old_release_asset(tmp_path):
    importer, opener, release = source(tmp_path)
    importer.inspect(REPO, "v2", IDENTITY)
    release["assets"] = []
    with pytest.raises(github.GitHubSourceError, match="payload_build_required"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME):
            pytest.fail("stale asset yielded")
    assert all(call.args[0] == API for call in opener.call_args_list)
    release["assets"] = [{"name": "unrelated"}]
    with pytest.raises(github.GitHubSourceError):
        with importer.fetch(REPO, "v2", IDENTITY, "https://evil.example/a.zip"):
            pytest.fail("arbitrary URL yielded")


def test_metadata_and_body_are_bounded_in_chunks(tmp_path, monkeypatch):
    importer, _, _ = source(tmp_path)
    monkeypatch.setattr(github, "MAX_METADATA_BYTES", 32)
    with pytest.raises(github.GitHubSourceError, match="github_response_too_large"):
        importer.inspect(REPO, "v2", IDENTITY)
    monkeypatch.setattr(github, "MAX_METADATA_BYTES", 2 * 1024 * 1024)
    monkeypatch.setattr(github, "MAX_DOWNLOAD_BYTES", 50)
    importer, _, _ = source(tmp_path, asset_patch={"size": 50})
    with pytest.raises(github.GitHubSourceError, match="github_response_too_large"):
        with importer.fetch(REPO, "v2", IDENTITY, NAME):
            pytest.fail("oversize body yielded")


def test_response_and_redirect_hosts_checked_before_read(tmp_path):
    importer, _, _ = source(tmp_path)
    response = Response(b"ignored", "https://127.0.0.1/private")
    with pytest.raises(github.GitHubSourceError, match="blocked_github_url"):
        list(importer._chunks(response, URL, 100))
    assert response.reads == 0
    redirect = github._Redirects(False)
    with pytest.raises(github.GitHubSourceError, match="blocked_github_url"):
        redirect.redirect_request(
            urllib.request.Request(URL),
            None,
            302,
            "redirect",
            {},
            "http://evil.example/",
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("repo", "https://evil.example/a/b"),
        ("repo", "a/../b"),
        ("ref", "https://evil.example/tag"),
        ("plugin_id", "../escape"),
    ],
)
def test_invalid_inputs_rejected_without_http(tmp_path, field, value):
    importer, opener, _ = source(tmp_path)
    arguments = {"repo": REPO, "ref": "v2", "plugin_id": IDENTITY, field: value}
    with pytest.raises(github.GitHubSourceError):
        importer.inspect(**arguments)
    opener.assert_not_called()


@pytest.fixture
def repositories(tmp_path):
    # 同一套真实安装器、状态文件与目录，只有网络和业务审批准入用桩。
    packages = PackageStore(tmp_path)
    replies = {}
    opener = Mock(side_effect=lambda url: Response(replies[url](), url))
    installer = PluginInstaller(
        Mock(data_dir=tmp_path),
        packages,
        lambda: SimpleNamespace(target_tags=lambda: (TAG,)),
        Mock(side_effect=lambda *_: nullcontext()),
        Mock(),
        lambda root, tags: github.GithubSource(root, opener, tags, packages=packages),
        Mock(),
    )
    store = PluginRepositoryStore(tmp_path)

    def publish(
        url, version, *, engine=">=3.0,<4", target=TAG, managed=False, code=True
    ):
        slug = url.removeprefix("https://github.com/").removesuffix(".git")
        ref = f"release-{version}"
        name = f"OhMyMeme-extension-{IDENTITY}-v{version}-{target}.zip"
        blob = package(version=version, managed=managed, code=code)
        download_url = f"https://github.com/{slug}/releases/download/{ref}/{name}"
        asset = {"name": name, "size": len(blob), "browser_download_url": download_url}
        selected = {
            "tag": target,
            "ref": ref,
            "name": name,
            "sha256": hashlib.sha256(blob).hexdigest(),
        }
        index = {
            "schema_version": 1,
            "repository": {"name": slug, "url": url},
            "plugins": [
                {
                    "id": IDENTITY,
                    "name": "名称",
                    "description": "说明",
                    "version": version,
                    "engine": engine,
                    "assets": [selected],
                }
            ],
        }
        replies[f"https://api.github.com/repos/{slug}/contents/index.json"] = (
            lambda: json.dumps(
                {
                    "type": "file",
                    "path": "index.json",
                    "encoding": "base64",
                    "content": base64.encodebytes(json.dumps(index).encode()).decode(),
                }
            ).encode()
        )
        replies[f"https://api.github.com/repos/{slug}/releases/tags/{ref}"] = (
            lambda: json.dumps(
                {
                    "id": 17,
                    "tag_name": ref,
                    "assets": [asset],
                }
            ).encode()
        )
        replies[download_url] = lambda: blob
        return index, selected, asset, download_url

    return PluginRepositories(store, installer), packages, opener, publish


def test_repository_example_and_index_identity():
    example = Path(__file__).parents[2] / "schemas/plugin-repository/index.example.json"
    index = json.loads(example.read_text(encoding="utf-8"))
    assert validate_repository_index(index, index["repository"]["url"]) == index
    with pytest.raises(github.GitHubSourceError, match="repository_identity_mismatch"):
        validate_repository_index(index, OFFICIAL_URL)
    index["plugins"].append(index["plugins"][0])
    with pytest.raises(github.GitHubSourceError, match="invalid_repository_index"):
        validate_repository_index(index, index["repository"]["url"])


def test_repository_management_validates_before_persistence_and_keeps_source_identity(
    repositories,
):
    service, _, opener, publish = repositories
    assert service.list()["repositories"][0]["id"] == "official"
    opener.assert_not_called()
    url = f"https://github.com/{REPO}.git"
    with pytest.raises(github.GitHubSourceError, match="invalid_repo"):
        service.preview("https://example.invalid/plugins")
    opener.assert_not_called()
    index, _, _, _ = publish(url, "1.0.0", target="cp399-cp399-other_arch")
    preview = service.preview(url)
    assert preview["plugins"][0]["reason"] == "repository_platform_unavailable"
    assert len(service.list()["repositories"]) == 1
    index["repository"]["name"] = "已更新"
    with pytest.raises(github.GitHubSourceError, match="repository_preview_changed"):
        service.save(url, preview["preview"])
    saved = service.save(url, service.preview(url)["preview"])["repository"]
    assert saved["name"] == "已更新"
    assert PluginRepositoryStore(service.store.path.parent).list()[1] == saved
    with pytest.raises(github.GitHubSourceError, match="duplicate_repository"):
        service.save(url, service.preview(url)["preview"])
    publish(OFFICIAL_URL, "2.0.0", engine=">=4,<5")
    assert service.discover("official")["plugins"][0]["reason"] == "incompatible_host"
    replacement = "https://github.com/someone/replacement.git"
    publish(replacement, "2.0.0")
    edited = service.save(
        replacement, service.preview(replacement)["preview"], saved["id"]
    )["repository"]
    assert edited["id"] == saved["id"] and edited["url"] == replacement
    service.remove(saved["id"])
    with pytest.raises(github.GitHubSourceError, match="repository_not_found"):
        service.discover(saved["id"])


@pytest.mark.parametrize(
    "target,engine,runtime_tags,reason",
    [
        ("cp312-cp312-win_amd64", ">=3,<4", (), "runtime_missing"),
        (TAG, ">=3,<4", (), "runtime_missing"),
        (
            "cp312-cp312-win_amd64",
            ">=3,<4",
            ("cp314-cp314-win_amd64", TAG),
            "repository_python_abi_mismatch",
        ),
        ("cp312-cp312-win_arm64", ">=3,<4", (), "repository_platform_unavailable"),
        (
            "cp312-cp312-win_arm64",
            ">=3,<4",
            ("cp312-cp312-win_amd64", TAG),
            "repository_platform_unavailable",
        ),
        ("cp312-cp312-win_amd64", ">=4,<5", (), "incompatible_host"),
    ],
)
def test_repository_reports_why_zip_is_unavailable(
    repositories, tmp_path, monkeypatch, target, engine, runtime_tags, reason
):
    service, _, opener, publish = repositories
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr("platform.machine", lambda: "AMD64")
    runtime = (
        SimpleNamespace(target_tags=lambda: runtime_tags)
        if runtime_tags
        else IsolatedRuntime(tmp_path / "missing-runtime")
    )
    service.installer.runtime = lambda: runtime
    publish(OFFICIAL_URL, "1.0.0", target=target, engine=engine)
    (preview,) = service.preview(OFFICIAL_URL)["plugins"]
    (discovered,) = service.discover("official")["plugins"]
    assert preview == discovered
    assert (discovered["compatible"], discovered["reason"], discovered["asset"]) == (
        False,
        reason,
        None,
    )
    with pytest.raises(github.GitHubSourceError, match=reason):
        service.inspect("official", IDENTITY, "1.0.0")
    assert all("/contents/index.json" in call.args[0] for call in opener.call_args_list)


def test_repository_rechecks_runtime_after_download_and_preserves_portable_local_zip(
    repositories, tmp_path
):
    service, packages, opener, publish = repositories
    _, _, _, download = publish(OFFICIAL_URL, "1.0.0")
    preview = service.inspect("official", IDENTITY, "1.0.0")
    original_open = opener.side_effect

    def remove_runtime_during_download(request_url):
        if request_url == download:
            service.installer.runtime = lambda: IsolatedRuntime(tmp_path / "missing")
        return original_open(request_url)

    opener.side_effect = remove_runtime_during_download
    with pytest.raises(github.GitHubSourceError, match="runtime_missing"):
        service.install("official", IDENTITY, "1.0.0", preview["preview"])
    assert packages.list() == []
    service.installer.change.assert_not_called()
    local = tmp_path / "local.zip"
    local.write_bytes(package(version="1.0.0"))
    assert service.installer.install_zip(local)["version"] == "1.0.0"
    assert packages.list()[0]["source"] == {"kind": "local-zip"}


def test_repository_prefers_matching_sidecar_abi_to_portable_zip(repositories):
    service, _, _, publish = repositories
    native_tag = "cp314-cp314-win_amd64"
    service.installer.runtime = lambda: SimpleNamespace(
        target_tags=lambda: (native_tag, TAG)
    )
    _, portable, _, _ = publish(OFFICIAL_URL, "1.0.0")
    index, native, _, _ = publish(OFFICIAL_URL, "1.0.0", target=native_tag)
    index["plugins"][0]["assets"].insert(0, portable)
    (candidate,) = service.discover("official")["plugins"]
    assert candidate["compatible"] is True
    assert candidate["reason"] == ""
    assert candidate["asset"]["name"] == native["name"]


def test_repository_upgrade_confirms_legacy_and_cross_source_and_keeps_old_on_failure(
    repositories, tmp_path
):
    service, packages, opener, publish = repositories
    legacy = tmp_path / "legacy.zip"
    legacy.write_bytes(package(version="0.6.3"))
    with packages.prepare_zip(legacy) as prepared:
        original = packages.commit(prepared)
    url = f"https://github.com/{REPO}.git"
    _, expected, asset, download = publish(url, "1.0.0")
    chosen = service.save(url, service.preview(url)["preview"])["repository"]["id"]
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    assert preview["asset"] == {**expected, "size": asset["size"]}
    assert preview["requires_source_confirmation"] is True
    with pytest.raises(
        github.GitHubSourceError, match="repository_source_confirmation_required"
    ):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"])
    assert all(call.args[0] != download for call in opener.call_args_list)
    asset["updated_at"] = "changed"
    with pytest.raises(github.GitHubSourceError, match="repository_preview_changed"):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"], True)
    expected["sha256"] = "f" * 64
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    with pytest.raises(github.GitHubSourceError, match="asset_digest_mismatch"):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"], True)
    assert packages.resolve(IDENTITY)["active"] == original["active"]
    service.installer.change.assert_not_called()
    publish(url, "1.0.0")
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    assert (
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"], True)["version"]
        == "1.0.0"
    )
    publish(url, "1.1.0")
    preview = service.inspect(chosen, IDENTITY, "1.1.0")
    assert preview["requires_source_confirmation"] is False
    service.install(chosen, IDENTITY, "1.1.0", preview["preview"])
    with pytest.raises(github.GitHubSourceError, match="repository_version_not_newer"):
        service.inspect(chosen, IDENTITY, "1.1.0")
    publish(OFFICIAL_URL, "2.0.0")
    assert service.discover("official")["plugins"][0]["id"] == IDENTITY
    assert (
        service.inspect("official", IDENTITY, "2.0.0")["requires_source_confirmation"]
        is True
    )
    service.remove(chosen)
    (row,) = packages.list()
    assert row["source"]["repository_url"] == url and row["version"] == "1.1.0"
    assert row["source"]["release_verified"] is False


def test_repository_removed_while_downloading_cannot_commit(repositories):
    service, packages, opener, publish = repositories
    url = f"https://github.com/{REPO}.git"
    _, _, _, download = publish(url, "1.0.0")
    chosen = service.save(url, service.preview(url)["preview"])["repository"]["id"]
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    original_open = opener.side_effect

    def remove_during_download(request_url):
        if request_url == download:
            service.remove(chosen)
        return original_open(request_url)

    opener.side_effect = remove_during_download
    with pytest.raises(github.GitHubSourceError, match="repository_preview_changed"):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"])
    assert packages.list() == []
    service.installer.change.assert_not_called()


def test_repository_managed_package_matches_target_and_requires_runtime(repositories):
    service, packages, _, publish = repositories
    url = f"https://github.com/{REPO}.git"
    publish(url, "1.0.0", managed=True, code=False)
    chosen = service.save(url, service.preview(url)["preview"])["repository"]["id"]
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    with pytest.raises(github.GitHubSourceError, match="environment_code_missing"):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"])
    publish(url, "1.0.0", managed=True, target="cp399-cp399-other_arch")
    with pytest.raises(
        github.GitHubSourceError, match="repository_platform_unavailable"
    ):
        service.inspect(chosen, IDENTITY, "1.0.0")
    publish(url, "1.0.0", managed=True)
    preview = service.inspect(chosen, IDENTITY, "1.0.0")
    with pytest.raises(ValueError, match="environment_runtime_missing"):
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"])
    assert packages.list() == []
    service.installer.change.assert_not_called()

    environments = Mock()
    environments.active.side_effect = github.GitHubSourceError("environment_not_ready")
    generation = "a" * 32
    environments.candidate.return_value = nullcontext((Path(generation), {}))
    service.installer.runtime = lambda: SimpleNamespace(
        target_tags=lambda: (TAG,), environments=lambda: environments
    )
    assert (
        service.install(chosen, IDENTITY, "1.0.0", preview["preview"])["version"]
        == "1.0.0"
    )
    environments.candidate.assert_called_once()
    active = packages.resolve(IDENTITY)["active"]
    assert packages.environment_base(IDENTITY, active) == generation
    service.installer.validate_payload.assert_not_called()


@pytest.mark.parametrize(
    "schema_version,version,source_kind",
    [
        (1, "0.6.3", None),
        (2, "0.7.0", "local-zip"),
        (2, "nightly", "github-release"),
        (2, "0.6.3,<2.0", "github-release"),
        (2, 9, "github-release"),
        (1, None, None),
    ],
)
def test_real_legacy_installation_records_require_explicit_takeover(
    repositories, schema_version, version, source_kind
):
    service, packages, _, publish = repositories
    old = {"entry": "never_execute:create_plugin", "name": "旧插件"}
    if version is not None:
        old["version"] = version
    if schema_version == 2:
        old.update(schema_version=2, api_version=2, origin="installed")
    if source_kind is not None:
        old["source"] = {"kind": source_kind, "repo": __repository__}
    packages.state_path.parent.mkdir(parents=True)
    packages.state_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "plugins": {
                    IDENTITY: {"active": "old", "versions": {"old": old}},
                },
            }
        ),
        encoding="utf-8",
    )
    (packages.root / IDENTITY / "old").mkdir(parents=True)
    (row,) = packages.list()
    assert row["upgrade_required"] is True

    _, asset, _, _ = publish(OFFICIAL_URL, "1.0.0")
    with pytest.raises(
        github.GitHubSourceError, match="repository_source_confirmation_required"
    ):
        service.installer.install_github(None, asset["ref"], IDENTITY, asset["name"])
    assert packages.list()[0]["active"] == "old"

    preview = service.inspect("official", IDENTITY, "1.0.0")
    assert preview["requires_source_confirmation"] is True
    with pytest.raises(
        github.GitHubSourceError, match="repository_source_confirmation_required"
    ):
        service.install("official", IDENTITY, "1.0.0", preview["preview"])
    service.install("official", IDENTITY, "1.0.0", preview["preview"], True)
    assert packages.list()[0]["source"]["repository_url"] == OFFICIAL_URL
    assert packages.activate(IDENTITY, "old")["upgrade_required"] is True


def test_legacy_github_allows_same_source_upgrade_and_checks_commit_atomically(
    repositories, tmp_path
):
    service, packages, _, publish = repositories

    def install(version):
        _, asset, _, _ = publish(OFFICIAL_URL, version)
        return service.installer.install_github(
            None, asset["ref"], IDENTITY, asset["name"]
        )

    install("1.0.0")
    install("1.1.0")
    for version in ("1.0.0", "1.1.0"):
        with pytest.raises(
            github.GitHubSourceError, match="repository_version_not_newer"
        ):
            install(version)

    prior = tmp_path / "same-revision.zip"
    prior.write_bytes(package(version="1.1.0"))

    def change(*_):
        with packages.prepare_zip(prior) as prepared:
            packages.commit(prepared, source={"kind": "local-zip"})
        return nullcontext()

    service.installer.change.side_effect = change
    with pytest.raises(ValueError, match="repository_preview_changed"):
        install("1.2.0")
    (row,) = packages.list()
    assert row["version"] == "1.1.0" and row["source"] == {"kind": "local-zip"}
