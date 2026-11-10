import json
import logging
import os
import platform
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ohmymeme import __version__
from ohmymeme.adapters.network.fetch_policy import FetchPolicy
from ohmymeme.domain.update import parse_release, parse_version

logger = logging.getLogger(__name__)
LATEST = "https://api.github.com/repos/OhMyMeme/OhMyMeme/releases/latest"
LIST = "https://api.github.com/repos/OhMyMeme/OhMyMeme/releases?per_page=5"
MIRRORS = (
    "https://github.dpik.top/",
    "https://gh.dpik.top/",
    "https://gh-proxy.org/",
    "https://proxy.starsfire.top/-----",
)
MAX_UPDATE_BYTES = 512 * 1024 * 1024


def macos_arch():
    # 统一 macOS 发布资产的架构名称。
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"


def default_asset_name():
    # URL 无文件名时沿用原有平台默认名。
    if platform.system() == "Linux":
        return f"OhMyMeme-v{__version__}-x86_64.AppImage"
    if platform.system() == "Darwin":
        return f"OhMyMeme-v{__version__}-{macos_arch()}.dmg"
    return "OhMyMeme-setup.exe"


class ReleaseClient:
    # 网络操作共用已有 fetch policy，不直接调用 urllib。
    def __init__(self, policy=None):
        self.policy = policy or FetchPolicy()

    def _targets(self, url):
        return [*(prefix + url for prefix in MIRRORS), url]

    def fetch_json(self, url):
        # 等待全部请求排空，避免后台连接脱离拥有者。
        with ThreadPoolExecutor(max_workers=len(MIRRORS) + 1) as pool:
            futures = [
                pool.submit(
                    self.policy.fetch_bytes, target, headers={"User-Agent": "OhMyMeme"}
                )
                for target in self._targets(url)
            ]
            last = None
            for future in as_completed(futures):
                try:
                    value = future.result()
                    for pending in futures:
                        pending.cancel()
                    return json.loads(value.decode("utf-8"))
                except Exception as error:
                    last = error
            raise last or RuntimeError("all urls failed")

    def check_latest(self):
        # latest 失败后仅回退到最近五个 release。
        def parse(value):
            return parse_release(value, platform.system(), macos_arch())

        selected = None
        try:
            selected = parse(self.fetch_json(LATEST))
        except Exception as error:
            logger.warning("check update (latest) failed: %s", error)
        if selected is None:
            try:
                releases = self.fetch_json(LIST)
            except Exception as error:
                logger.warning("check update failed (list): %s", error)
                return {
                    "latest": "",
                    "download_url": "",
                    "has_update": False,
                    "notes": "",
                    "error": "无法连接到 GitHub，请检查网络设置",
                }, {}
            if not isinstance(releases, list) or not releases:
                return {
                    "latest": "",
                    "download_url": "",
                    "has_update": False,
                    "notes": "",
                    "error": "no releases",
                }, {}
            candidates = [item for release in releases if (item := parse(release))]
            selected = max(candidates, key=lambda item: item[1], default=None)
        if selected is None:
            return {
                "latest": "",
                "download_url": "",
                "has_update": False,
                "notes": "",
                "error": "",
            }, {}
        tag, version, url, notes, digest = selected
        return {
            "latest": tag,
            "download_url": url,
            "has_update": version > parse_version(__version__),
            "notes": notes,
            "error": "",
        }, ({url: digest} if digest else {})

    def download(self, url, dest, progress, expected_sha256, cancelled):
        # 各镜像使用独占临时文件，完成排空后统一清理。
        import tempfile

        dest = Path(dest)
        with tempfile.TemporaryDirectory(
            prefix="update-mirrors-", dir=dest.parent
        ) as directory:

            def attempt(target, index):
                def report(done, total):
                    if cancelled():
                        raise RuntimeError("cancelled")
                    progress(done // 8192, 8192, total)

                path = Path(directory) / str(index)
                self.policy.download_to(
                    target,
                    path,
                    headers={"User-Agent": "OhMyMeme"},
                    progress=report,
                    expected_sha256=expected_sha256,
                    max_bytes=MAX_UPDATE_BYTES,
                )
                return path

            with ThreadPoolExecutor(max_workers=len(MIRRORS) + 1) as pool:
                futures = [
                    pool.submit(attempt, target, index)
                    for index, target in enumerate(self._targets(url))
                ]
                winner = None
                last = None
                for future in as_completed(futures):
                    try:
                        path = future.result()
                        if winner is None and not cancelled():
                            winner = path
                            for pending in futures:
                                pending.cancel()
                    except Exception as error:
                        last = error
                if winner is None:
                    raise last or RuntimeError(
                        "cancelled" if cancelled() else "all urls failed"
                    )
                if cancelled():
                    raise RuntimeError("cancelled")
                os.replace(winner, dest)
