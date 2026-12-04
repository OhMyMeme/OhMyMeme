import hashlib
import os
import threading
from pathlib import Path

from ohmymeme.adapters.network import releases
from ohmymeme.adapters.platform import update_installer
from ohmymeme.application.update.service import UpdateService
from ohmymeme.domain.update import parse_release


def test_release_requires_digest_to_download():
    url = "https://public.example/release.exe"
    parsed = parse_release(
        {
            "tag_name": "v1.0",
            "assets": [{"name": "release.exe", "browser_download_url": url}],
        },
        "Windows",
        "x86_64",
    )
    assert parsed[2] == url and parsed[4] == ""
    updater = UpdateService(
        lambda: ({}, {}), lambda *_: None, lambda *_: False, lambda: "x"
    )
    assert not updater.start_download(url)


def test_release_fallback_chooses_highest_stable_and_preserves_digest(monkeypatch):
    monkeypatch.setattr(releases.platform, "system", lambda: "Windows")
    client = releases.ReleaseClient()

    def fetch(url):
        if url == releases.LATEST:
            raise OSError("offline")
        return [
            {
                "tag_name": "v3.0",
                "prerelease": True,
                "assets": [{"name": "x.exe", "browser_download_url": "x"}],
            },
            {
                "tag_name": "v2.0",
                "assets": [
                    {
                        "name": "x.exe",
                        "browser_download_url": "good",
                        "digest": "sha256:" + "a" * 64,
                    }
                ],
            },
            {
                "tag_name": "v1.0",
                "assets": [{"name": "x.exe", "browser_download_url": "old"}],
            },
        ]

    monkeypatch.setattr(client, "fetch_json", fetch)
    result, hashes = client.check_latest()
    assert result["latest"] == "2.0"
    assert result["download_url"] == "good"
    assert hashes == {"good": "a" * 64}


def test_windows_release_prefers_setup_and_uses_its_digest(monkeypatch):
    monkeypatch.setattr(releases.platform, "system", lambda: "Windows")
    client = releases.ReleaseClient()
    installer = "https://public.example/OhMyMeme-v2.0-setup.exe"
    monkeypatch.setattr(
        client,
        "fetch_json",
        lambda _url: {
            "tag_name": "v2.0",
            "assets": [
                {
                    "name": "ffmpeg.exe",
                    "browser_download_url": "https://public.example/ffmpeg.exe",
                    "digest": "sha256:" + "a" * 64,
                },
                {"name": "broken-setup.exe", "browser_download_url": ""},
                {
                    "name": "OhMyMeme-v2.0-setup.exe",
                    "browser_download_url": installer,
                    "digest": "sha256:" + "b" * 64,
                },
            ],
        },
    )
    result, hashes = client.check_latest()
    assert result["download_url"] == installer
    assert hashes == {installer: "b" * 64}


def test_download_and_install_uses_verified_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ohmymeme.application.update.service.tempfile.gettempdir", lambda: str(tmp_path)
    )
    url = "https://public.example/release.exe"
    digest = hashlib.sha256(b"trusted").hexdigest()
    calls = []

    def download(_url, dest, progress, expected, cancelled):
        assert expected == digest and not cancelled()
        progress(1, 1, 1)
        Path(dest).write_bytes(b"trusted")

    updater = UpdateService(
        lambda: ({}, {}),
        download,
        lambda path, expected: calls.append((path, expected)) or True,
        lambda: "x",
    )
    updater._hashes[url] = digest
    assert updater.download_and_install(url) == {"ok": True, "error": ""}
    assert calls == [(str(tmp_path / "release.exe"), digest)]
    assert updater.shutdown(1)


