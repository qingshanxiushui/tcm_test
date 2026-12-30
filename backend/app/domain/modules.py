"""模块层：五模块适配器。

对齐《需求说明文档》§4.1（模块 × 功能划分）与《架构设计文档》§5.5。
设计要点：**不把模块差异散落进算法分支**，而是收敛为「一处声明 + 通用能力」。

- `models.py` 回答「字段有哪些、什么类型、是否必填」——schema 事实；
- `modules.py` 回答「这个模块如何被定位、如何被对比、如何被展示」——行为差异。

脉诊模块的关键差异（§4.1.4.2）：
1. `locate="composite"`——顶层是 10 个分类的字典，唯一键是（分类 + `name`）；
2. `characte` 为历史遗留拼写（**不是 `character`**），展示标签须写「脉象特征」；
3. `literature_sources` 分类下 `characte/indications/mechanism` 语义偏移为
   「著作内容 / 价值意义 / 学术机理」，校验与展示须按分类切换标签；
4. **无集合型字段**——对比只做字段级文本差异 + 编辑距离，不做集合相似度；
5. `label_map` 需支持「按分类切换语义」，故用 `LabelSpec` 而非裸字符串。

证候模块的关键差异（§4.1.4.3）与脉诊恰好相反：
1. `locate="single"`——顶层是数组，唯一键是 `pattern`，无分类轴；
2. **集合字段最多**（`symptom` / `bagang_class` / `zangfu_class` / `qixuejinye_class` /
   `prescription`），其中 `prescription` 是 `obj[]`（元素含 `pre_name` / `pre_reason`），
   成员抽取必须取元素键而不是把整个字典字符串化；
3. **主集合字段取 `symptom`**——§4.1.4.3 对比功能第 ⑤ 条要求相似度取症状集合 Jaccard，
   多集合字段并存时不能因「无法自动选择」而静默退化为文本编辑距离；
4. **分类归属对比**只针对三类辨证字段（`class_fields`），自由文本与方剂列表不算分类；
5. `set_labels_map` 只声明受控词表字段的枚举来源，避免自由文本字段产生恒 100% 的
   成员归属率假告警。
"""

from __future__ import annotations

import dataclasses
from typing import Literal

from .models import CATEGORY_FIELD, MODELS, DatasetModel
from .resources.enums import ENUM_SETS

LocateMode = Literal["single", "composite"]
Status = Literal["stable", "watch"]

#: 语气/实现优先级，对齐需求文档 §4.1.6 的实施建议（中药 → 脉诊 → 舌诊 → 方剂 → 证候）。
PRIORITY: dict[str, int] = {
    "medicine": 1,
    "pulse": 2,
    "tongue": 3,
    "formula": 4,
    "pattern": 5,
}


@dataclasses.dataclass(frozen=True)
class LabelSpec:
    """字段的展示标签。`by_category` 用于像脉诊 `literature_sources` 这样的语义偏移。"""

    label: str
    by_category: dict[str, str] = dataclasses.field(default_factory=dict)

    def resolve(self, category: str | None) -> str:
        if category and category in self.by_category:
            return self.by_category[category]
        return self.label


@dataclasses.dataclass(frozen=True)
class ElementShape:
    """元素结构。脉诊只有一种结构，故 `shapes` 仅一条。"""

    shape_id: str
    applies_to: tuple[str, ...]
    key_field: str
    required: tuple[str, ...]
    compare_fields: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class CategoryAxis:
    """分类轴。「分类即检索轴」——查询必须携带分类以消歧（§4.1.4.2 待决事项）。"""

    field: str
    ordered: tuple[str, ...]
    labels: dict[str, str]

    def label_of(self, key: str) -> str:
        return self.labels.get(key, key)

    def is_valid(self, key: str) -> bool:
        return key in self.ordered


