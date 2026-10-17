import argparse
import importlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def _plugin():
    # 开发 CLI 只加载本插件，绝不读宿主安装目录。
    try:
        return importlib.import_module("ohmymeme_plugin_douyin")
    except ImportError as error:
        raise RuntimeError(
            "请安装独立抖音插件及其依赖，或将 plugins/source.douyin/src "
            "加入开发 Python 路径；CLI 不回退到宿主或用户安装的 ZIP"
        ) from error


def gen_random_str(length=126):
    # 与导入任务共用随机算法。
    return _plugin()._gen_random_str(length)


def gen_verify_fp():
    # 与导入任务共用指纹算法。
    return _plugin()._gen_verify_fp()


def sign_url(base_url, params, method="GET"):
    # 与导入任务共用签名及 URL 编码。
    return _plugin()._sign_url(base_url, params, method)


def build_session(cookie_str=""):
    # TLS 初始化只在显式运行 CLI 时发生。
    return _plugin()._build_session(cookie_str)


def get_ttwid(session):
    # 沿用插件网络协议。
    return _plugin()._get_ttwid(session)


def check_login(session):
    # 沿用登录状态和错误哨兵。
    return _plugin()._check_login(session)


def fetch_sticker_list(session, limit=10):
    # 达到上限不再请求下一页，不复制分页实现。
    if limit <= 0:
        return []
    result = _plugin().create_plugin()._fetch_sticker_list(session, limit=limit)
    return (result or [])[:limit]


def download_stickers(stickers, out_dir, session=None):
    # 仅命名和统计归 CLI，内容验证复用插件生产路径。
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plugin = _plugin()
    owns_session = session is None
    if owns_session:
        session = plugin._build_session("")
    ok, failed = 0, 0
    try:
        with TemporaryDirectory(prefix=".douyin-cli-", dir=out_dir) as staging:
            for item in stickers:
                try:
                    downloaded = Path(
                        plugin._download_sticker(
                            item["url"], staging, session, item["id"]
                        )
                    )
                    # 标识可能来自远端，不允许穿越输出目录。
                    name = str(item["id"])
                    allowed = (
                        "abcdefghijklmnopqrstuvwxyz"
                        "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                    )
                    if not name or any(c not in allowed for c in name):
                        raise ValueError("invalid sticker id")
                    downloaded.replace(
                        out_dir / ("sticker_" + name + downloaded.suffix)
                    )
                    ok += 1
                except Exception:
                    failed += 1
    finally:
        if owns_session:
            session.close()
    return ok, failed


def main():
    # 用户显式运行后才从命令行/环境/本地文件读取瞬时 Cookie。
    parser = argparse.ArgumentParser(
        description="抖音自定义表情下载（独立插件开发工具）"
    )
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--out", default=str(Path.home() / "Downloads/testD"))
    parser.add_argument("--cookie", default="")
    args = parser.parse_args()
    cookie = args.cookie or os.getenv("DY_COOKIE", "")
    if not cookie and Path("cookie.txt").is_file():
        cookie = Path("cookie.txt").read_text(encoding="utf-8").strip()
    if not cookie:
        parser.error("请通过 --cookie、DY_COOKIE 或 cookie.txt 提供 Cookie")
    session = build_session(cookie)
    cookie = ""
    try:
        if not check_login(session):
            raise SystemExit("登录失败，请更新 Cookie")
        stickers = fetch_sticker_list(session, args.limit)
        ok, failed = download_stickers(stickers, args.out, session)
        print(f"成功 {ok}，失败 {failed}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
