"""质量评分单位迁移专用路由。

覆盖：迁移回填（幂等）、部署切换/模拟回滚、新旧两套读入口受理更正、
按原报告及当时单位查询、看板趋势/边界/告警、旧图表读入口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.quality import CorrectionSource, DeploymentMode, MetricValue, ScoreParseError, Unit
from app.quality_runtime import get_runtime

router = APIRouter(prefix="/api/quality-migration", tags=["质量评分迁移"])


# ---------- 请求/响应模型 ----------

class MigratePayload(BaseModel):
    report_id: int | None = None


class TransitionPayload(BaseModel):
    reason: str = "手动切换部署模式"


class V2CorrectionPayload(BaseModel):
    report_id: int
    value: str
    unit: str
    source: str = CorrectionSource.V2_APP.value


class LegacyCorrectionPayload(BaseModel):
    report_id: int
    raw: str


class UnitQueryPayload(BaseModel):
    report_id: int
    unit: str


class ThresholdPayload(BaseModel):
    min_quality_score: str = "0.9"
    max_duplication_rate: str = "0.05"


class SnapshotPayload(BaseModel):
    entity_code: str
    quality_value: str
    quality_unit: str
    golden_count: int = 0
    duplication_value: str | None = None
    duplication_unit: str | None = None


class BoundaryPayload(BaseModel):
    value: str = "100"
    unit: str = Unit.PERCENT.value


# ---------- 引导与总览 ----------

@router.post("/scenario/bootstrap")
def bootstrap() -> dict[str, Any]:
    rt = get_runtime()
    info = rt.bootstrap_scenario()
    info["mode"] = rt.mode().value
    return info


@router.get("/state")
def state() -> dict[str, Any]:
    rt = get_runtime()
    return {
        "mode": rt.mode().value,
        "history": rt.deployment.history,
        "thresholds": {
            "min_quality_score": rt.thresholds().min_quality_score.to_storage(),
            "max_duplication_rate": rt.thresholds().max_duplication_rate.to_storage(),
        },
        "scenario_ids": rt.scenario_ids(),
    }


# ---------- 迁移回填 ----------

@router.post("/migrate")
def migrate(payload: MigratePayload) -> dict[str, Any]:
    rt = get_runtime()
    if payload.report_id is None:
        summary = rt.migration.run()
        return {"ok": True, "summary": summary.to_dict()}
    try:
        result = rt.migration.migrate_one(payload.report_id)
    except KeyError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "result": result}


@router.get("/audit/{report_id}")
def audit(report_id: int) -> dict[str, Any]:
    rt = get_runtime()
    record = rt.migration.get_audit(report_id)
    return {"ok": record is not None, "audit": record}


@router.get("/audits")
def audits() -> dict[str, Any]:
    rt = get_runtime()
    return {"items": rt.audit_rows, "total": len(rt.audit_rows)}


# ---------- 部署切换 / 模拟回滚 ----------

@router.post("/cutover")
def cutover(payload: TransitionPayload) -> dict[str, Any]:
    rt = get_runtime()
    event = rt.cutover(payload.reason)
    return {"ok": True, "event": event, "mode": rt.mode().value}


@router.post("/rollback")
def rollback(payload: TransitionPayload) -> dict[str, Any]:
    rt = get_runtime()
    event = rt.rollback(payload.reason)
    return {"ok": True, "event": event, "mode": rt.mode().value}


# ---------- 报告读取（按原编号，视图随部署模式）----------

@router.get("/reports/{report_id}")
def open_report(report_id: int) -> dict[str, Any]:
    rt = get_runtime()
    return rt.reader.open_report(report_id)


@router.post("/reports/by-unit")
def query_by_unit(payload: UnitQueryPayload) -> dict[str, Any]:
    """迁移/回滚期间按原报告 + 当时单位查询当前评分。"""
    rt = get_runtime()
    try:
        unit = Unit(payload.unit)
        metric = rt.ledger.as_of_unit(payload.report_id, unit)
    except ValueError:
        return {"ok": False, "message": f"未知单位: {payload.unit}"}
    if metric is None:
        return {"ok": False, "message": "该报告暂无更正记录"}
    return {"ok": True, "report_id": payload.report_id, "unit": unit.value,
            "metric": metric.to_storage(), "display": metric.format(places=2)}


# ---------- 更正：新版应用（带单位）----------

@router.post("/corrections/v2")
def correction_v2(payload: V2CorrectionPayload) -> dict[str, Any]:
    rt = get_runtime()
    try:
        unit = Unit(payload.unit)
    except ValueError:
        return {"ok": False, "message": f"未知单位: {payload.unit}"}
    try:
        source = CorrectionSource(payload.source)
    except ValueError:
        source = CorrectionSource.V2_APP
    return rt.ledger.apply_correction(
        payload.report_id, value=payload.value, unit=unit, source=source
    )


# ---------- 更正：旧读入口（旧字符串，受理即显式解析，回执说明回滚可用性）----------

@router.post("/corrections/legacy")
def correction_legacy(payload: LegacyCorrectionPayload) -> dict[str, Any]:
    rt = get_runtime()
    return rt.ledger.apply_correction(
        payload.report_id, raw=payload.raw, source=CorrectionSource.LEGACY_ENTRY
    )


@router.get("/corrections/{report_id}")
def correction_history(report_id: int) -> dict[str, Any]:
    rt = get_runtime()
    return {
        "report_id": report_id,
        "items": rt.ledger.history_of(report_id),
        "current": rt.ledger.current_correction(report_id),
    }


# ---------- 治理看板：刷新、趋势、边界、旧图表 ----------

@router.post("/dashboard/snapshot")
def refresh_snapshot(payload: SnapshotPayload) -> dict[str, Any]:
    rt = get_runtime()
    try:
        quality = MetricValue.of(payload.quality_value, payload.quality_unit)
        if payload.duplication_value is not None and payload.duplication_unit is not None:
            duplication = MetricValue.of(payload.duplication_value, payload.duplication_unit)
        else:
            duplication = rt.duplication_rate()
        snapshot = rt.dashboard.refresh_snapshot(
            entity_code=payload.entity_code,
            quality_score=quality,
            duplication_rate=duplication,
            golden_count=payload.golden_count,
        )
    except (ScoreParseError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "snapshot": snapshot}


@router.get("/dashboard/trend/{entity_code}")
def trend(entity_code: str) -> dict[str, Any]:
    rt = get_runtime()
    return {"entity_code": entity_code, "series": rt.dashboard.trend(entity_code)}


@router.get("/dashboard/legacy-chart/{entity_code}")
def legacy_chart(entity_code: str) -> dict[str, Any]:
    """旧图表读入口：字符串列 + 单位说明，供尚未下线的旧看板使用。"""
    rt = get_runtime()
    return {
        "entity_code": entity_code,
        "reader": "legacy_chart",
        "mode": rt.mode().value,
        "series": rt.dashboard.legacy_series(entity_code),
    }


@router.post("/dashboard/boundary")
def boundary(payload: BoundaryPayload) -> dict[str, Any]:
    """按数值指标查边界，例如按 100% 查看满分报告是否仍被误判越界。"""
    rt = get_runtime()
    try:
        target = MetricValue.of(payload.value, payload.unit)
    except ScoreParseError as exc:
        return {"ok": False, "message": str(exc)}
    items = rt.dashboard.boundary_lookup(target)
    return {
        "ok": True,
        "query": target.to_storage(),
        "count": len(items),
        "items": items,
        "note": "100% 是 percent 单位合法上边界，数值比较下不再触发评分越界",
    }


@router.post("/dashboard/thresholds")
def set_thresholds(payload: ThresholdPayload) -> dict[str, Any]:
    rt = get_runtime()
    from app.quality import Thresholds

    try:
        rt.dashboard.set_thresholds(Thresholds(
            min_quality_score=MetricValue.of(payload.min_quality_score, Unit.RATIO),
            max_duplication_rate=MetricValue.of(payload.max_duplication_rate, Unit.RATIO),
        ))
    except ScoreParseError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "thresholds": {
        "min_quality_score": rt.thresholds().min_quality_score.to_storage(),
        "max_duplication_rate": rt.thresholds().max_duplication_rate.to_storage(),
    }}