@dataclasses.dataclass(frozen=True)
class ModuleAdapter:
    target: str
    dataset: str
    locate: LocateMode
    shapes: tuple[ElementShape, ...]
    label_map: dict[str, LabelSpec]
    category_axis: CategoryAxis | None = None
    set_fields: tuple[str, ...] = ()
    #: 集合字段未显式指定时默认使用的字段（如证候取 `symptom`，§4.1.4.3 对比第 ⑤ 条）。
    primary_set_field: str | None = None
    #: 参与「分类归属对比」的字段（如证候三类辨证，§4.1.4.3 对比第 ② 条）。
    class_fields: tuple[str, ...] = ()
    #: 受控词表字段 → 合法取值集合名（`resources.enums.ENUM_SETS` 的键）。
    #: 只有受控词表字段才做成员归属率统计——自由文本（症状/方剂）做归属统计
    #: 只会得到恒 100% 的假告警。
    set_labels_map: dict[str, str] = dataclasses.field(default_factory=dict)
    class_reference_side: Literal["left", "right"] = "right"
    #: 跨模块引用字段 → 被引用的 target（如证候 `prescription` → 方剂，§4.1.5）。
    reference_fields: dict[str, str] = dataclasses.field(default_factory=dict)
    module_specific: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    status: Status = "stable"

    @property
    def model(self) -> DatasetModel:
        return MODELS[self.dataset]

    @property
    def priority(self) -> int:
        return PRIORITY.get(self.dataset, 99)

    @property
    def compare_fields(self) -> tuple[str, ...]:
        """参与字段级对比的字段：本模块所有非键文本字段。

        脉诊无集合字段，故这里直接取「元素结构声明的对比字段」并集。
        """
        seen: list[str] = []
        for shape in self.shapes:
            for f in shape.compare_fields:
                if f not in seen:
                    seen.append(f)
        return tuple(seen)

    def shape_for(self, category: str | None) -> ElementShape | None:
        """按分类解析元素结构。脉诊 10 个分类共用同一结构。"""
        if len(self.shapes) == 1:
            return self.shapes[0]
        for shape in self.shapes:
            if category is not None and category in shape.applies_to:
                return shape
        return None

    def locate_key(self, record: dict, category: str | None) -> str:
        """定值键抽象：屏蔽「单键」与「复合键」差异，应用层只见一个 key 字符串。

        复合键用 ASCII US（\\x1f）分隔——该字符不会出现在任何中药/脉象名称中，
        避免与注释中说明的 `分类:name` 展示形式相互干扰。
        """
        shape = self.shape_for(category)
        key_field = shape.key_field if shape else (self.model.unique_key or "name")
        value = record.get(key_field)
        if value is None:
            value = ""
        if self.locate == "composite":
            return f"{category or ''}{_COMPOSITE_SEP}{value}"
        return str(value)

    def label_of(self, field: str, category: str | None = None) -> str:
        spec = self.label_map.get(field)
        if spec is None:
            fs = self.model.spec(field)
            return fs.label if fs else field
        return spec.resolve(category)

    def label_map_for(self, category: str | None) -> dict[str, str]:
        """按分类解析出的完整标签映射，用于前端按分类切换表单与表头。"""
        return {f: self.label_of(f, category) for f in self.model.field_names}

    def set_label_values(self, field: str) -> frozenset[str] | None:
        """集合字段的合法取值集合。只对受控词表字段返回非空值。

        自由文本字段（证候 `symptom` / `prescription`）返回 `None`，
        调用方据此跳过成员归属率统计。
        """
        enum_name = self.set_labels_map.get(field)
        if enum_name is None:
            return None
        return ENUM_SETS.get(enum_name)

    def set_labels(self) -> dict[str, frozenset[str]]:
        """全部受控词表集合字段 → 合法取值，供 `differ` 做归属率统计。"""
        out: dict[str, frozenset[str]] = {}
        for field in self.set_fields:
            values = self.set_label_values(field)
            if values:
                out[field] = values
        return out


_COMPOSITE_SEP = "\x1f"


def split_composite_key(key: str) -> tuple[str, str]:
    """把复合键拆回（分类, 条目名）。非复合键返回 (``""``, key)。"""
    if _COMPOSITE_SEP in key:
        category, _, name = key.partition(_COMPOSITE_SEP)
        return category, name
    return "", key


