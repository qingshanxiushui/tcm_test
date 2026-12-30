"""排版还原（§7.2）：五个数据文件「读入 → 序列化」必须与原文件**逐字节一致**。

这是写操作安全性的底线——任何一次 `update` 都不允许顺手改动其它行的排版。
舌诊的字节数被精确锁定（54,604），因为它是唯一的多元素结构知识文件。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain.models import MODELS
from app.infra import layout as layout_mod
from app.infra import tree as tree_mod

pytestmark = pytest.mark.tongue

FILES: tuple[tuple[str, int], ...] = (
    ("formula", 35_749_619),
    ("medicine", 795_392),
    ("pattern", 11_892_275),
    ("pulse", 47_039),
    ("tongue", 54_604),
)


@pytest.mark.parametrize(("target", "size"), FILES, ids=[f[0] for f in FILES])
def test_byte_identical_roundtrip(target: str, size: int, real_data_root: Path) -> None:
    model = MODELS[target]
    raw = (real_data_root / model.filename).read_bytes()
    assert len(raw) == size, f"{model.filename} 字节数与基线不符"

    data = tree_mod.refresh_from_bytes(model, raw)
    assert layout_mod.encode(data, model.layout) == raw


@pytest.mark.parametrize(("target", "size"), FILES, ids=[f[0] for f in FILES])
def test_layouthash_stable_across_two_roundtrips(
    target: str, size: int, real_data_root: Path
) -> None:
    """二次序列化必须仍然是同一串字节（幂等），否则写入会持续漂移。"""
    model = MODELS[target]
    raw = (real_data_root / model.filename).read_bytes()
    data = tree_mod.refresh_from_bytes(model, raw)
    once = layout_mod.encode(data, model.layout)
    twice = layout_mod.encode(tree_mod.refresh_from_bytes(model, once), model.layout)
    assert once == twice == raw


def test_tongue_layout_is_two_space_lf_trailing(real_data_root: Path) -> None:
    """需求文档 §7.2 的排版表：舌诊 = 2 空格缩进 / LF / 末尾换行 / 无 BOM。"""
    model = MODELS["tongue"]
    assert model.layout.indent == "  "
    assert model.layout.newline == "LF"
    assert model.layout.trailing_newline is True
    assert model.top_level == "object"

    described = layout_mod.describe(model.layout)
    assert described == {
        "compact": False,
        "indent": "  ",
        "indent_label": "2 空格",
        "newline": "LF",
        "trailing_newline": True,
        "encoding": "utf-8",
        "bom": False,
    }


def test_every_layout_is_declared_consistently(real_data_root: Path) -> None:
    """声明值必须与实际文件外观一致（避免声明与数据漂移）。"""
    for target, _ in FILES:
        model = MODELS[target]
        raw = (real_data_root / model.filename).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), target
        if model.layout.newline == "CRLF":
            assert b"\r\n" in raw, target
        else:
            assert b"\r\n" not in raw, target
        assert raw.endswith(b"\n") is model.layout.trailing_newline, target
        text = raw.decode("utf-8")
        if model.layout.compact:
            assert "\n" not in text, target
        elif model.layout.indent == "\t":
            assert "\n\t" in text, target
        else:
            expected = "\n" + model.layout.indent + ('"' if model.top_level == "object" else "{")
            assert expected in text, target


def test_unicode_is_not_escaped(real_data_root: Path) -> None:
    """`ensure_ascii=False`：中文以字面量写出，不打成 `\\uXXXX`。"""
    raw = (real_data_root / "tongue_diagnosis.json").read_bytes()
    assert "正常舌象".encode() in raw
    assert b"\\u" not in raw
