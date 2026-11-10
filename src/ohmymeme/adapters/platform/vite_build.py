"""源码模式下的前端产物检查与构建。"""

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def ensure_vue_frontend():
    # 冻结包不运行开发工具；源码根从当前适配器位置向上解析。
    if getattr(sys, "frozen", False):
        return
    root = Path(__file__).resolve().parents[4]
    dist_js = root / "src" / "webui" / "dist" / "ohmymeme.js"
    settings_js = root / "src" / "webui" / "dist" / "settings-vue.js"
    if not (root / "package.json").exists():
        return
    if dist_js.exists() and settings_js.exists():
        return
    try:
        npx = "npx.cmd" if os.name == "nt" else "npx"
        if not dist_js.exists():
            subprocess.run(
                [npx, "vite", "build"], cwd=str(root), check=False, timeout=600
            )
        if not settings_js.exists():
            subprocess.run(
                [npx, "vite", "build", "--config", "vite.settings.config.ts"],
                cwd=str(root),
                check=False,
                timeout=600,
            )
    except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        logger.warning("Vue 自动编译失败")