def make_composite_key(category: str, name: str) -> str:
    return f"{category}{_COMPOSITE_SEP}{name}"


# ---------------------------------------------------------------------------
# 脉诊：10 分类 / 单一元素结构 / 无集合字段 / literature_sources 语义偏移
# ---------------------------------------------------------------------------
_PULSE_LITERATURE_OFFSET = "literature_sources"

_PULSE_LABELS: dict[str, LabelSpec] = {
    "name": LabelSpec("脉象名称", {"literature_sources": "著作名称"}),
    "characte": LabelSpec(
        "脉象特征", {_PULSE_LITERATURE_OFFSET: "著作内容"}
    ),
    "indications": LabelSpec("主病", {_PULSE_LITERATURE_OFFSET: "价值意义"}),
    "mechanism": LabelSpec("机理", {_PULSE_LITERATURE_OFFSET: "学术机理"}),
}

_PULSE = ModuleAdapter(
    target="pulse",
    dataset="pulse",
    locate="composite",
    category_axis=CategoryAxis(
        field=CATEGORY_FIELD,
        ordered=(
            "normal",
            "diseased",
            "female",
            "infant",
            "diagnosis_method",
            "combined_pulse",
            "true_organ_pulse",
            "pulse_reversal",
            "five_zang_normal",
            "literature_sources",
        ),
        labels={
            "normal": "正常脉象",
            "diseased": "病脉",
            "female": "妇人脉",
            "infant": "小儿脉",
            "diagnosis_method": "诊脉方法",
            "combined_pulse": "相兼脉",
            "true_organ_pulse": "真脏脉",
            "pulse_reversal": "脉症顺逆",
            "five_zang_normal": "五脏平脉",
            "literature_sources": "文献出处",
        },
    ),
    shapes=(
        ElementShape(
            shape_id="脉诊统一结构",
            applies_to=(
                "normal",
                "diseased",
                "female",
                "infant",
                "diagnosis_method",
                "combined_pulse",
                "true_organ_pulse",
                "pulse_reversal",
                "five_zang_normal",
                "literature_sources",
            ),
            key_field="name",
            required=("name", "characte", "indications", "mechanism"),
            compare_fields=("characte", "indications", "mechanism"),
        ),
    ),
    label_map=_PULSE_LABELS,
    set_fields=(),
    module_specific=(
        "literature_sources 分类下 characte/indications/mechanism 语义偏移为"
        "「著作内容 / 价值意义 / 学术机理」",
        "characte 为历史遗留拼写，改名须评估字段兼容性",
        "相兼脉（16 条）内部适合两两比对，辅助识别重叠与重复",
    ),
    pending=(
        "「分类即检索轴」——同一脉名可能出现在多个分类，查询必须携带分类以消歧",
    ),
    status="watch",
)


