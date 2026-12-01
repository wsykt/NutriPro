# -*- coding: utf-8 -*-
"""Xiaomi-OCR-0 本地探针：把一页 PDF 交给视觉语言模型，看它能不能补上
PyMuPDF 抽不出来的结构（行值配对、单位、脚注条件）。

定位
----
**交叉核查工具，不是主链路。** PyMuPDF 仍是抽取主干：
它给出确定性的 bbox/单元格/字符，可复核、可复现。
这个模型给的是"候选结构"，可能推断、可能补全，所以：

1. 抽取任务一律要求「只转录可见内容，不确定就留空」；
2. 问答（VQA）与转录分开，**模型答案不能反过来当原文正确的证明**；
3. 输出标记 `ai_assisted`，人工复核后才可采纳。

已知前提（官方 README）
-----------------------
- 文档解析基准用的是**两阶段流程**（+ PaddleX/PP-DocLayoutV3，阈值 0.25），
  不能把那个成绩直接当成"单模型整页输入"的效果；
- 0.8B 不代表本机速度合适 —— 本机 torch 是 CPU 版，实测会慢。

用法
----
    # 整页转 Markdown
    python scripts/xiaomi_ocr_probe.py --pdf <原件> --page 70 --task parse

    # 只抽字段（JSON）
    python scripts/xiaomi_ocr_probe.py --pdf <原件> --page 70 --task kie \
        --fields "活动名称,代谢当量"

    # 就图问答
    python scripts/xiaomi_ocr_probe.py --pdf <原件> --page 70 --task vqa \
        --question "表中每一项活动对应的代谢当量是多少？"
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pymupdf

def _model_dir() -> Path:
    """按几个常见位置找权重，避免"必须从某个目录启动"。"""
    here = Path(__file__).resolve()
    cands = [Path('models/Xiaomi-OCR-0'),
             here.parents[1] / 'models/Xiaomi-OCR-0',      # ai_service/models
             here.parents[2] / 'models/Xiaomi-OCR-0',      # 项目根/models
             here.parents[3] / 'models/Xiaomi-OCR-0']
    for c in cands:
        if (c / 'config.json').is_file():
            return c.resolve()
    return cands[0]


MODEL_DIR = _model_dir()

# 抽取类提示词：**只转录可见内容**。
# 这一句是防"模型自行补全"的关键 —— 视觉语言模型倾向于把不完整表格
# 补成完整表格，那样得到的"结构化结果"不能当原文证据。
# 官方示例的提示词（英文，表格 OTSL、公式 LaTeX）。
# **不自己改写成中文**：模型是在这套指令上训的，换措辞可能掉质量。
# 末尾补一句"只转录可见内容"，这是防补全的约束，官方没写但我们需要。
PARSE_PROMPT = (
    'Extract all information from the main body of the document image and '
    'represent it in markdown format, ignoring headers and footers. Tables '
    'should be expressed in OTSL format, formulas in the document should be '
    'represented using LATEX format, and the parsing should be organized '
    'according to the reading order. '
    'Only transcribe what is visible; leave uncertain cells empty instead of guessing.'
)

KIE_PROMPT = (
    '从这一页文档中抽取字段，输出 JSON 数组，每个元素对应一行。'
    '字段：{fields}。'
    '只使用图片中可见的文字；某字段在图中看不到就填空字符串，不要推测。'
)


def render_page(pdf: Path, page_no: int, dpi: int, out: Path) -> Path:
    doc = pymupdf.open(str(pdf))
    try:
        page = doc[page_no - 1]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72))
        out.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out))
        return out
    finally:
        doc.close()


def load_model(dtype: str):
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    if not MODEL_DIR.is_dir():
        raise SystemExit(f'模型目录不存在：{MODEL_DIR}（先下载权重）')

    torch_dtype = {'float32': torch.float32,
                   'bfloat16': torch.bfloat16}[dtype]
    t0 = time.time()
    processor = AutoProcessor.from_pretrained(str(MODEL_DIR))
    model = AutoModelForImageTextToText.from_pretrained(
        str(MODEL_DIR), dtype=torch_dtype, low_cpu_mem_usage=True)
    model.eval()
    return model, processor, time.time() - t0


def run_one(model, processor, image: Path, prompt: str,
            max_new_tokens: int) -> Dict[str, Any]:
    import torch
    from PIL import Image

    img = Image.open(image).convert('RGB')
    messages = [{'role': 'user', 'content': [
        {'type': 'image', 'image': img},
        {'type': 'text', 'text': prompt},
    ]}]
    inputs = processor.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True,
        return_dict=True, return_tensors='pt')

    t0 = time.time()
    with torch.no_grad():
        out = model.generate(**inputs, max_new_tokens=max_new_tokens,
                             do_sample=False)
    gen = out[0][inputs['input_ids'].shape[-1]:]
    text = processor.decode(gen, skip_special_tokens=True)
    return {
        'text': text.strip(),
        'prompt_tokens': int(inputs['input_ids'].shape[-1]),
        'output_tokens': int(gen.shape[-1]),
        'seconds': round(time.time() - t0, 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='Xiaomi-OCR-0 单页探针')
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--page', type=int, required=True)
    ap.add_argument('--task', default='parse', choices=['parse', 'kie', 'vqa'])
    ap.add_argument('--fields', default='', help='kie 任务的字段，逗号分隔')
    ap.add_argument('--question', default='', help='vqa 任务的问题')
    ap.add_argument('--dpi', type=int, default=200)
    ap.add_argument('--max-new-tokens', type=int, default=2048)
    ap.add_argument('--dtype', default='float32', choices=['float32', 'bfloat16'])
    ap.add_argument('--out', help='把结果写成 json')
    ap.add_argument('--image-out', help='保留渲染的 PNG')
    args = ap.parse_args()

    pdf = Path(args.pdf)
    if not pdf.is_file():
        print(f'PDF 不存在：{pdf}', file=sys.stderr)
        return 2

    img = Path(args.image_out or
               f'test_results/ocr-probe/{pdf.stem[:18]}-p{args.page}.png')
    render_page(pdf, args.page, args.dpi, img)

    if args.task == 'parse':
        prompt = PARSE_PROMPT
    elif args.task == 'kie':
        prompt = KIE_PROMPT.format(fields=args.fields or '活动名称,数值')
    else:
        if not args.question:
            print('vqa 任务需要 --question', file=sys.stderr)
            return 2
        prompt = args.question + '（只依据图片中可见的文字回答，看不到就说看不到。）'

    model, processor, load_s = load_model(args.dtype)
    r = run_one(model, processor, img, prompt, args.max_new_tokens)

    out = {
        'model': 'xiaomi-research/Xiaomi-OCR-0',
        'task': args.task, 'pdf': str(pdf), 'page': args.page,
        'dpi': args.dpi, 'dtype': args.dtype,
        'image': str(img), 'prompt': prompt,
        'load_seconds': round(load_s, 1),
        **r,
        # 明确标注：这是模型辅助产物，不是原文证据
        'provenance': {'generator': 'xiaomi_ocr_probe',
                       'review_status': 'ai_assisted',
                       'note': '模型输出可能推断或补全，不得作为原文正确的证明；'
                               '须与原图逐行核对后才可采纳。'},
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                  encoding='utf-8')

    print(f"加载 {load_s:.1f}s | 输入 {r['prompt_tokens']} tok | "
          f"输出 {r['output_tokens']} tok | 生成 {r['seconds']}s")
    print('-' * 60)
    print(r['text'][:2000])
    if args.out:
        print('-' * 60)
        print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
