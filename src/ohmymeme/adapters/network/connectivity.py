import time

from .fetch_policy import FetchError


def check_connectivity(policy):
    # 复用容器受控网络策略，保留固定站点与连接延时结果。
    for url in ("https://baidu.com/", "https://www.baidu.com/"):
        try:
            started = time.time()
            policy.probe(url)
            latency = int((time.time() - started) * 1000)
            return {"ok": True, "latency": f"{latency}ms"}
        except (FetchError, OSError):
            continue
    return {"ok": False, "latency": ""}