# ---------------------------------------------------------------------------
# 其余四模块：声明齐全，功能留待各自实施（按 §4.1.6 顺序）
# ---------------------------------------------------------------------------
_TONGUE = ModuleAdapter(
    target="tongue",
    dataset="tongue",
    locate="composite",
    category_axis=CategoryAxis(
        field=CATEGORY_FIELD,
        ordered=(
            "normal_tongue",
            "tongue_region",
            "tongue_combination",
            "tongue_color",
            "tongue_shape",
            "tongue_movement",
            "sublingual_veins",
            "coating_nature",
            "coating_color",
            "tongue_method",
            "literature_sources",
        ),
        labels={
            "normal_tongue": "正常舌象",
            "tongue_region": "舌面分区",
            "tongue_combination": "舌象综合",
            "tongue_color": "舌色",
            "tongue_shape": "舌形",
            "tongue_movement": "舌态",
            "sublingual_veins": "舌下络脉",
            "coating_nature": "苔质",
            "coating_color": "苔色",
            "tongue_method": "望舌方法",
            "literature_sources": "文献出处",
        },
    ),
    shapes=(
        ElementShape(
            shape_id="结构一",
            applies_to=(
                "normal_tongue",
                "tongue_color",
                "tongue_shape",
                "tongue_movement",
                "sublingual_veins",
                "coating_nature",
                "coating_color",
                "tongue_method",
            ),
            key_field="type",
            required=("type", "feature", "significance", "pathogenesis"),
            compare_fields=("feature", "significance", "pathogenesis"),
        ),
        ElementShape(
            shape_id="结构二",
            applies_to=("tongue_region",),
            key_field="region",
            required=("region", "correspondence", "significance", "pathogenesis"),
            compare_fields=("correspondence", "significance", "pathogenesis"),
        ),
        ElementShape(
            shape_id="结构三",
            applies_to=("tongue_combination",),
            key_field="type",
            required=("type", "tongue_body", "coating", "significance", "pathogenesis"),
            compare_fields=("tongue_body", "coating", "significance", "pathogenesis"),
        ),
        ElementShape(
            shape_id="文献出处",
            applies_to=("literature_sources",),
            key_field="name",
            required=("name", "characte", "indications", "mechanism"),
            compare_fields=("characte", "indications", "mechanism"),
        ),
    ),
    label_map={
        "type": LabelSpec("舌象名称"),
        "feature": LabelSpec("外部特征"),
        "significance": LabelSpec("临床意义", {"literature_sources": "价值意义"}),
        "pathogenesis": LabelSpec("机理", {"literature_sources": "学术机理"}),
        "region": LabelSpec("舌面分区"),
        "correspondence": LabelSpec("对应关系"),
        "tongue_body": LabelSpec("舌体"),
        "coating": LabelSpec("舌苔"),
        "name": LabelSpec("著作名称"),
        "characte": LabelSpec("著作内容"),
        "indications": LabelSpec("价值意义"),
        "mechanism": LabelSpec("学术机理"),
    },
    set_fields=(),
    module_specific=(
        "四种元素结构（结构一 8 分类 / 结构二 tongue_region / 结构三 tongue_combination"
        " / 文献出处 literature_sources）需分别适配",
        "跨分类移动等于移入另一结构，字段集合必须整体替换，不能只改分类键",
        "定位字段随结构变化：结构一/三用 `type`，结构二用 `region`，文献出处用 `name`",
        "`literature_sources` 与脉诊同名分类，字段集合一致（`name/characte/indications/mechanism`）",
        "结构三的 `tongue_body` + `coating` 可视为二元组做有限集合比对",
    ),
    pending=(
        "`type` 与 `region` 同为条目名但字段名不同，需抽象统一的「定位字段」概念"
        "（当前由 `ElementShape.key_field` 按分类提供）",
    ),
    status="watch",
)

_MEDICINE = ModuleAdapter(
    target="medicine",
    dataset="medicine",
    locate="single",
    shapes=(
        ElementShape(
            shape_id="统一结构",
            applies_to=(),
            key_field="name",
            required=(
                "name",
                "functions",
                "properties",
                "applications",
                "dosage",
                "precautions",
                "origin",
                "collection",
                "characteristics",
                "processing",
                "categories",
            ),
            compare_fields=(
                "functions",
                "properties",
                "applications",
                "dosage",
                "precautions",
                "origin",
                "collection",
                "characteristics",
                "processing",
            ),
        ),
    ),
    label_map={"categories": LabelSpec("分类（多值）")},
    set_fields=("categories",),
    module_specific=("方剂药味归一化的标准名基准",),
    status="stable",
)

_FORMULA = ModuleAdapter(
    target="formula",
    dataset="formula",
    locate="single",
    shapes=(
        ElementShape(
            shape_id="统一结构",
            applies_to=(),
            key_field="formula_name",
            required=("formula_name", "composition", "indications", "formula_analysis"),
            compare_fields=(
                "composition",
                "indications",
                "formula_analysis",
                "preparation_method",
                "dosage_administration",
                "precautions",
                "source_book",
                "functions",
            ),
        ),
    ),
    label_map={"composition": LabelSpec("组成（需分词归一化）")},
    set_fields=("composition",),
    module_specific=("唯一需要「分词 → 归一化」前置步骤的集合字段",),
    pending=("`category`/`source_book`/`functions` 非空仅 567/24,968，查询命中率低需标注覆盖率",),
    status="watch",
)

