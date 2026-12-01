"""网络请求辅助：本地地址绕过环境代理。

背景（2026-10-23 实证）：开发机/沙箱环境常带有全局 HTTP_PROXY/HTTPS_PROXY
（本机 WorkBuddy 沙箱代理 127.0.0.1:<port>）。requests 默认 trust_env=True
会把这些代理应用到**所有**请求——包括访问本机 Ollama（localhost:11434）。
代理转发本地长请求（LLM 生成）显著变慢，实测聊天链路 16s 钳制超时被杀，
整轮降级规则引擎；母稿流水线 300s 超时勉强扛住但白白多等。

规则：目标 host 是 localhost/127.0.0.1/::1 时返回 {"http": None,
"https": None}（requests 语义：显式禁用代理，直连）；其余返回 None
（不干预，沿用环境代理配置）。
"""
from urllib.parse import urlparse

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def local_direct_proxies(url: str):
    """本地地址返回"禁用代理"的 proxies 字典；远程地址返回 None（沿用环境）。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None
    if host in _LOCAL_HOSTS:
        return {"http": None, "https": None}
    return None
