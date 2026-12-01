# -*- coding: utf-8 -*-
"""抓取《中国食物成分表标准版（第6版）》结构化数据（CFCD）。

数据源
--------------------------------------------------------------------------
``github.com/Sanotsu/china-food-composition-data`` —— 把第 6 版"能量和食物
一般营养成分"表格 OCR 成 JSON，由两个视觉模型（qwen3.8-max / kimi-k3）
交叉识别 + 本地恒等式校验 + 人工定点复核，共 1677 条、61 个类别。

本项目用它做两件事：
  1. 替换线上 ``health.db.food`` 里的脏数值（牛奶蛋白 16.2g 之类）
  2. 扩充 ``kb_food`` 知识库（原本只有 22 条 GI 表）

⚠️ 网络通道的坑（2026-10-18 实测）
--------------------------------------------------------------------------
本机 shell / Python **直连 raw.githubusercontent.com 与 cdn.jsdelivr.net
都会 SSL 失败**（只有 pypi / api.nal.usda.gov / api.github.com 通）。
所以这里走 **GitHub Contents API**（``api.github.com``），返回 base64 内容。
代价是**未认证限流 60 次/小时**，而类别文件正好 60 个 —— 因此：
  * 已下载的文件**跳过**（断点续跑，重跑不会浪费配额）
  * 文件名硬编码，省掉列目录那次调用
  * 撞到 403 就停，等配额恢复后重跑即可

用法：
    python scripts/fetch_cfcd.py            # 断点续跑
    python scripts/fetch_cfcd.py --force    # 全量重下
"""

import argparse
import base64
import io
import json
import os
import sys
import time
import urllib.parse

import requests

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(PROJ_ROOT, "data", "cfcd")

OWNER = "Sanotsu"
REPO = "china-food-composition-data"
BRANCH = "main"
SUBDIR = "json_data_v3_20260825_qwen38max_kimi_k3_fixed"   # 能量已矫正版

FILES = [
    "merged_谷类及其制品-稻米.json", "merged_谷类及其制品-小麦.json",
    "merged_谷类及其制品-玉米.json", "merged_谷类及其制品-大麦.json",
    "merged_谷类及其制品-小米黄米.json", "merged_谷类及其制品-其他.json",
    "merged_薯类淀粉及其制品-薯类.json", "merged_薯类淀粉及其制品-淀粉类.json",
    "merged_干豆类及其制品-大豆.json", "merged_干豆类及其制品-绿豆.json",
    "merged_干豆类及其制品-赤豆.json", "merged_干豆类及其制品-芸豆.json",
    "merged_干豆类及其制品-蚕豆.json", "merged_干豆类及其制品-其他.json",
    "merged_蔬菜类及其制品-嫩茎叶花菜类.json",
    "merged_蔬菜类及其制品-根菜类.json",
    "merged_蔬菜类及其制品-茄果瓜菜类.json",
    "merged_蔬菜类及其制品-葱蒜类.json",
    "merged_蔬菜类及其制品-鲜豆类.json",
    "merged_蔬菜类及其制品-水生蔬菜类.json",
    "merged_蔬菜类及其制品-野生蔬菜类.json",
    "merged_蔬菜类及其制品-薯芋类.json",
    "merged_菌藻类-菌类.json", "merged_菌藻类-藻类.json",
    "merged_水果类及其制品-仁果类.json", "merged_水果类及其制品-柑橘类.json",
    "merged_水果类及其制品-核果类.json", "merged_水果类及其制品-浆果类.json",
    "merged_水果类及其制品-热带亚热带水果.json",
    "merged_水果类及其制品-瓜果类.json",
    "merged_坚果种子类-树坚果.json", "merged_坚果种子类-种子.json",
    "merged_畜肉类及其制品-猪.json", "merged_畜肉类及其制品-牛.json",
    "merged_畜肉类及其制品-羊.json", "merged_畜肉类及其制品-其他.json",
    "merged_畜肉类及其制品-马.json", "merged_畜肉类及其制品-驴.json",
    "merged_禽肉类及其制品-鸡.json", "merged_禽肉类及其制品-鸭.json",
    "merged_禽肉类及其制品-鹅.json", "merged_禽肉类及其制品-火鸡.json",
    "merged_禽肉类及其制品-其他.json",
    "merged_乳类及其制品-液态乳.json", "merged_乳类及其制品-奶粉.json",
    "merged_乳类及其制品-酸奶.json", "merged_乳类及其制品-奶酪.json",
    "merged_乳类及其制品-奶油.json", "merged_乳类及其制品-其他.json",
    "merged_蛋类及其制品-鸡蛋.json", "merged_蛋类及其制品-鸭蛋.json",
    "merged_蛋类及其制品-鹅蛋.json", "merged_蛋类及其制品-鹌鹑蛋.json",
    "merged_鱼虾蟹贝类-其他.json", "merged_鱼虾蟹贝类-虾.json",
    "merged_鱼虾蟹贝类-蟹.json", "merged_鱼虾蟹贝类-贝.json",
    "merged_植物油-植物油.json", "merged_动物油脂类-动物油脂.json",
    "merged_其他类-其他.json",
]

HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"}


def _url(filename: str) -> str:
    path = f"{SUBDIR}/{filename}"
    return (f"https://api.github.com/repos/{OWNER}/{REPO}/contents/"
            + urllib.parse.quote(path))


def fetch_one(filename: str, force: bool = False) -> str:
    """下载单个类别文件；返回状态：ok / skip / ratelimit / error。"""
    out = os.path.join(OUT_DIR, filename)
    if os.path.exists(out) and not force:
        return "skip"
    try:
        r = requests.get(_url(filename), timeout=30, headers=HEADERS)
        if r.status_code == 403:
            return "ratelimit"
        if r.status_code != 200:
            return f"error:{r.status_code}"
        payload = r.json()
        raw = base64.b64decode(payload["content"]).decode("utf-8")
        json.loads(raw)                      # 校验能解析，避免写入坏文件
        with io.open(out, "w", encoding="utf-8") as f:
            f.write(raw)
        return "ok"
    except Exception as e:
        return f"error:{type(e).__name__}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略已存在的文件，重新下载")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    stats = {"ok": 0, "skip": 0, "ratelimit": 0, "error": 0}
    for i, fn in enumerate(FILES, 1):
        st = fetch_one(fn, args.force)
        key = st if st in stats else "error"
        stats[key] += 1
        tag = {"ok": "↓", "skip": "·", "ratelimit": "⏸", "error": "✗"}[key]
        print(f"  {tag} [{i:2d}/{len(FILES)}] {fn} {st if st not in stats else ''}",
              flush=True)
        if st == "ratelimit":
            print("\n撞到 GitHub 未认证限流（60 次/小时）。"
                  "已下载的部分会保留，稍后重跑本脚本可续传。", flush=True)
            break
        time.sleep(0.3)                      # 温和一点，别把配额打爆

    print(f"\n下载 {stats['ok']} / 跳过 {stats['skip']} / "
          f"限流 {stats['ratelimit']} / 失败 {stats['error']}")
    print(f"输出目录：{OUT_DIR}")


if __name__ == "__main__":
    main()
