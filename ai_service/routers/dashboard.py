"""可视化面板静态页面路由

由原 main.py 拆分而来，对应"可视化面板入口"业务域：
- GET /dashboard                     重定向到 /dashboard/
- GET /dashboard/{full_path:path}    提供可视化面板静态文件
"""

from fastapi import APIRouter

router = APIRouter()


@router.get("/dashboard", include_in_schema=False)
async def dashboard_page():
    """重定向到可视化面板"""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/dashboard/")


@router.get("/dashboard/{full_path:path}", include_in_schema=False)
async def serve_dashboard(full_path: str):
    """提供可视化面板静态文件

    安全说明：必须用 realpath 归一化后再做「边界 + 分隔符」校验。
    早期实现只做 `file_path.startswith(dashboard_dir)` 的前缀判断，而
    `os.path.join` 不会折叠 `..`，因此 `/dashboard/..%2f.env` 会解析成
    `dashboard/../.env` —— 该字符串仍以 dashboard_dir 为前缀（校验通过），
    且文件真实存在，导致任意文件被读取（目录穿越）。
    """
    import os as _os
    from fastapi.responses import RedirectResponse, HTMLResponse, FileResponse

    # 本模块位于 routers/ 子目录，dashboard 静态目录基准为 ai_service/
    dashboard_dir = _os.path.realpath(
        _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), "dashboard")
    )

    def _within(base: str, target: str) -> bool:
        """target 是否严格位于 base 目录内（或等于 base）"""
        return target == base or target.startswith(base + _os.sep)

    # 归一化请求路径：去绝对路径前缀、折叠 .. 与 .
    rel = (full_path or "index.html").replace("\\", "/").lstrip("/")
    candidate = _os.path.realpath(_os.path.join(dashboard_dir, rel))

    # 越界或不存在 → 一律回落到面板首页（不泄露文件是否存在的信息）
    if not _within(dashboard_dir, candidate) or not _os.path.isfile(candidate):
        index_path = _os.path.join(dashboard_dir, "index.html")
        if not _os.path.isfile(index_path):
            return RedirectResponse(url="/dashboard/")
        candidate = index_path

    ext = _os.path.splitext(candidate)[1].lower()
    media_types = {".html": "text/html", ".js": "application/javascript", ".css": "text/css",
                   ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml",
                   ".json": "application/json"}

    if ext == ".html":
        with open(candidate, "r", encoding="utf-8") as f:
            return HTMLResponse(f.read())
    return FileResponse(candidate, media_type=media_types.get(ext, "application/octet-stream"))
