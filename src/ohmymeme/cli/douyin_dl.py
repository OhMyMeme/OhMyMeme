"""
抖音表情包下载器 — 源码开发测试入口
下载前 N 个表情包到指定目录，不转换格式。
需让 plugins/source.douyin/src 下的 ohmymeme_plugin_douyin 及其依赖可导入；
仅在显式调用本 CLI 功能时加载，不使用用户插件 ZIP 的 worker 运行路径。

用法:
  python -m ohmymeme.cli.douyin_dl
  python -m ohmymeme.cli.douyin_dl --limit 5
  python -m ohmymeme.cli.douyin_dl --out /tmp/emojis
  python -m ohmymeme.cli.douyin_dl --cookie "..."
"""

import argparse
import importlib
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def _plugin():
    # 开发入口惰性加载源码插件，不接入宿主插件安装或运行时装配
    try:
        return importlib.import_module("ohmymeme_plugin_douyin")
    except ImportError as error:
        raise RuntimeError(
            "开发 CLI 需要可导入的 ohmymeme_plugin_douyin 及其依赖；"
            "请将 plugins/source.douyin/src 加入 PYTHONPATH。"
            "此入口不读取用户安装的插件 ZIP。"
        ) from error


def gen_random_str(length: int = 126) -> str:
    # 复用插件随机串生成器，保持旧参数与返回值
    return _plugin()._gen_random_str(length)


def gen_verify_fp() -> str:
    # 指纹算法仅由插件维护
    return _plugin()._gen_verify_fp()


def sign_url(base_url: str, params: dict, method: str = "GET") -> str:
    # URL 编码和签名均交给插件实现
    return _plugin()._sign_url(base_url, params, method)


def build_session(cookie_str=""):
    # 初始化 Cookie 与 TLS 会话的唯一实现位于插件
    return _plugin()._build_session(cookie_str)


def get_ttwid(session):
    # 保留开发调用入口，不复制请求逻辑
    return _plugin()._get_ttwid(session)


def check_login(session):
    # 登录检查沿用插件协议与失败哨兵
    return _plugin()._check_login(session)


def fetch_sticker_list(session, limit=10):
    # 插件负责有界分页；CLI 只裁剪下载候选，不另建分页协议实现
    print("\n拉取表情列表...")
    if limit <= 0:
        return []
    stickers = _plugin().create_plugin()._fetch_sticker_list(session, limit=limit)
    if stickers is None:
        print("  403: 签名验证失败或需要登录 Cookie")
        return []
    selected = stickers[:limit]
    print(f"  共找到 {len(selected)} 个表情（限制 {limit}）")
    return selected


def download_stickers(stickers, out_dir, session=None):
    # 复用插件下载与校验，CLI 仅维护输出命名和计数
    out_dir.mkdir(parents=True, exist_ok=True)
    plugin = _plugin()
    owns_session = session is None
    if owns_session:
        session = plugin._build_session("")
    ok = 0
    fail = 0
    print(f"\n下载到: {out_dir}")
    try:
        with TemporaryDirectory(prefix=".douyin-cli-", dir=out_dir) as staging:
            for i, item in enumerate(stickers, 1):
                try:
                    downloaded = Path(
                        plugin._download_sticker(
                            item["url"], staging, session, item["id"]
                        )
                    )
                    fname = f"sticker_{item['id']}{downloaded.suffix}"
                    size_kb = downloaded.stat().st_size / 1024
                    downloaded.replace(out_dir / fname)
                    ok += 1
                    print(f"  [{i}/{len(stickers)}] {fname} ({size_kb:.1f} KB)")
                except Exception as error:
                    fail += 1
                    print(f"  [{i}/{len(stickers)}] {item['id']} FAILED: {error}")
    finally:
        if owns_session:
            session.close()
    return ok, fail


def main():
    # 保留下载上限、输出目录与 Cookie 的命令行使用方式
    parser = argparse.ArgumentParser(description="抖音表情包下载（测试用）")
    parser.add_argument("--limit", type=int, default=10, help="下载数量上限")
    default_out = str(Path.home() / "Downloads" / "testD")
    parser.add_argument("--out", type=str, default=default_out, help="输出目录")
    parser.add_argument("--cookie", type=str, default="", help="抖音 Cookie")
    args = parser.parse_args()

    print("=" * 50)
    print("  抖音表情包下载器 (测试)")
    print("=" * 50)

    cookie = args.cookie or os.getenv("DY_COOKIE", "")
    if not cookie and Path("cookie.txt").exists():
        cookie = Path("cookie.txt").read_text().strip()
        print("从 cookie.txt 读取 Cookie")

    if not cookie:
        print("\n未提供 Cookie，请先登录抖音网页版")
        print("  方式 1: --cookie 'sessionid=xxx; ...'")
        print("  方式 2: export DY_COOKIE='sessionid=xxx; ...'")
        print("  方式 3: 在当前目录创建 cookie.txt 并粘贴 Cookie")
        sys.exit(1)

    session = build_session(cookie)
    try:
        print("\n检查登录状态...")
        if not check_login(session):
            print("  登录检查失败：Cookie 可能已过期")
            response = input("  是否继续？(y/N) ").strip().lower()
            if response != "y":
                sys.exit(1)
        else:
            print("  登录有效")

        stickers = fetch_sticker_list(session, limit=args.limit)
        if not stickers:
            print("\n未获取到任何表情包")
            sys.exit(1)

        out_dir = Path(args.out)
        ok, fail = download_stickers(stickers, out_dir, session=session)
        print(f"\n完成: 成功 {ok}, 失败 {fail}")
        print(f"输出: {out_dir}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
