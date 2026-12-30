"""数据集元信息：单一事实来源。

对齐《需求说明文档》第 3 章（字段 / 类型 / 必填 / 数据完整度）、附录 A（枚举值全集）
与第 7.2 节（排版风格）。校验、查询、对比、写回四处共同引用本模块，
使文档与代码不会各自漂移（对应《架构设计文档》§5.3 的设计意图）。

字段顺序即文件中的实际键顺序（实测），写回时按此顺序输出以保证外观一致。
"""

from __future__ import annotations

import dataclasses
from typing import Literal

TopLevel = Literal["array", "object"]
FieldType = Literal["str", "str[]", "obj[]", "str|null", "str[]|null"]
Newline = Literal["LF", "CRLF"]

#: 知识文件（顶层为分类字典）中代表「所在分类」的合成字段名。
#: 它不是文件里的真实键，而是让查询 / 校验 / 对比能用同一套字段路径
#: 表达「分类即检索轴」（《需求说明文档》§4.1.4.2 待决事项）。
CATEGORY_FIELD = "_category"


@dataclasses.dataclass(frozen=True)
class Layout:
    """文件外观。写回时必须逐字节还原，否则会产生全量 diff（需求文档 §7.2）。"""

    indent: str
    newline: Newline
    trailing_newline: bool

    @property
    def compact(self) -> bool:
        """紧凑单行（无缩进），如 formula.json。"""
        return not self.indent


@dataclasses.dataclass(frozen=True)
class FieldSpec:
    name: str
    type: FieldType
    label: str
    required: bool = False
    enum_ref: str | None = None
    searchable: bool = True
    set_field: bool = False
    completeness: int | None = None

    @property
    def is_array(self) -> bool:
        return self.type in ("str[]", "obj[]", "str[]|null")

    @property
    def nullable(self) -> bool:
        return self.type.endswith("|null")


@dataclasses.dataclass(frozen=True)
class DatasetModel:
    """一个数据集的全部事实：字段清单 + 外观 + 唯一键 + 分类轴。"""

    key: str
    filename: str
    top_level: TopLevel
    layout: Layout
    unique_key: str | None
    fields: tuple[FieldSpec, ...]
    label: str = ""
    category_field: str | None = None
    set_fields: tuple[str, ...] = ()
    record_count: int | None = None

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    @property
    def required_fields(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields if f.required)

    def spec(self, name: str) -> FieldSpec | None:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    @property
    def composite_key(self) -> bool:
        """顶层为分类字典时，唯一键是复合键（分类 + 条目名）。"""
        return self.top_level == "object"


def _layout(indent: str, newline: Newline = "LF", trailing: bool = True) -> Layout:
    return Layout(indent=indent, newline=newline, trailing_newline=trailing)


# ---------------------------------------------------------------------------
# 方剂 formula.json —— 顶层数组；紧凑单行；12 字段；前 4 项必填
# ---------------------------------------------------------------------------
FORMULA = DatasetModel(
    key="formula",
    filename="formula.json",
    top_level="array",
    layout=_layout(indent="", trailing=False),
    unique_key="formula_name",
    label="方剂",
    category_field="category",
    set_fields=("composition",),
    record_count=24968,
    fields=(
        FieldSpec("formula_name", "str", "方剂名称", required=True, completeness=24968),
        FieldSpec(
            "composition", "str", "组成", required=True, set_field=True, completeness=24907
        ),
        FieldSpec("indications", "str", "主治", required=True, completeness=24962),
        FieldSpec("formula_analysis", "str", "方解", required=True, completeness=24968),
        FieldSpec("preparation_method", "str", "制备方法", completeness=15342),
        FieldSpec("dosage_administration", "str", "用法用量", completeness=22862),
        FieldSpec("precautions", "str", "注意事项", completeness=24968),
        FieldSpec("commentaries", "str", "方论", completeness=902),
        FieldSpec("source_book", "str|null", "出处典籍", completeness=567),
        FieldSpec("category", "str|null", "分类", enum_ref="formula_category", completeness=567),
        FieldSpec("functions", "str|null", "功效", completeness=567),
        FieldSpec("alias_names", "str[]|null", "别名", searchable=False, completeness=17),
    ),
)

