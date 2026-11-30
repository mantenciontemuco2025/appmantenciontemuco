"""Operational KPI reporting for administrators and supervisors."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import re
import unicodedata
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Date, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.dependencies import require_roles
from app.db.session import get_db
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder
from app.models.area import Area
from app.models.material_catalog import MaterialCatalog
from app.models.plant_area import PlantArea
from app.models.plant_area_merge import PlantAreaMergeHistory
from app.models.section_merge import SectionMergeHistory
from app.schemas.kpi import (
    KpiMaintenanceRow,
    KpiMonthRow,
    KpiAreaRow,
    KpiAreaTypeRow,
    KpiResponse,
    KpiSectionRow,
    KpiSummary,
    KpiWorkerRow,
    KpiWorkerDetailRow,
    KpiExternalWorkRow,
    KpiExternalCostRow,
    KpiMaterialRow,
)


router = APIRouter(prefix="/api/kpis", tags=["kpis"])
manager_roles = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)
EXECUTED_STATUSES = {"COMPLETED", "APPROVED"}
VALID_MAINTENANCE_TYPES = {"PREVENTIVE", "CORRECTIVE", "PREDICTIVE", "PROYECTO", "MONTAJE"}
MONTH_NAMES = (
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
)
COMPLIANCE_TARGET_PERCENT = 90.0
KPI_CACHE_TTL_SECONDS = 15
KPI_CACHE_MAX_ENTRIES = 128
_KPI_CACHE: dict[tuple, tuple[float, KpiResponse]] = {}
_KPI_CACHE_LOCK = Lock()


def _kpi_cache_key(
    current_user: User,
    start: date,
    end: date,
    area_id: int | None,
    plant_area: str | None,
    section_name: str | None,
    maintenance_type: str | None,
) -> tuple:
    role = getattr(current_user.role, "value", current_user.role)
    allowed_areas = tuple(sorted(current_user.area_ids or []))
    return (
        current_user.id,
        str(role),
        allowed_areas,
        start.isoformat(),
        end.isoformat(),
        area_id,
        (plant_area or "").strip().upper(),
        (section_name or "").strip().lower(),
        (maintenance_type or "").strip().upper(),
    )


def _get_cached_kpi(key: tuple) -> KpiResponse | None:
    now = monotonic()
    with _KPI_CACHE_LOCK:
        entry = _KPI_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _KPI_CACHE.pop(key, None)
            return None
        return value


def _store_cached_kpi(key: tuple, value: KpiResponse) -> None:
    now = monotonic()
    with _KPI_CACHE_LOCK:
        expired = [cache_key for cache_key, (expires_at, _) in _KPI_CACHE.items() if expires_at <= now]
        for cache_key in expired:
            _KPI_CACHE.pop(cache_key, None)
        _KPI_CACHE[key] = (now + KPI_CACHE_TTL_SECONDS, value)
        while len(_KPI_CACHE) > KPI_CACHE_MAX_ENTRIES:
            _KPI_CACHE.pop(next(iter(_KPI_CACHE)))


def _area_key(value: str | None) -> str:
    normalized = unicodedata.normalize("NFD", " ".join((value or "").split())).casefold()
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn")


async def _active_area_aliases(db: AsyncSession):
    rows = (await db.execute(
        select(PlantAreaMergeHistory, PlantArea.name)
        .join(PlantArea, PlantArea.id == PlantAreaMergeHistory.canonical_plant_area_id)
        .where(PlantAreaMergeHistory.status == "ACTIVE")
    )).all()
    name_by_key: dict[str, str] = {}
    id_by_key: dict[str, int] = {}
    labels_by_id: dict[int, set[str]] = {}
    for merge, canonical_name in rows:
        area_id = merge.canonical_plant_area_id
        display_name = canonical_name.strip().upper()
        labels = labels_by_id.setdefault(area_id, {display_name})
        name_by_key[_area_key(canonical_name)] = display_name
        id_by_key[_area_key(canonical_name)] = area_id
        for alias in merge.source_plant_area_names or []:
            labels.add(alias.strip().upper())
            name_by_key[_area_key(alias)] = display_name
            id_by_key[_area_key(alias)] = area_id
    return name_by_key, id_by_key, labels_by_id


async def _active_section_aliases(db: AsyncSession):
    rows = (await db.execute(
        select(SectionMergeHistory, Area.name)
        .join(Area, Area.id == SectionMergeHistory.canonical_section_id)
        .where(SectionMergeHistory.status == "ACTIVE")
    )).all()
    name_by_key: dict[str, str] = {}
    labels_by_canonical: dict[str, set[str]] = {}
    for merge, canonical_name in rows:
        display_name = canonical_name.strip()
        key = _area_key(display_name)
        labels_by_canonical.setdefault(key, {display_name})
        name_by_key[key] = display_name
        for alias in merge.source_section_names or []:
            alias_key = _area_key(alias)
            labels_by_canonical[key].add(alias.strip())
            name_by_key[alias_key] = display_name
    return name_by_key, labels_by_canonical


def _parse_estimated_minutes(value: str | None) -> float:
    """Parse the legacy duration text used by older and open OTs."""
    if not value:
        return 0.0
    text = value.strip().lower().replace(",", ".")
    hours = re.search(r"(\d+(?:\.\d+)?)\s*h(?:oras?)?", text)
    minutes = re.search(r"(\d+(?:\.\d+)?)\s*m(?:in(?:utos?)?)?", text)
    total = 0.0
    if hours:
        total += float(hours.group(1)) * 60
    if minutes:
        total += float(minutes.group(1))
    if total:
        return total
    try:
        return float(text) * 60
    except ValueError:
        return 0.0


def _parse_external_amount(value: str | None) -> float:
    """Parse the legacy OC amount text into a non-negative numeric value.

    External OT amounts have historically been stored as text. Accept the
    common Chilean formats (``$1.250.000``, ``1.250.000,50`` and ``1250000``)
    while ignoring empty or malformed values.
    """
    if not value:
        return 0.0
    text = re.sub(r"[^0-9,.-]", "", value.strip())
    if not text or text in {"-", ".", ","}:
        return 0.0
    negative = text.startswith("-")
    text = text.lstrip("-")
    if not text:
        return 0.0

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            normalized = text.replace(".", "").replace(",", ".")
        else:
            normalized = text.replace(",", "")
    elif "," in text:
        parts = text.split(",")
        normalized = "".join(parts[:-1]) + "." + parts[-1] if len(parts[-1]) in {1, 2} else "".join(parts)
    elif "." in text:
        parts = text.split(".")
        normalized = "".join(parts) if len(parts) > 1 and len(parts[-1]) == 3 else text
    else:
        normalized = text

    try:
        amount = float(normalized)
    except ValueError:
        return 0.0
    return round(amount, 2) if amount > 0 and not negative else 0.0


def _duration_minutes(wo: WorkOrder) -> float:
    status = str(getattr(wo.status, "value", wo.status)).upper()
    if status in EXECUTED_STATUSES:
        declared = wo.worked_duration_minutes
        if declared is not None and declared > 0:
            return float(declared)
        if wo.actual_duration_minutes is not None and wo.actual_duration_minutes > 0:
            return float(wo.actual_duration_minutes)
    return _parse_estimated_minutes(wo.estimated_time)


def _report_date(wo: WorkOrder) -> date:
    if wo.execution_date:
        return wo.execution_date
    if wo.scheduled_date:
        return wo.scheduled_date
    created = wo.created_at
    if isinstance(created, datetime):
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return created.date()
    return created


def _material_code_tokens(value: str | None) -> set[str]:
    """Return the distinct material codes stored in an OT.

    The picker persists codes separated by hyphens. A set is intentional:
    the KPI measures OTs that used a code, so an accidental repeated token in
    legacy text must not inflate the count for that same OT.
    """
    return {
        token.strip().upper()
        for token in re.split(r"\s*-\s*", value or "")
        if token.strip()
    }


@router.get("", response_model=KpiResponse)
async def get_kpis(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    area_id: int | None = Query(default=None, ge=1),
    plant_area: str | None = Query(default=None),
    section_name: str | None = Query(default=None),
    maintenance_type: str | None = Query(default=None),
    current_user: User = Depends(manager_roles),
    db: AsyncSession = Depends(get_db),
):
    today = date.today()
    start = date_from or date(today.year, 1, 1)
    end = date_to or today
    if start > end:
        raise HTTPException(status_code=400, detail="La fecha inicial no puede ser posterior a la fecha final")

    selected_type = maintenance_type.upper() if maintenance_type else None
    if selected_type and selected_type not in VALID_MAINTENANCE_TYPES:
        raise HTTPException(status_code=400, detail="Tipo de mantenimiento no válido")

    area_name_by_key, area_id_by_key, area_labels_by_id = await _active_area_aliases(db)
    requested_area_id = area_id_by_key.get(_area_key(plant_area)) if plant_area and plant_area.strip() else None
    cache_area = plant_area
    if requested_area_id is not None:
        cache_area = area_name_by_key.get(_area_key(plant_area), plant_area)
    cache_key = _kpi_cache_key(current_user, start, end, area_id, cache_area, section_name, selected_type)
    cached = _get_cached_kpi(cache_key)
    if cached is not None:
        return cached

    report_date = func.coalesce(
        WorkOrder.execution_date,
        WorkOrder.scheduled_date,
        cast(WorkOrder.created_at, Date),
    )
    date_filter = or_(
        and_(
            WorkOrder.execution_date.is_not(None),
            WorkOrder.execution_date >= start,
            WorkOrder.execution_date <= end,
        ),
        and_(
            WorkOrder.execution_date.is_(None),
            WorkOrder.scheduled_date.is_not(None),
            WorkOrder.scheduled_date >= start,
            WorkOrder.scheduled_date <= end,
        ),
        and_(
            WorkOrder.execution_date.is_(None),
            WorkOrder.scheduled_date.is_(None),
            cast(WorkOrder.created_at, Date) >= start,
            cast(WorkOrder.created_at, Date) <= end,
        ),
    )
    query = (
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.area),
            selectinload(WorkOrder.participants),
            selectinload(WorkOrder.responsible_user),
        )
        .where(
            date_filter,
            or_(
                WorkOrder.is_hallazgo_report.is_(False),
                WorkOrder.hallazgo_status == "CONVERTED",
            ),
        )
    )

    if current_user.role == UserRole.SUPERVISOR:
        allowed_areas = current_user.area_ids
        if not allowed_areas:
            query = query.where(WorkOrder.id == -1)
        else:
            query = query.where(WorkOrder.area_id.in_(allowed_areas))
    if area_id is not None:
        query = query.where(WorkOrder.area_id == area_id)
    if plant_area and plant_area.strip():
        if requested_area_id is not None:
            legacy_labels = area_labels_by_id.get(requested_area_id, {plant_area.strip().upper()})
            query = query.where(func.upper(func.trim(WorkOrder.plant_area)).in_(legacy_labels))
        else:
            query = query.where(WorkOrder.plant_area == plant_area.strip().upper())
    section_name_by_key, section_labels_by_canonical = await _active_section_aliases(db)
    if section_name and section_name.strip():
        requested = section_name.strip()
        canonical_key = _area_key(requested)
        canonical_label = section_name_by_key.get(canonical_key, requested)
        labels = section_labels_by_canonical.get(_area_key(canonical_label), {canonical_label})
        query = query.where(func.lower(func.coalesce(WorkOrder.section_name, "")).in_([label.lower() for label in labels]))
    if selected_type:
        query = query.where(WorkOrder.maintenance_type == selected_type)

    orders = (await db.execute(query.order_by(report_date, WorkOrder.ot_number))).scalars().all()
    # All relationships needed below were eagerly loaded. Release the
    # connection before the in-memory KPI aggregation and response building.
    await db.commit()

    status_counts: dict[str, int] = defaultdict(int)
    type_counts: dict[str, dict[str, float]] = defaultdict(lambda: {"total": 0, "completed": 0, "minutes": 0.0})
    worker_counts: dict[int, dict[str, float | str]] = {}
    worker_detail_counts: dict[tuple[int, str, str], dict[str, float | str]] = {}
    external_counts: dict[tuple[str, str, str, str], dict[str, float | int | str | None]] = {}
    external_cost_counts: dict[str, dict[str, float | int]] = {}
    material_counts: Counter[str] = Counter()
    area_counts: dict[str, dict[str, float | int]] = {}
    area_type_counts: dict[tuple[str, str], dict[str, float | int]] = {}
    section_counts: dict[tuple[str, str], dict[str, float | int]] = {}
    month_counts: dict[str, dict[str, float | int]] = {}
    planned = executed_planned = completed = total_minutes = total_person_minutes = 0
    external_ots = 0
    external_minutes = 0.0
    external_cost_total = 0.0
    external_cost_ots = 0
    external_cost_missing_ots = 0
    overdue_ots = stale_pending_ots = 0
    stale_cutoff = today - timedelta(days=7)

    for wo in orders:
        material_counts.update(_material_code_tokens(wo.material_codes))
        status = str(getattr(wo.status, "value", wo.status)).upper()
        status_counts[status] += 1
        is_completed = status in EXECUTED_STATUSES
        if is_completed:
            completed += 1
        if wo.is_planned:
            planned += 1
            if is_completed:
                executed_planned += 1

        minutes = _duration_minutes(wo)
        total_minutes += minutes
        kind = str(wo.maintenance_type).upper()
        type_row = type_counts[kind]
        type_row["total"] += 1
        type_row["completed"] += int(is_completed)
        type_row["minutes"] += minutes

        if (
            status in {"PENDING", "IN_PROGRESS"}
            and wo.due_date is not None
            and wo.due_date < today
        ):
            overdue_ots += 1
        age_date = wo.scheduled_date or wo.request_date
        if age_date is None and wo.created_at:
            created = wo.created_at
            if isinstance(created, datetime):
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                age_date = created.date()
        if status in {"PENDING", "IN_PROGRESS"} and age_date and age_date < stale_cutoff:
            stale_pending_ots += 1

        # ``plant_area`` is the general area. The legacy ``area`` relation is
        # the section catalog and must never be used as an area fallback.
        raw_area = (wo.plant_area or "").strip()
        area = area_name_by_key.get(_area_key(raw_area), raw_area) or "Sin área"
        area_row = area_counts.setdefault(area, {
            "total": 0, "completed": 0, "minutes": 0.0,
            "preventive": 0, "corrective": 0,
        })
        area_row["total"] += 1
        area_row["completed"] += int(is_completed)
        area_row["minutes"] += minutes
        area_row["preventive"] += int(kind == "PREVENTIVE")
        area_row["corrective"] += int(kind == "CORRECTIVE")

        area_type_key = (area, kind)
        area_type_row = area_type_counts.setdefault(area_type_key, {
            "total": 0, "completed": 0, "minutes": 0.0,
        })
        area_type_row["total"] += 1
        area_type_row["completed"] += int(is_completed)
        area_type_row["minutes"] += minutes

        section_value = wo.section_name or (wo.area.name if wo.area else None)
        section_raw = (section_value or "Sin sección").strip() or "Sin sección"
        section = section_name_by_key.get(_area_key(section_raw), section_raw)
        section_key = (area, section)
        section_row = section_counts.setdefault(section_key, {
            "total": 0, "completed": 0, "minutes": 0.0,
            "preventive": 0, "corrective": 0,
        })
        section_row["total"] += 1
        section_row["completed"] += int(is_completed)
        section_row["minutes"] += minutes
        section_row["preventive"] += int(kind == "PREVENTIVE")
        section_row["corrective"] += int(kind == "CORRECTIVE")

        report_month = _report_date(wo).strftime("%Y-%m")
        month_row = month_counts.setdefault(report_month, {
            "total": 0, "completed": 0, "planned": 0,
            "executed_planned": 0, "minutes": 0.0,
        })
        month_row["total"] += 1
        month_row["completed"] += int(is_completed)
        month_row["planned"] += int(wo.is_planned)
        month_row["executed_planned"] += int(wo.is_planned and is_completed)
        month_row["minutes"] += minutes

        participants = [] if wo.is_external_work else list(wo.participants or [])
        if not wo.is_external_work and not participants and wo.responsible_user:
            participants = [wo.responsible_user]
        total_person_minutes += minutes * len(participants)
        for worker in participants:
            row = worker_counts.setdefault(worker.id, {
                "name": worker.full_name, "assigned": 0, "completed": 0, "minutes": 0.0,
            })
            row["assigned"] += 1
            row["completed"] += int(is_completed)
            # Each participant receives the full OT duration, per the agreed rule.
            row["minutes"] += minutes
            detail_key = (worker.id, area, kind)
            detail_row = worker_detail_counts.setdefault(detail_key, {
                "name": worker.full_name, "area": area, "kind": kind,
                "assigned": 0, "completed": 0, "minutes": 0.0,
            })
            detail_row["assigned"] += 1
            detail_row["completed"] += int(is_completed)
            detail_row["minutes"] += minutes

        if wo.is_external_work and wo.external_executor_name:
            external_ots += 1
            external_minutes += minutes
            external_amount = _parse_external_amount(wo.external_oc_amount)
            if external_amount > 0:
                external_cost_total += external_amount
                external_cost_ots += 1
            else:
                external_cost_missing_ots += 1
            company_key = (wo.external_company or "Sin empresa").strip() or "Sin empresa"
            cost_row = external_cost_counts.setdefault(company_key, {
                "total": 0,
                "with_cost": 0,
                "amount": 0.0,
            })
            cost_row["total"] += 1
            cost_row["with_cost"] += int(external_amount > 0)
            cost_row["amount"] += external_amount
            external_key = (
                wo.external_executor_name,
                wo.external_company or "",
                area,
                kind,
            )
            external_row = external_counts.setdefault(external_key, {
                "name": wo.external_executor_name,
                "company": wo.external_company,
                "area": area,
                "kind": kind,
                "total": 0,
                "completed": 0,
                "minutes": 0.0,
            })
            external_row["total"] += 1
            external_row["completed"] += int(is_completed)
            external_row["minutes"] += minutes

    def hours(minutes: float) -> float:
        return round(minutes / 60, 2)

    maintenance_rows = [
        KpiMaintenanceRow(
            maintenance_type=kind,
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(row["minutes"]),
        )
        for kind, row in sorted(type_counts.items())
    ]
    worker_detail_rows = [
        KpiWorkerDetailRow(
            user_id=user_id,
            worker_name=str(row["name"]),
            area_name=str(row["area"]),
            maintenance_type=str(row["kind"]),
            assigned_ots=int(row["assigned"]),
            completed_ots=int(row["completed"]),
            person_hours=hours(row["minutes"]),
        )
        for (user_id, _area, _kind), row in sorted(
            worker_detail_counts.items(),
            key=lambda item: (str(item[1]["name"]).lower(), str(item[1]["area"]).lower(), str(item[1]["kind"])),
        )
    ]
    worker_rows = [
        KpiWorkerRow(
            user_id=user_id,
            worker_name=str(row["name"]),
            assigned_ots=int(row["assigned"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(row["minutes"]),
            person_hours=hours(row["minutes"]),
        )
        for user_id, row in sorted(worker_counts.items(), key=lambda item: str(item[1]["name"]).lower())
    ]
    external_rows = [
        KpiExternalWorkRow(
            executor_name=str(row["name"]),
            company=row["company"] if row["company"] else None,
            area_name=str(row["area"]),
            maintenance_type=str(row["kind"]),
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(float(row["minutes"])),
        )
        for _key, row in sorted(
            external_counts.items(),
            key=lambda item: (
                str(item[1]["name"]).lower(),
                str(item[1]["area"]).lower(),
                str(item[1]["kind"]),
            ),
        )
    ]
    external_cost_rows = [
        KpiExternalCostRow(
            company=company,
            total_ots=int(row["total"]),
            ots_with_cost=int(row["with_cost"]),
            total_amount=round(float(row["amount"]), 2),
        )
        for company, row in sorted(
            external_cost_counts.items(),
            key=lambda item: (-float(item[1]["amount"]), item[0].lower()),
        )
    ]
    section_rows = [
        KpiSectionRow(
            area_name=area,
            section_name=section,
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(row["minutes"]),
            preventive_ots=int(row["preventive"]),
            corrective_ots=int(row["corrective"]),
        )
        for (area, section), row in sorted(section_counts.items())
    ]
    area_rows = [
        KpiAreaRow(
            area_name=area,
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(row["minutes"]),
            preventive_ots=int(row["preventive"]),
            corrective_ots=int(row["corrective"]),
        )
        for area, row in sorted(area_counts.items())
    ]
    area_type_rows = [
        KpiAreaTypeRow(
            area_name=area,
            maintenance_type=kind,
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            total_hours=hours(row["minutes"]),
        )
        for (area, kind), row in sorted(area_type_counts.items())
    ]
    month_rows = [
        KpiMonthRow(
            month=key,
            total_ots=int(row["total"]),
            completed_ots=int(row["completed"]),
            planned_ots=int(row["planned"]),
            executed_planned_ots=int(row["executed_planned"]),
            compliance_percent=round(
                int(row["executed_planned"]) * 100 / int(row["planned"]), 1
            ) if row["planned"] else None,
            total_hours=hours(row["minutes"]),
        )
        for key, row in sorted(month_counts.items())
    ]

    material_catalog_rows = []
    if material_counts:
        catalog_result = await db.execute(
            select(MaterialCatalog).where(MaterialCatalog.code.in_(list(material_counts)))
        )
        material_catalog_rows = list(catalog_result.scalars().all())
        await db.commit()
    catalog_by_code = {row.code.upper(): row for row in material_catalog_rows}
    material_rows = [
        KpiMaterialRow(
            code=code,
            description=catalog_by_code[code].description if code in catalog_by_code else None,
            family=catalog_by_code[code].family if code in catalog_by_code else None,
            times_used=count,
        )
        for code, count in sorted(material_counts.items(), key=lambda item: (-item[1], item[0]))
    ]

    response = KpiResponse(
        generated_at=datetime.now(timezone.utc),
        date_from=start,
        date_to=end,
        summary=KpiSummary(
            total_ots=len(orders),
            completed_ots=completed,
            pending_ots=status_counts["PENDING"],
            in_progress_ots=status_counts["IN_PROGRESS"],
            cancelled_ots=status_counts["CANCELLED"],
            planned_ots=planned,
            executed_planned_ots=executed_planned,
            compliance_percent=round(executed_planned * 100 / planned, 1) if planned else None,
            compliance_target_percent=COMPLIANCE_TARGET_PERCENT,
            total_hours=hours(total_minutes),
            total_person_hours=hours(total_person_minutes),
            external_ots=external_ots,
            external_hours=hours(external_minutes),
            external_cost_total=round(external_cost_total, 2),
            external_cost_ots=external_cost_ots,
            external_cost_missing_ots=external_cost_missing_ots,
            average_hours_per_ot=hours(total_minutes / len(orders)) if orders else 0.0,
            overdue_ots=overdue_ots,
            stale_pending_ots=stale_pending_ots,
        ),
        by_maintenance_type=maintenance_rows,
        by_worker=worker_rows,
        by_worker_detail=worker_detail_rows,
        by_external_work=external_rows,
        by_external_cost=external_cost_rows,
        by_area=area_rows,
        by_area_type=area_type_rows,
        by_section=section_rows,
        by_month=month_rows,
        by_material=material_rows,
    )
    # Keep identical reports in memory briefly so several dashboard requests
    # do not repeat the same database work. The cache is process-local and
    # expires quickly, so OT changes become visible without manual invalidation.
    _store_cached_kpi(cache_key, response)
    return response
