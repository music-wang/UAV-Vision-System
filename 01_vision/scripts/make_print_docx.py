#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「真实尺寸靶标」Word 打印文件（15cm / 象 30cm）。

为什么用 Word 而不是图片：要直接点「打印」、还能改说明；尺寸必须精确，
所以所有缩放都按 cm 计算，并在文末放 10cm 标尺让打印结果可自检。

赛题说明 1(4)：象长 30cm，虎/狼/猴/孔雀约 15cm。

用法：
  python 01_vision/scripts/make_print_docx.py
  python 01_vision/scripts/make_print_docx.py --out 01_vision/assets/print_sheet/real_size_targets.docx

打印提醒（写在文档第一页）：
  · 打印时选「实际大小 / 100%」，关掉「适应页面」
  · 量一下 10cm 标尺，误差 > 2mm 就是被缩放了
"""
from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TEMPLATES = REPO / "01_vision" / "assets" / "templates"
DPI = 300
PAD_CM = 0.35
RULER_CM = 10.0

# (中文名, 英文名/目录, 模板文件, 尺寸cm, 说明)
TARGETS_15 = [
    ("老虎", "tiger", "tiger_1.png", 15.0, ""),
    ("狼", "wolf", "wolf_1.png", 15.0, ""),
    ("猴子", "monkey", "monkey_1.png", 15.0, ""),
    ("孔雀", "peacock", "peacock_1.png", 15.0, ""),
    ("大象（缩小测试版）", "elephant", "elephant_1.png", 15.0,
     "赛题真实尺寸是 30cm，此页是 15cm 缩小版，仅用于统一 15cm 测试；最后一页见 A3 版"),
]
TARGET_ELEPHANT_30 = ("大象", "elephant", "elephant_2.png", 30.0, "赛题规定：象长 30cm（需 A3 纸）")


def px(cm: float) -> int:
    return round(cm / 2.54 * DPI)


def load_target(species: str, tpl: str, size_cm: float, tmp: Path) -> Path:
    """裁到 alpha 紧边界，按长边 = size_cm 缩放，加 0.35cm 白边 + 细灰框。"""
    src = TEMPLATES / species / tpl
    img = Image.open(src).convert("RGBA")
    bbox = img.getchannel("A").getbbox()
    if bbox:
        img = img.crop(bbox)

    target = px(size_cm)
    scale = target / max(img.size)
    new_size = (max(round(img.width * scale), 1), max(round(img.height * scale), 1))
    img = img.resize(new_size, Image.LANCZOS)

    pad = px(PAD_CM)
    canvas = Image.new("RGB", (img.width + 2 * pad, img.height + 2 * pad), (255, 255, 255))
    canvas.paste(img, (pad, pad), img)
    d = ImageDraw.Draw(canvas)
    d.rectangle([2, 2, canvas.width - 3, canvas.height - 3], outline=(150, 150, 150), width=3)

    out = tmp / f"{tpl.replace(chr(46)+"png", "")}_{int(size_cm)}cm.jpg"
    canvas.save(out, quality=92)
    return out


def add_target_picture(par, path: Path, size_cm: float) -> None:
    """把带白边的靶标图放进段落：**按长边**等于 size_cm+2*PAD_CM。

    竖长图（虎/狼/猴/象）长边是高度，必须用 height=；用 width= 会把动物放大。
    """
    with Image.open(path) as im:
        w, h = im.size
    total = size_cm + 2 * PAD_CM
    if h >= w:
        par.add_run().add_picture(str(path), height=Cm(total))
    else:
        par.add_run().add_picture(str(path), width=Cm(total))


def make_ruler(tmp: Path) -> Path:
    """10cm 标尺（实际打印宽度 10cm），打印后量一下确认没被缩放。"""
    w, h = px(RULER_CM), px(1.15)
    im = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("arial.ttf", 26)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    base = h - 12
    d.line([(0, base), (w, base)], fill=(0, 0, 0), width=3)
    for i in range(11):
        x = round(i * px(1.0))
        x = min(x, w - 2)
        d.line([(x, base), (x, base - 26)], fill=(0, 0, 0), width=3)
        d.text((x + 6, 6), f"{i}", fill=(0, 0, 0), font=font)
    d.text((w - px(0.9), base - 52), "cm", fill=(0, 0, 0), font=font)
    out = tmp / "ruler_10cm.png"
    im.save(out)
    return out


def set_style_font(style, name: str = "Microsoft YaHei") -> None:
    style.font.name = name
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), name)


def _add_page_field(par) -> None:
    """插入 Word 的 PAGE 域（页码）。"""
    run = par.add_run()
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)


def add_page_number_footer(section) -> None:
    p = section.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("野生动物靶标 · 打印请选「实际大小 / 100%」 · 第 ")
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
    _add_page_field(p)
    tail = p.add_run(" 页")
    tail.font.size = Pt(8)
    tail.font.color.rgb = RGBColor(0x88, 0x88, 0x88)


def caption(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(text)
    run.font.size = Pt(10)
    run.font.color.rgb = RGBColor(0x44, 0x44, 0x44)


def build(out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.parent / "_print_docx_tmp"          # 不用系统 temp：沙箱里对 mkdtemp 目录无写权限
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        doc = Document()
        set_style_font(doc.styles["Normal"])
        for name in ("Heading 1", "Title"):
            set_style_font(doc.styles[name])

        # ---------- 第 1 页：说明 ----------
        sec = doc.sections[0]
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.top_margin = sec.bottom_margin = Cm(1.2)
        sec.left_margin = sec.right_margin = Cm(1.2)
        add_page_number_footer(sec)

        t = doc.add_paragraph(style="Title")
        t.alignment = WD_ALIGN_PARAGRAPH.CENTER
        t.add_run("野生动物靶标 · 真实尺寸打印").font.size = Pt(20)

        doc.add_paragraph("打印前必读")
        for line in [
            "① 打印时选择「实际大小 / 100%」，关闭「适应页面 / 缩放」——缩放了尺寸就不对。",
            "② 打完先用直尺量下面这条标尺：应为 10.0 cm。偏差 > 2mm 说明被缩放，请重打。",
            "③ 沿灰色框线剪下即可（白边不用留）。普通哑光纸效果最好；相纸反光会影响识别。",
            "④ 赛题尺寸：虎 / 狼 / 猴 / 孔雀 约 15cm；大象 30cm（第 2~6 页是 15cm 版，含大象的缩小测试版；最后一页是 A3 纸的大象 30cm）。",
            "⑤ 本文件只用于训练/测试用靶标。比赛靶标以赛区统一印制为准。",
        ]:
            p = doc.add_paragraph(line)
            p.paragraph_format.space_after = Pt(4)

        ruler = make_ruler(tmp)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(ruler), width=Cm(RULER_CM))
        caption(doc, "标尺：10cm（打印后量一下，应为 10.0cm）")

        doc.add_paragraph("本文件内容")
        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        hdr = table.rows[0].cells
        for c, txt in zip(hdr, ("页", "靶标", "本文件尺寸")):
            c.text = txt
        rows = [
            ("2", "老虎 tiger", "15 cm"),
            ("3", "狼 wolf", "15 cm"),
            ("4", "猴子 monkey", "15 cm"),
            ("5", "孔雀 peacock", "15 cm"),
            ("6", "大象 elephant（缩小测试版）", "15 cm"),
            ("7", "大象 elephant（A3 纸）", "30 cm（赛题真实尺寸）"),
        ]
        for r in rows:
            cells = table.add_row().cells
            for c, txt in zip(cells, r):
                c.text = txt

        # ---------- 15cm 靶标页 ----------
        for cn_name, name, tpl, size_cm, note in TARGETS_15:
            doc.add_page_break()
            h = doc.add_paragraph(style="Heading 1")
            h.alignment = WD_ALIGN_PARAGRAPH.CENTER
            h.add_run(f"{cn_name} · {size_cm:.0f}cm").font.size = Pt(14)
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.keep_with_next = True
            add_target_picture(p, load_target(name, tpl, size_cm, tmp), size_cm)
            caption(doc, f"{cn_name}（{name}）— 长边 {size_cm:.0f} cm" +
                    (f"；{note}" if note else ""))
            # 每页放标尺，方便现场复核
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.add_run().add_picture(str(ruler), width=Cm(RULER_CM))
            caption(doc, "标尺 10cm（应量得 10.0cm）")

        # ---------- 大象 30cm：A3 竖版 ----------
        cn_name, name, tpl, size_cm, note = TARGET_ELEPHANT_30
        sec2 = doc.add_section(WD_SECTION.NEW_PAGE)
        sec2.page_width, sec2.page_height = Cm(29.7), Cm(42.0)   # A3 竖版
        sec2.top_margin = sec2.bottom_margin = Cm(1.2)
        sec2.left_margin = sec2.right_margin = Cm(1.2)

        h = doc.add_paragraph(style="Heading 1")
        h.alignment = WD_ALIGN_PARAGRAPH.CENTER
        h.add_run(f"{cn_name} · {size_cm:.0f}cm（赛题真实尺寸）").font.size = Pt(14)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        add_target_picture(p, load_target(name, tpl, size_cm, tmp), size_cm)
        caption(doc, "大象（elephant）— 长边 30 cm（此页需 A3 纸、100% 打印）")
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(ruler), width=Cm(RULER_CM))
        caption(doc, "标尺 10cm（应量得 10.0cm）")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_path))
        print(f"[OK] 输出 {out_path}")
        print(f"     {out_path.stat().st_size / 1024:.0f} KB")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    default_out = REPO / "01_vision" / "assets" / "print_sheet" / "real_size_targets.docx"
    ap.add_argument("--out", default=str(default_out))
    args = ap.parse_args()
    build(Path(args.out))


if __name__ == "__main__":
    main()