# ---------------------------------------------------------------------------
# 中药 medicine.json —— 顶层数组；Tab 缩进 + CRLF + 无末尾换行；11 字段全部必填
# ---------------------------------------------------------------------------
MEDICINE = DatasetModel(
    key="medicine",
    filename="medicine.json",
    top_level="array",
    layout=_layout(indent="\t", newline="CRLF", trailing=False),
    unique_key="name",
    label="中药",
    category_field="categories",
    set_fields=("categories",),
    record_count=397,
    fields=(
        FieldSpec("name", "str", "药名", required=True, completeness=397),
        FieldSpec("functions", "str", "功效", required=True, completeness=397),
        FieldSpec("properties", "str", "性味归经", required=True, completeness=397),
        FieldSpec("applications", "str", "应用", required=True, completeness=397),
        FieldSpec("dosage", "str", "用法用量", required=True, completeness=397),
        FieldSpec("precautions", "str", "使用注意", required=True, completeness=397),
        FieldSpec("origin", "str", "产地", required=True, completeness=397),
        FieldSpec("collection", "str", "采收", required=True, completeness=397),
        FieldSpec("characteristics", "str", "性状特征", required=True, completeness=397),
        FieldSpec("processing", "str", "炮制", required=True, completeness=397),
        FieldSpec(
            "categories",
            "str[]",
            "分类（多值）",
            required=True,
            enum_ref="medicine_categories",
            set_field=True,
            completeness=397,
        ),
    ),
)

# ---------------------------------------------------------------------------
# 证候 tcm_pattern.json —— 顶层数组；2 空格 + LF + 末尾换行；11 字段；9 项必填
# ---------------------------------------------------------------------------
PATTERN = DatasetModel(
    key="pattern",
    filename="tcm_pattern.json",
    top_level="array",
    layout=_layout(indent="  "),
    unique_key="pattern",
    label="证候",
    set_fields=(
        "symptom",
        "bagang_class",
        "zangfu_class",
        "qixuejinye_class",
        "prescription",
    ),
    record_count=1953,
    fields=(
        FieldSpec("pattern", "str", "证候名称", required=True, completeness=1953),
        FieldSpec(
            "symptom", "str[]", "症状", required=True, set_field=True, completeness=1882
        ),
        FieldSpec("tongue", "str", "舌象", required=True, completeness=1953),
        FieldSpec("pulse", "str", "脉象", required=True, completeness=1953),
        FieldSpec("prescription", "obj[]", "推荐方剂", set_field=True, completeness=1921),
        FieldSpec(
            "bagang_class",
            "str[]",
            "八纲辨证",
            required=True,
            enum_ref="bagang_class",
            set_field=True,
            completeness=1953,
        ),
        FieldSpec(
            "zangfu_class",
            "str[]",
            "脏腑辨证",
            required=True,
            enum_ref="zangfu_class",
            set_field=True,
            completeness=1953,
        ),
        FieldSpec(
            "qixuejinye_class",
            "str[]|null",
            "气血津液辨证",
            enum_ref="qixuejinye_class",
            set_field=True,
            completeness=1342,
        ),
        FieldSpec("precautions", "str", "注意事项", required=True, completeness=1953),
        FieldSpec("treatment_advice", "str", "诊疗建议", required=True, completeness=1953),
        FieldSpec(
            "standard_alias", "str[]|null", "标准别名", searchable=False, completeness=32
        ),
    ),
)

