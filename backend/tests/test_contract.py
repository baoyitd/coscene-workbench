"""W01/W05 装配与契约检查：清单声明有效性、实例绑定、页面差异（无需数据库）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conftest import ROOT
from foundation import CONTRACT
from foundation.contracts import ContractError, load_domain, read_instances, read_manifest

REVIEW = ROOT / "backend" / "domains" / "review_lab"
PRICING = ROOT / "backend" / "domains" / "pricing_lab"


def patched(tmp_path: Path, source: Path, mutate):
    """复制领域包并修改清单，用于检查装配期拒绝。"""
    import shutil
    target = tmp_path / source.name
    shutil.copytree(source, target)
    manifest = json.loads((target / "manifest.json").read_text())
    mutate(manifest)
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
    return target


def test_two_domain_packages_load_with_same_core(instances):
    assert [cfg.id for cfg, _ in instances] == ["review-lab", "pricing-lab"]
    manifests = {}
    for cfg, root in instances:
        manifest, domain = load_domain(root)
        manifests[cfg.id] = manifest
        assert domain.id == manifest.id
    review, pricing = manifests["review-lab"], manifests["pricing-lab"]
    # 领域 A 有列表/详情/分析/概览四种页面（概览为 CF-WO-002 新增的无对象页面）；
    # 领域 B 有不同对象与规则
    assert {page.id for page in review.pages} == {"review_lab.list", "review_lab.document",
                                                  "review_lab.analysis", "review_lab.overview",
                                                  "review_lab.list_mixed"}
    assert [page.object_type for page in review.pages if page.object_type is None] == [None]
    assert {page.object_type for page in review.pages if page.object_type} == {
        "review_lab.document", "review_lab.report"}
    assert {page.object_type for page in pricing.pages if page.object_type} == {
        "pricing_lab.quote", "pricing_lab.discount_rule"}
    assert not ({p.id for p in review.pages} & {p.id for p in pricing.pages})
    # 样例页面按领域声明使用 side；契约仍允许声明 bottom。
    assert next(p for p in review.pages if p.id == "review_lab.analysis").chat_slot == "side"
    assert next(p for p in review.pages if p.id == "review_lab.list").chat_slot == "side"
    assert next(p for p in pricing.pages if p.id == "pricing_lab.quote").chat_slot == "side"
    # 业务规则差异：折扣操作 confirm 策略、资料操作 direct 策略
    policies = {op.id: op.page_policy for op in pricing.operations}
    assert policies["pricing_lab.save_discount"] == "confirm"
    assert policies["pricing_lab.mark_reviewed"] == "direct"


def test_core_has_no_domain_branches():
    core = ROOT / "backend" / "foundation"
    pattern = re.compile(r"review_lab|pricing_lab")
    offenders = []
    for file in core.rglob("*.py"):
        if pattern.search(file.read_text()):
            offenders.append(str(file.relative_to(core)))
    assert offenders == [], f"公共核心包含领域业务分支: {offenders}"


def test_contract_version_mismatch_rejected(tmp_path):
    def mutate(manifest):
        manifest["contract"] = "foundation-probe/0.2"
    with pytest.raises(ContractError, match="契约版本"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_duplicate_ids_rejected(tmp_path):
    def mutate(manifest):
        manifest["scenes"].append(dict(manifest["scenes"][0]))
    with pytest.raises(ContractError, match="场景标识重复"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_missing_page_declaration_rejected(tmp_path):
    def mutate(manifest):
        manifest["scenes"][0]["pages"] = ["review_lab.nonexistent"]
    with pytest.raises(ContractError, match="场景页面归属无效|页面默认场景不可用"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_propose_without_operation_rejected(tmp_path):
    def mutate(manifest):
        manifest["scenes"][1]["operation"] = None
    with pytest.raises(ContractError, match="候选场景缺少已声明操作"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_read_scene_with_operation_rejected(tmp_path):
    def mutate(manifest):
        manifest["scenes"][0]["operation"] = "review_lab.save_note"
    with pytest.raises(ContractError, match="只读场景不能声明写操作"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_write_operation_model_visible_rejected(tmp_path):
    def mutate(manifest):
        manifest["operations"][0]["model_visible"] = True
    with pytest.raises(ContractError, match="模型可见|model_visible"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_missing_entry_rejected(tmp_path):
    def mutate(manifest):
        manifest["pages"][0]["entry"] = "web/Absent.jsx"
    with pytest.raises(ContractError, match="入口不存在"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_entry_escape_rejected(tmp_path):
    def mutate(manifest):
        manifest["backend"] = "../../outside.py:make_domain"
    with pytest.raises(ContractError, match="越出领域包"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_undeclared_tool_rejected(tmp_path):
    def mutate(manifest):
        manifest["scenes"][1]["tools"] = ["review_lab.secret_tool"]
    with pytest.raises(ContractError, match="未注册的步骤"):
        read_manifest(patched(tmp_path, REVIEW, mutate))


def test_domain_code_manifest_mismatch_rejected(tmp_path):
    def mutate(manifest):
        manifest["operations"].append(
            {"id": "review_lab.extra_op", "effect": "local_write",
             "page_policy": "direct", "model_visible": False})
    with pytest.raises(ContractError, match="操作与清单声明不一致"):
        load_domain(patched(tmp_path, REVIEW, mutate))