_PATTERN = ModuleAdapter(
    target="pattern",
    dataset="pattern",
    locate="single",
    shapes=(
        ElementShape(
            shape_id="统一结构",
            applies_to=(),
            key_field="pattern",
            required=(
                "pattern",
                "symptom",
                "tongue",
                "pulse",
                "bagang_class",
                "zangfu_class",
                "precautions",
                "treatment_advice",
            ),
            compare_fields=(
                "symptom",
                "tongue",
                "pulse",
                "bagang_class",
                "zangfu_class",
                "qixuejinye_class",
                "prescription",
                "precautions",
                "treatment_advice",
            ),
        ),
    ),
    label_map={"prescription": LabelSpec("推荐方剂")},
    set_fields=(
        "symptom",
        "bagang_class",
        "zangfu_class",
        "qixuejinye_class",
        "prescription",
    ),
    #: §4.1.4.3 对比功能第 ⑤ 条：相似度取**症状集合** Jaccard。
    primary_set_field="symptom",
    #: 三类辨证归属差异（对比功能第 ② 条）。`prescription` / `symptom` 不是分类归属。
    class_fields=("bagang_class", "zangfu_class", "qixuejinye_class"),
    #: 只有辨证分类是受控词表；症状词与方剂名是自由文本，不参与归属率统计。
    set_labels_map={
        "bagang_class": "bagang_class",
        "zangfu_class": "zangfu_class",
        "qixuejinye_class": "qixuejinye_class",
    },
    #: 「表虚证 vs 表实证」按左→右阅读：新增虚证 / 缺失实证（§4.5.2 样例对）。
    class_reference_side="right",
    #: §4.1.5 跨模块：`prescription.pre_name` → 方剂模块 `formula_name`。
    reference_fields={"prescription": "formula"},
    module_specific=(
        "四向关联枢纽：方剂 / 脉诊 / 舌诊",
        "集合字段最多（5 个），`prescription` 是 `obj[]` 需按 `pre_name` 抽成员",
        "三类辨证（八纲 / 脏腑 / 气血津液）做分类归属对比，方剂列表不做",
    ),
    pending=(
        "完整度落差大（`symptom` 1 882 / `qixuejinye_class` 1 342 / `standard_alias` 32），"
        "对比须容忍空值而不是判为差异",
        "`prescription.pre_reason` 属长文本，逐字编辑距离易产生噪声差异",
    ),
    status="stable",
)

MODULES: dict[str, ModuleAdapter] = {
    m.target: m for m in (_FORMULA, _MEDICINE, _PATTERN, _PULSE, _TONGUE)
}

#: 模块别名 → target。含 `*.json` 文件名与中文名，与 `models.TARGET_ALIASES` 口径一致。
MODULE_ALIASES: dict[str, str] = {
    "pulse": "pulse",
    "pulse_diagnosis": "pulse",
    "pulse_diagnosis.json": "pulse",
    "tongue": "tongue",
    "tongue_diagnosis": "tongue",
    "tongue_diagnosis.json": "tongue",
    "medicine": "medicine",
    "medicine.json": "medicine",
    "formula": "formula",
    "formula.json": "formula",
    "pattern": "pattern",
    "tcm_pattern": "pattern",
    "tcm_pattern.json": "pattern",
    "方剂": "formula",
    "中药": "medicine",
    "证候": "pattern",
    "脉诊": "pulse",
    "舌诊": "tongue",
}


def resolve_module(target: str) -> ModuleAdapter:
    """按 `--target` 解析模块适配器；未知时抛 KeyError。"""
    key = MODULE_ALIASES.get(target.strip().lower(), target.strip().lower())
    if key not in MODULES:
        raise KeyError(target)
    return MODULES[key]