# ---------------------------------------------------------------------------
# 脉诊 pulse_diagnosis.json —— 顶层分类字典；2 空格 + LF + 末尾换行；4 字段全必填
# ---------------------------------------------------------------------------
PULSE = DatasetModel(
    key="pulse",
    filename="pulse_diagnosis.json",
    top_level="object",
    layout=_layout(indent="  "),
    unique_key="name",
    label="脉诊",
    category_field=CATEGORY_FIELD,
    record_count=108,
    fields=(
        FieldSpec("name", "str", "脉象名称", required=True, completeness=108),
        FieldSpec("characte", "str", "脉象特征", required=True, completeness=108),
        FieldSpec("indications", "str", "主病", required=True, completeness=108),
        FieldSpec("mechanism", "str", "机理", required=True, completeness=108),
    ),
)

# ---------------------------------------------------------------------------
# 舌诊 tongue_diagnosis.json —— 顶层分类字典；三种元素结构；4~5 字段全必填
#
# 字段集合按实测数据声明（需求文档 §3.5 / §4.1.4.1）：结构一（8 个分类）用
# `type/feature/significance/pathogenesis`，结构二（`tongue_region`）用
# `region/correspondence/significance/pathogenesis`，结构三
# （`tongue_combination`）用 `type/tongue_body/coating/significance/pathogenesis`；
# `literature_sources` 结构同脉诊（`name/characte/indications/mechanism`）。
# 因此**不存在**单一「全结构必填」的字段名；必填与定位字段一律由
# `ModuleAdapter` 的元素结构（`ElementShape`）按分类给出。
# 字段顺序即写回顺序（`mutation.order_fields`），必须保留结构的键序。
# ---------------------------------------------------------------------------
TONGUE = DatasetModel(
    key="tongue",
    filename="tongue_diagnosis.json",
    top_level="object",
    layout=_layout(indent="  "),
    unique_key="type",
    label="舌诊",
    category_field=CATEGORY_FIELD,
    record_count=117,
    fields=(
        FieldSpec("type", "str", "舌象名称", searchable=True),
        FieldSpec("feature", "str", "外部特征", searchable=True),
        FieldSpec("significance", "str", "临床意义", searchable=True),
        FieldSpec("pathogenesis", "str", "机理", searchable=True),
        FieldSpec("region", "str", "舌面分区", searchable=True),
        FieldSpec("correspondence", "str", "对应关系", searchable=True),
        FieldSpec("tongue_body", "str", "舌体", searchable=True),
        FieldSpec("coating", "str", "舌苔", searchable=True),
        FieldSpec("name", "str", "著作名称", searchable=True),
        FieldSpec("characte", "str", "著作内容", searchable=True),
        FieldSpec("indications", "str", "价值意义", searchable=True),
        FieldSpec("mechanism", "str", "学术机理", searchable=True),
    ),
)

MODELS: dict[str, DatasetModel] = {
    m.key: m for m in (FORMULA, MEDICINE, PATTERN, PULSE, TONGUE)
}

#: `--target` 允许的别名，覆盖需求文档 §8.3 与 §8.10 的写法差异。
TARGET_ALIASES: dict[str, str] = {
    "formula": "formula",
    "medicine": "medicine",
    "pattern": "pattern",
    "tcm_pattern": "pattern",
    "pulse": "pulse",
    "pulse_diagnosis": "pulse",
    "tongue": "tongue",
    "tongue_diagnosis": "tongue",
    "formula.json": "formula",
    "medicine.json": "medicine",
    "tcm_pattern.json": "pattern",
    "pulse_diagnosis.json": "pulse",
    "tongue_diagnosis.json": "tongue",
    "方剂": "formula",
    "中药": "medicine",
    "证候": "pattern",
    "脉诊": "pulse",
    "舌诊": "tongue",
}


def resolve_target(target: str) -> DatasetModel:
    """把 `--target` 值解析为数据集模型；未知时抛 KeyError。"""
    key = TARGET_ALIASES.get(target.strip().lower(), target.strip().lower())
    if key not in MODELS:
        raise KeyError(target)
    return MODELS[key]
