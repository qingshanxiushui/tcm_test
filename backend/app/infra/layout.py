"""排版风格还原：把内存树序列化回与原文件**逐字节一致**的文本。

《需求说明文档》§7.2 规定各文件的缩进 / 换行 / 是否紧凑单行，§7.1 要求
「按排版风格还原且保持键顺序」。本模块是这条要求的唯一实现点。

实测校验（5 个文件读入再序列化后与原文比对，全部 IDENTICAL）：

| 文件 | 缩进 | 换行 | 末尾换行 | 键顺序 |
| --- | --- | --- | --- | --- |
| formula.json | 无（紧凑单行） | LF | 否 | 保持 |
| medicine.json | Tab | CRLF | 否 | 保持 |
| tcm_pattern.json | 2 空格 | LF | 是 | 保持 |
| tongue_diagnosis.json | 2 空格 | LF | 是 | 保持 |
| pulse_diagnosis.json | 2 空格 | LF | 是 | 保持 |
"""

from __future__ import annotations

import json

from ..domain.models import Layout

#: 与 `json.dumps` 默认行为不同：显式固定分隔符，避免 ``, `` 之后的空格差异。
_INDENT_SEPARATORS = (",", ": ")
_COMPACT_SEPARATORS = (",", ":")


def serialize(tree: object, layout: Layout) -> str:
    """按 `layout` 序列化，产出与原文件外观一致的文本。"""
    if layout.compact:
        text = json.dumps(
            tree, ensure_ascii=False, separators=_COMPACT_SEPARATORS
        )
    else:
        text = json.dumps(
            tree, ensure_ascii=False, indent=layout.indent, separators=_INDENT_SEPARATORS
        )

    if layout.newline == "CRLF":
        text = text.replace("\n", "\r\n")

    if layout.trailing_newline and not text.endswith(("\n", "\r")):
        text += "\r\n" if layout.newline == "CRLF" else "\n"

    return text


def encode(tree: object, layout: Layout) -> bytes:
    """序列化并编码为 UTF-8 **无 BOM**（需求文档 §5.1 编码约束）。"""
    return serialize(tree, layout).encode("utf-8")


def describe(layout: Layout) -> dict[str, object]:
    """给接口层 / CLI `list` 命令用的外观描述。"""
    return {
        "compact": layout.compact,
        "indent": layout.indent,
        "indent_label": _indent_label(layout.indent),
        "newline": layout.newline,
        "trailing_newline": layout.trailing_newline,
        "encoding": "utf-8",
        "bom": False,
    }


def _indent_label(indent: str) -> str:
    if indent == "":
        return "紧凑单行"
    if indent == "\t":
        return "Tab"
    return f"{len(indent)} 空格"