def test_download_mismatched_hash_is_not_published(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ohmymeme.application.update.service.tempfile.gettempdir", lambda: str(tmp_path)
    )
    url = "https://public.example/release.exe"
    done = threading.Event()

    def download(_url, dest, _progress, _expected, _cancelled):
        Path(dest).write_bytes(b"untrusted")
        done.set()

    updater = UpdateService(lambda: ({}, {}), download, lambda *_: False, lambda: "x")
    updater._hashes[url] = hashlib.sha256(b"trusted").hexdigest()
    assert updater.start_download(url)
    assert done.wait(2)
    assert updater.shutdown(2)
    assert updater.get_download_progress()["status"] == "error"
    assert not (tmp_path / "release.exe").exists()


def test_installer_requires_verified_hash(tmp_path, monkeypatch):
    path = tmp_path / "release.exe"
    path.write_bytes(b"trusted")
    started = []
    monkeypatch.setattr(update_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(update_installer.os, "startfile", started.append, raising=False)
    assert not update_installer.run_installer(str(path))
    assert update_installer.run_installer(
        str(path), hashlib.sha256(b"trusted").hexdigest()
    )
    assert started == [str(path)]


def test_network_download_uses_update_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(releases, "MIRRORS", ())
    seen = []

    class Policy:
        def download_to(self, url, destination, **kwargs):
            seen.append(kwargs["max_bytes"])
            destination.write_bytes(b"fixture")

    client = releases.ReleaseClient(Policy())
    client.download(
        "https://example.invalid/x",
        tmp_path / "x",
        lambda *_: None,
        "a" * 64,
        lambda: False,
    )
    assert seen == [releases.MAX_UPDATE_BYTES]
    assert seen[0] > 20 * 1024 * 1024


def test_linux_installer_uses_appimage_fallback(tmp_path, monkeypatch):
    path = tmp_path / "app.AppImage"
    path.write_bytes(b"trusted")
    calls = []
    monkeypatch.setattr(update_installer.platform, "system", lambda: "Linux")
    monkeypatch.setattr(update_installer, "needs_appimage_fallback", lambda _path: True)
    monkeypatch.setattr(
        update_installer.subprocess,
        "Popen",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    assert update_installer.run_installer(
        str(path), hashlib.sha256(b"trusted").hexdigest()
    )
    assert calls[0][0][0] == [str(path), "--appimage-extract-and-run"]
    assert calls[0][1]["shell"] is False


def test_macos_dmg_installer_runs_attach_copy_and_detach(tmp_path, monkeypatch):
    mount = "/Volumes/Fixture"
    calls = []

    class Result:
        returncode = 0
        stdout = "disk " + mount
        stderr = ""

    monkeypatch.setattr(update_installer.os.path, "isdir", lambda path: path == mount)
    monkeypatch.setattr(update_installer.os, "listdir", lambda _: ["Fixture.app"])
    monkeypatch.setattr(
        update_installer.subprocess,
        "run",
        lambda args, **kwargs: calls.append(args) or Result(),
    )
    monkeypatch.setattr(
        update_installer.subprocess, "Popen", lambda args, **kwargs: calls.append(args)
    )
    assert update_installer.install_dmg_macos(str(tmp_path / "app.dmg"))
    assert calls == [
        ["hdiutil", "attach", str(tmp_path / "app.dmg"), "-nobrowse"],
        [
            "ditto",
            os.path.join(mount, "Fixture.app"),
            os.path.join("/Applications", "Fixture.app"),
        ],
        ["hdiutil", "detach", mount],
        ["open", "/Applications"],
    ]


def test_shutdown_waits_for_download_even_after_cancellation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ohmymeme.application.update.service.tempfile.gettempdir", lambda: str(tmp_path)
    )
    started, release = threading.Event(), threading.Event()

    def download(_url, _dest, _progress, _expected, cancelled):
        started.set()
        release.wait(3)
        assert cancelled()
        raise RuntimeError("cancelled")

    updater = UpdateService(lambda: ({}, {}), download, lambda *_: False, lambda: "x")
    updater._hashes["https://example.invalid/x"] = "a" * 64
    assert updater.start_download("https://example.invalid/x")
    assert started.wait(1)
    assert not updater.shutdown(0)
    release.set()
    assert updater.shutdown(2)
    assert updater.get_download_progress()["status"] == "error"
