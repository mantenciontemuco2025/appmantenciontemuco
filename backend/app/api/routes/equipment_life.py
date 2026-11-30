"""Equipment life sheets: database history plus Google Drive copies."""

import asyncio
import logging
import secrets
from pathlib import PurePath
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.dependencies import get_current_user, require_roles
from app.core.config import settings
from app.db.session import async_session, get_db
from app.models.equipment import Equipment
from app.models.equipment_legacy_life import EquipmentLegacyLifeRecord
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.models.work_order_evidence import WorkOrderEvidence
from app.schemas.equipment_life import (
    EquipmentLifeBackfillAccepted,
    EquipmentLifeBackfillPayload,
    EquipmentLifeBackfillResult,
    EquipmentLifeBackfillStatus,
    EquipmentLifeDetail,
    EquipmentLegacyLifeCreateResult,
    EquipmentLegacyLifeDeleteResult,
    EquipmentLegacyLifeEditPayload,
    EquipmentLegacyLifeEditResult,
    EquipmentLegacyLifeImportPayload,
    EquipmentLegacyLifeImportResult,
    EquipmentLegacyLifeRecordView,
    EquipmentLifeEvidence,
    EquipmentLifeRecord,
    EquipmentLifeSummary,
    EquipmentLifeWorkOrderView,
    PublicEquipmentLifeDetail,
    PublicEquipmentLifeRecord,
)
from app.services import equipment_life as life_service
from app.services import google_drive as drive_service


router = APIRouter(prefix="/api/equipment-life", tags=["equipment-life"])
admin_only = require_roles(UserRole.ADMIN)
_equipment_life_backfill_lock = asyncio.Lock()
_equipment_life_backfill_task: asyncio.Task | None = None
_equipment_life_backfill_state = EquipmentLifeBackfillStatus(status="idle")
logger = logging.getLogger(__name__)


def _eligible_work_order(wo: WorkOrder, include_drafts: bool = False) -> bool:
    status_value = str(getattr(wo.status, "value", wo.status) or "").upper()
    if not include_drafts and status_value == WorkOrderStatus.DRAFT.value:
        return False
    if wo.is_hallazgo_report and wo.hallazgo_status != "CONVERTED":
        return False
    return True


def _work_order_event_date(wo: WorkOrder):
    return wo.execution_date or wo.scheduled_date or wo.request_date or (
        wo.created_at.date() if isinstance(wo.created_at, datetime) else wo.created_at
    )


def _performer_name(wo: WorkOrder) -> str | None:
    if wo.is_external_work:
        return wo.external_executor_name or wo.external_company or "Trabajo externo"
    if wo.completed_by_user:
        return wo.completed_by_user.full_name
    if wo.responsible_user:
        return wo.responsible_user.full_name
    return wo.requested_by


def _summary(equipment: Equipment, work_order_count: int, legacy_record_count: int = 0) -> EquipmentLifeSummary:
    return EquipmentLifeSummary(
        equipment_id=equipment.id,
        equipment_name=equipment.name,
        section_name=equipment.area.name if equipment.area else None,
        plant_area_name=equipment.plant_area.name if equipment.plant_area else None,
        work_order_count=work_order_count,
        legacy_record_count=legacy_record_count,
        life_sheet_file_id=equipment.life_sheet_file_id,
        life_sheet_url=equipment.life_sheet_url,
        life_sheet_sync_status=equipment.life_sheet_sync_status,
        life_sheet_sync_error=equipment.life_sheet_sync_error,
        life_sheet_synced_at=equipment.life_sheet_synced_at,
    )


def _records(work_orders: list[WorkOrder]) -> list[EquipmentLifeRecord]:
    result = []
    for wo in sorted(work_orders, key=lambda item: (_work_order_event_date(item) or datetime.min.date(), item.ot_number)):
        observations = (wo.observations or "").strip()
        completion_notes = (wo.completion_notes or "").strip()
        if completion_notes and completion_notes != observations:
            observations = f"{observations} | {completion_notes}" if observations else completion_notes
        result.append(
            EquipmentLifeRecord(
                work_order_id=wo.id,
                ot_number=wo.ot_number,
                original_ot_number=wo.original_ot_number,
                event_date=_work_order_event_date(wo),
                title=wo.title,
                description=wo.description,
                performed_by=_performer_name(wo),
                authorized_by=(
                    (wo.approved_by_user.full_name if wo.approved_by_user else None)
                    or wo.approved_by
                ),
                observations=observations or None,
                resources_required=(wo.resources_required or "").strip() or None,
                worked_duration=life_service._worked_duration_text(wo) or None,
                google_ot_url=wo.google_ot_url,
                status=life_service._status_text(wo.status),
                maintenance_type=life_service._maintenance_text(wo.maintenance_type),
            )
        )
    return result


async def _load_catalog_and_orders(db: AsyncSession, include_drafts: bool = False):
    equipment_result = await db.execute(
        select(Equipment)
        .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
        .where(Equipment.merged_into_equipment_id.is_(None))
        .order_by(Equipment.name)
    )
    equipment = list(equipment_result.scalars().all())
    order_result = await db.execute(
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.completed_by_user),
            selectinload(WorkOrder.approved_by_user),
            selectinload(WorkOrder.responsible_user),
        )
        .where(WorkOrder.equipment_id.is_not(None))
        .order_by(WorkOrder.execution_date, WorkOrder.ot_number)
    )
    orders_by_equipment: dict[int, list[WorkOrder]] = {item.id: [] for item in equipment}
    for wo in order_result.scalars().all():
        if _eligible_work_order(wo, include_drafts):
            orders_by_equipment.setdefault(wo.equipment_id, []).append(wo)
    return equipment, orders_by_equipment


async def sync_equipment_from_database(
    db: AsyncSession,
    equipment_id: int,
    *,
    include_drafts: bool = False,
) -> dict | None:
    """Refresh one equipment sheet from current DB data.

    This helper is used by the OT lifecycle after a worker finishes a job. It
    deliberately swallows Drive errors at the caller so a Drive outage never
    prevents the OT from being saved.
    """
    equipment = await db.scalar(
        select(Equipment)
        .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
        .where(Equipment.id == equipment_id)
    )
    if equipment and equipment.merged_into_equipment_id is not None:
        equipment_id = equipment.merged_into_equipment_id
        equipment = await db.scalar(
            select(Equipment)
            .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
            .where(Equipment.id == equipment_id)
        )
    if equipment is None:
        return None
    result = await db.execute(
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.completed_by_user),
            selectinload(WorkOrder.approved_by_user),
            selectinload(WorkOrder.responsible_user),
        )
        .where(WorkOrder.equipment_id == equipment_id)
    )
    work_orders = [wo for wo in result.scalars().all() if _eligible_work_order(wo, include_drafts)]
    legacy_records = list((await db.scalars(
        select(EquipmentLegacyLifeRecord)
        .where(EquipmentLegacyLifeRecord.equipment_id == equipment_id)
        .order_by(EquipmentLegacyLifeRecord.event_date, EquipmentLegacyLifeRecord.id)
    )).all())
    # A merge rollback can leave an existing life sheet with no remaining
    # eligible OTs. Still rewrite that file with an empty history so stale
    # rows copied during the merge are removed. Avoid creating empty sheets.
    if not work_orders and not legacy_records and not equipment.life_sheet_file_id:
        return None
    # The Drive/Sheets rewrite can take seconds. The caller has already
    # flushed the OT changes, so do not keep a PostgreSQL connection checked
    # out while waiting on Google. The equipment fields remain available
    # after commit because the session uses expire_on_commit=False.
    await db.commit()
    had_drive_sheet = bool(equipment.life_sheet_file_id)
    synced = await asyncio.to_thread(
        life_service.sync_equipment_history,
        equipment_id=equipment.id,
        equipment_name=equipment.name,
        section_name=equipment.area.name if equipment.area else None,
        plant_area_name=equipment.plant_area.name if equipment.plant_area else None,
        existing_file_id=equipment.life_sheet_file_id,
        work_orders=work_orders,
        legacy_records=legacy_records,
    )
    equipment.life_sheet_file_id = synced["file_id"]
    equipment.life_sheet_url = synced["url"]
    equipment.life_sheet_sync_status = "SYNCED"
    equipment.life_sheet_sync_error = None
    equipment.life_sheet_synced_at = datetime.now(timezone.utc)
    # Keep the public QR stable across OTs. If a QR was created before the
    # first OT, enable Drive reading when its sheet is created.
    needs_public_setup = not equipment.public_life_sheet_token
    if needs_public_setup:
        equipment.public_life_sheet_token = secrets.token_urlsafe(32)
    if needs_public_setup or not had_drive_sheet:
        try:
            await asyncio.to_thread(
                drive_service.enable_anyone_reader,
                synced["file_id"],
                synced["url"],
            )
        except Exception:  # noqa: BLE001 - QR availability must not block OT completion
            logger.exception(
                "No se pudo habilitar automáticamente el QR público del equipo %s",
                equipment.id,
            )
    return synced


@router.get("", response_model=list[EquipmentLifeSummary])
async def list_equipment_life(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    equipment, orders_by_equipment = await _load_catalog_and_orders(db)
    legacy_counts: dict[int, int] = {}
    for equipment_id, count in (await db.execute(
        select(EquipmentLegacyLifeRecord.equipment_id, func.count(EquipmentLegacyLifeRecord.id))
        .group_by(EquipmentLegacyLifeRecord.equipment_id)
    )).all():
        legacy_counts[int(equipment_id)] = int(count)
    # Materialize the response data before releasing the connection. This
    # prevents response serialization from keeping a read transaction open.
    response = [
        _summary(item, len(orders_by_equipment.get(item.id, [])), legacy_counts.get(item.id, 0))
        for item in equipment
    ]
    await db.commit()
    return response


@router.get("/status", response_model=EquipmentLifeBackfillStatus)
async def equipment_life_backfill_status(
    _: User = Depends(get_current_user),
):
    """Return the in-process status of the long-running Drive import."""
    return _equipment_life_backfill_state


@router.get("/{equipment_id}", response_model=EquipmentLifeDetail)
async def get_equipment_life(
    equipment_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    equipment = await db.scalar(
        select(Equipment)
        .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
        .where(Equipment.id == equipment_id)
    )
    if equipment and equipment.merged_into_equipment_id is not None:
        equipment_id = equipment.merged_into_equipment_id
        equipment = await db.scalar(
            select(Equipment)
            .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
            .where(Equipment.id == equipment_id)
        )
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    result = await db.execute(
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.completed_by_user),
            selectinload(WorkOrder.approved_by_user),
            selectinload(WorkOrder.responsible_user),
        )
        .where(WorkOrder.equipment_id == equipment_id)
        .order_by(WorkOrder.execution_date, WorkOrder.ot_number)
    )
    work_orders = [wo for wo in result.scalars().all() if _eligible_work_order(wo)]
    legacy_records = list((await db.scalars(
        select(EquipmentLegacyLifeRecord)
        .where(EquipmentLegacyLifeRecord.equipment_id == equipment_id)
        .order_by(EquipmentLegacyLifeRecord.event_date, EquipmentLegacyLifeRecord.id)
    )).all())
    response = EquipmentLifeDetail(
        **_summary(equipment, len(work_orders), len(legacy_records)).model_dump(),
        records=_records(work_orders),
        legacy_records=[EquipmentLegacyLifeRecordView.model_validate(item, from_attributes=True) for item in legacy_records],
    )
    # Release the read transaction before FastAPI serializes the potentially
    # large OT history response.
    await db.commit()
    return response


@router.post("/{equipment_id}/legacy-import", response_model=EquipmentLegacyLifeImportResult)
async def import_equipment_legacy_life(
    equipment_id: int,
    payload: EquipmentLegacyLifeImportPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Import one reviewed workbook into one equipment's historical timeline."""
    if len(payload.rows) > 1000:
        raise HTTPException(status_code=413, detail="Importa hasta 1000 registros por equipo a la vez.")
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    if equipment.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="Selecciona el equipo principal al que fue unificado.")
    safe_filename = PurePath(payload.source_filename.replace("\\", "/")).name[:255] or "historial-antiguo.xlsx"
    if not payload.rows:
        raise HTTPException(status_code=422, detail="No hay filas para importar.")
    fingerprints = [row.source_fingerprint for row in payload.rows]
    if len(fingerprints) != len(set(fingerprints)):
        raise HTTPException(status_code=422, detail="El archivo contiene identificadores de fila repetidos.")
    existing = set((await db.scalars(
        select(EquipmentLegacyLifeRecord.source_fingerprint).where(
            EquipmentLegacyLifeRecord.equipment_id == equipment_id,
            EquipmentLegacyLifeRecord.source_fingerprint.in_(fingerprints),
        )
    )).all())
    to_add = [row for row in payload.rows if row.source_fingerprint not in existing]
    for row in to_add:
        db.add(EquipmentLegacyLifeRecord(
            equipment_id=equipment_id,
            event_date=row.event_date,
            description=row.description.strip(),
            resources_required=(row.resources_required or "").strip() or None,
            performed_by=(row.performed_by or "").strip() or None,
            observations=(row.observations or "").strip() or None,
            source_filename=safe_filename,
            source_sheet=row.source_sheet[:200],
            source_row=row.source_row,
            source_fingerprint=row.source_fingerprint,
            created_by_user_id=current_user.id,
        ))
    await db.commit()
    sync_status = equipment.life_sheet_sync_status
    sync_error = None
    try:
        synced = await sync_equipment_from_database(db, equipment_id)
        if synced is None:
            raise RuntimeError("No se pudo preparar la hoja de vida en Drive.")
        equipment = await db.get(Equipment, equipment_id)
        sync_status = equipment.life_sheet_sync_status
        sync_error = equipment.life_sheet_sync_error
    except Exception as exc:  # imported rows remain safely stored for a later Drive retry
        logger.exception("No se pudo sincronizar el historial antiguo del equipo %s", equipment_id)
        equipment = await db.get(Equipment, equipment_id)
        if equipment:
            equipment.life_sheet_sync_status = "FAILED"
            equipment.life_sheet_sync_error = str(exc)[:500]
            await db.commit()
            sync_status = "FAILED"
            sync_error = equipment.life_sheet_sync_error
    return EquipmentLegacyLifeImportResult(
        equipment_id=equipment_id,
        imported=len(to_add),
        duplicates=len(payload.rows) - len(to_add),
        sheet_sync_status=sync_status,
        sheet_sync_error=sync_error,
    )


@router.post(
    "/{equipment_id}/legacy-records/manual",
    response_model=EquipmentLegacyLifeCreateResult,
)
async def create_manual_equipment_legacy_life_record(
    equipment_id: int,
    payload: EquipmentLegacyLifeEditPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Add one manually transcribed historical maintenance entry."""
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    if equipment.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="Selecciona el equipo principal al que fue unificado.")
    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=422, detail="La descripción del trabajo es obligatoria.")

    record = EquipmentLegacyLifeRecord(
        equipment_id=equipment_id,
        event_date=payload.event_date,
        description=description,
        resources_required=(payload.resources_required or "").strip() or None,
        performed_by=(payload.performed_by or "").strip() or None,
        observations=(payload.observations or "").strip() or None,
        source_filename="Ingresado manualmente desde la app",
        source_sheet="Registro manual",
        source_row=1,
        source_fingerprint=secrets.token_hex(32),
        created_by_user_id=current_user.id,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    sync_status = equipment.life_sheet_sync_status
    sync_error = None
    try:
        synced = await sync_equipment_from_database(db, equipment_id)
        if synced is None:
            raise RuntimeError("No se pudo preparar la hoja de vida en Drive.")
        equipment = await db.get(Equipment, equipment_id)
        sync_status = equipment.life_sheet_sync_status
        sync_error = equipment.life_sheet_sync_error
    except Exception as exc:  # the record remains saved for a later Drive retry
        logger.exception("No se pudo sincronizar el registro manual del equipo %s", equipment_id)
        equipment = await db.get(Equipment, equipment_id)
        if equipment:
            equipment.life_sheet_sync_status = "FAILED"
            equipment.life_sheet_sync_error = str(exc)[:500]
            await db.commit()
            sync_status = "FAILED"
            sync_error = equipment.life_sheet_sync_error
    return EquipmentLegacyLifeCreateResult(
        record_id=record.id,
        sheet_sync_status=sync_status,
        sheet_sync_error=sync_error,
    )


@router.put(
    "/{equipment_id}/legacy-records/{record_id}",
    response_model=EquipmentLegacyLifeEditResult,
)
async def edit_equipment_legacy_life_record(
    equipment_id: int,
    record_id: int,
    payload: EquipmentLegacyLifeEditPayload,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Edit an imported historical entry and refresh its equipment life sheet."""
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    if equipment.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="Selecciona el equipo principal al que fue unificado.")
    record = await db.scalar(
        select(EquipmentLegacyLifeRecord).where(
            EquipmentLegacyLifeRecord.id == record_id,
            EquipmentLegacyLifeRecord.equipment_id == equipment_id,
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Registro antiguo no encontrado para este equipo.")

    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=422, detail="La descripción del trabajo es obligatoria.")
    record.event_date = payload.event_date
    record.description = description
    record.resources_required = (payload.resources_required or "").strip() or None
    record.performed_by = (payload.performed_by or "").strip() or None
    record.observations = (payload.observations or "").strip() or None
    await db.commit()

    sync_status = equipment.life_sheet_sync_status
    sync_error = None
    try:
        synced = await sync_equipment_from_database(db, equipment_id)
        if synced is None:
            raise RuntimeError("No se pudo preparar la hoja de vida en Drive.")
        equipment = await db.get(Equipment, equipment_id)
        sync_status = equipment.life_sheet_sync_status
        sync_error = equipment.life_sheet_sync_error
    except Exception as exc:  # edited data stays safely saved for a later Drive retry
        logger.exception("No se pudo sincronizar el historial antiguo editado del equipo %s", equipment_id)
        equipment = await db.get(Equipment, equipment_id)
        if equipment:
            equipment.life_sheet_sync_status = "FAILED"
            equipment.life_sheet_sync_error = str(exc)[:500]
            await db.commit()
            sync_status = "FAILED"
            sync_error = equipment.life_sheet_sync_error
    return EquipmentLegacyLifeEditResult(
        record_id=record_id,
        sheet_sync_status=sync_status,
        sheet_sync_error=sync_error,
    )


@router.delete(
    "/{equipment_id}/legacy-records/{record_id}",
    response_model=EquipmentLegacyLifeDeleteResult,
)
async def delete_equipment_legacy_life_record(
    equipment_id: int,
    record_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Delete one imported historical entry and refresh the equipment life sheet."""
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    if equipment.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="Selecciona el equipo principal al que fue unificado.")
    record = await db.scalar(
        select(EquipmentLegacyLifeRecord).where(
            EquipmentLegacyLifeRecord.id == record_id,
            EquipmentLegacyLifeRecord.equipment_id == equipment_id,
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Registro antiguo no encontrado para este equipo.")

    await db.delete(record)
    await db.commit()

    sync_status = equipment.life_sheet_sync_status
    sync_error = None
    try:
        synced = await sync_equipment_from_database(db, equipment_id)
        if synced is None and equipment.life_sheet_file_id:
            raise RuntimeError("No se pudo preparar la hoja de vida en Drive.")
        equipment = await db.get(Equipment, equipment_id)
        if equipment:
            sync_status = equipment.life_sheet_sync_status
            sync_error = equipment.life_sheet_sync_error
    except Exception as exc:  # the deletion remains saved for a later Drive retry
        logger.exception("No se pudo sincronizar el historial antiguo eliminado del equipo %s", equipment_id)
        equipment = await db.get(Equipment, equipment_id)
        if equipment:
            equipment.life_sheet_sync_status = "FAILED"
            equipment.life_sheet_sync_error = str(exc)[:500]
            await db.commit()
            sync_status = "FAILED"
            sync_error = equipment.life_sheet_sync_error
    return EquipmentLegacyLifeDeleteResult(
        record_id=record_id,
        sheet_sync_status=sync_status,
        sheet_sync_error=sync_error,
    )


@router.post("/{equipment_id}/sync")
async def sync_one_equipment_life_sheet(
    equipment_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Create or refresh one equipment life sheet and its public QR link."""
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    try:
        synced = await sync_equipment_from_database(db, equipment_id)
    except Exception as exc:  # noqa: BLE001 - report one-sheet failures without touching the rest
        equipment = await db.get(Equipment, equipment_id)
        if equipment is not None:
            equipment.life_sheet_sync_status = "FAILED"
            equipment.life_sheet_sync_error = str(exc)[:500]
            await db.commit()
        logger.exception("No se pudo crear la hoja de vida del equipo %s", equipment_id)
        raise HTTPException(
            status_code=502,
            detail="No se pudo crear la hoja de vida. Revisa el error de sincronización del equipo.",
        ) from exc
    if synced is None:
        raise HTTPException(
            status_code=409,
            detail="El equipo todavía no tiene una OT elegible para incluir en su hoja de vida.",
        )
    equipment = await db.get(Equipment, equipment_id)
    await db.commit()
    return {
        "equipment_id": equipment_id,
        "life_sheet_sync_status": equipment.life_sheet_sync_status,
        "qr_ready": bool(equipment.public_life_sheet_token),
    }


@router.post("/{equipment_id}/public-link")
async def enable_equipment_life_public_link(
    equipment_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Create a stable public app token, even before the first Drive sheet exists."""
    equipment = await db.get(Equipment, equipment_id)
    if equipment and equipment.merged_into_equipment_id is not None:
        equipment_id = equipment.merged_into_equipment_id
        equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")
    if not equipment.public_life_sheet_token:
        equipment.public_life_sheet_token = secrets.token_urlsafe(32)
    await db.commit()
    if not equipment.life_sheet_file_id:
        return {"token": equipment.public_life_sheet_token, "drive_url": None, "drive_ready": False}

    file_id = equipment.life_sheet_file_id
    sheet_url = equipment.life_sheet_url
    try:
        public_url = await asyncio.to_thread(
            drive_service.enable_anyone_reader,
            file_id,
            sheet_url,
        )
    except Exception as exc:
        logger.exception("No se pudo habilitar el enlace público de la hoja de vida del equipo %s", equipment_id)
        raise HTTPException(
            status_code=502,
            detail="Google Drive no permitió compartir esta hoja de vida. Revisa los permisos de la cuenta y de la carpeta.",
        ) from exc
    return {"token": equipment.public_life_sheet_token, "drive_url": public_url, "drive_ready": True}


async def _equipment_for_public_token(
    token: str,
    db: AsyncSession,
) -> Equipment:
    equipment = await db.scalar(
        select(Equipment)
        .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
        .where(Equipment.public_life_sheet_token == token)
    )
    if equipment is None:
        raise HTTPException(status_code=404, detail="Hoja de vida pública no encontrada")
    if equipment.merged_into_equipment_id is not None:
        equipment = await db.scalar(
            select(Equipment)
            .options(selectinload(Equipment.area), selectinload(Equipment.plant_area))
            .where(Equipment.id == equipment.merged_into_equipment_id)
        )
        if equipment is None:
            raise HTTPException(status_code=404, detail="Hoja de vida pública no encontrada")
    return equipment


@router.get("/resolve-qr/{token}")
async def resolve_equipment_life_qr(
    token: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Resolve an equipment-life QR for an authenticated in-app action."""
    equipment = await _equipment_for_public_token(token, db)
    return {"equipment_id": equipment.id}


@router.get("/public/{token}", response_model=PublicEquipmentLifeDetail)
async def get_public_equipment_life(
    token: str,
    db: AsyncSession = Depends(get_db),
) -> PublicEquipmentLifeDetail:
    """Read-only equipment history available through its QR bearer token."""
    equipment = await _equipment_for_public_token(token, db)
    result = await db.execute(
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.completed_by_user),
            selectinload(WorkOrder.responsible_user),
        )
        .where(WorkOrder.equipment_id == equipment.id)
        .order_by(WorkOrder.execution_date, WorkOrder.ot_number)
    )
    work_orders = [wo for wo in result.scalars().all() if _eligible_work_order(wo)]
    legacy_records = list((await db.scalars(
        select(EquipmentLegacyLifeRecord)
        .where(EquipmentLegacyLifeRecord.equipment_id == equipment.id)
        .order_by(EquipmentLegacyLifeRecord.event_date, EquipmentLegacyLifeRecord.id)
    )).all())
    records = [
        PublicEquipmentLifeRecord(
            work_order_id=record.work_order_id,
            ot_number=record.ot_number,
            event_date=record.event_date,
            title=record.title,
            description=record.description,
            performed_by=record.performed_by,
            authorized_by=record.authorized_by,
            observations=record.observations,
            resources_required=record.resources_required,
            worked_duration=record.worked_duration,
            google_ot_url=record.google_ot_url,
            status=record.status,
            maintenance_type=record.maintenance_type,
        )
        for record in _records(work_orders)
    ]
    response = PublicEquipmentLifeDetail(
        equipment_name=equipment.name,
        section_name=equipment.area.name if equipment.area else None,
        plant_area_name=equipment.plant_area.name if equipment.plant_area else None,
        life_sheet_url=equipment.life_sheet_url,
        records=records,
        legacy_records=[EquipmentLegacyLifeRecordView.model_validate(item, from_attributes=True) for item in legacy_records],
    )
    await db.commit()
    return response


@router.get(
    "/public/{token}/work-orders/{work_order_id}",
    response_model=EquipmentLifeWorkOrderView,
)
async def get_public_equipment_life_work_order(
    token: str,
    work_order_id: int,
    db: AsyncSession = Depends(get_db),
) -> EquipmentLifeWorkOrderView:
    equipment = await _equipment_for_public_token(token, db)
    return await get_equipment_life_work_order(
        equipment_id=equipment.id,
        work_order_id=work_order_id,
        db=db,
        _=None,
    )


@router.get(
    "/public/{token}/work-orders/{work_order_id}/evidence/{evidence_id}/content"
)
async def get_public_equipment_life_evidence_content(
    token: str,
    work_order_id: int,
    evidence_id: int,
    db: AsyncSession = Depends(get_db),
):
    equipment = await _equipment_for_public_token(token, db)
    return await get_equipment_life_work_order_evidence_content(
        equipment_id=equipment.id,
        work_order_id=work_order_id,
        evidence_id=evidence_id,
        db=db,
        _=None,
    )


@router.get(
    "/equipment/{equipment_id}/work-orders/{work_order_id}",
    response_model=EquipmentLifeWorkOrderView,
)
async def get_equipment_life_work_order(
    equipment_id: int,
    work_order_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> EquipmentLifeWorkOrderView:
    """Return a read-only OT view only through its linked equipment history.

    Workers may inspect issued OTs associated with equipment, while the normal
    `/api/work-orders/{id}` access rules and fulfillment workflow stay intact.
    """
    alias = await db.get(Equipment, equipment_id)
    if alias and alias.merged_into_equipment_id is not None:
        equipment_id = alias.merged_into_equipment_id
    result = await db.execute(
        select(WorkOrder)
        .options(
            selectinload(WorkOrder.equipment).selectinload(Equipment.area),
            selectinload(WorkOrder.equipment).selectinload(Equipment.plant_area),
            selectinload(WorkOrder.area),
            selectinload(WorkOrder.created_by),
            selectinload(WorkOrder.started_by_user),
            selectinload(WorkOrder.completed_by_user),
            selectinload(WorkOrder.approved_by_user),
            selectinload(WorkOrder.responsible_user),
            selectinload(WorkOrder.supervisor_validator),
            selectinload(WorkOrder.hallazgo_reviewed_by),
            selectinload(WorkOrder.participants),
        )
        .where(
            WorkOrder.id == work_order_id,
            WorkOrder.equipment_id == equipment_id,
        )
    )
    wo = result.scalar_one_or_none()
    if wo is None or not _eligible_work_order(wo):
        # A 404 avoids confirming that an unrelated or draft OT exists.
        raise HTTPException(status_code=404, detail="OT no disponible en la hoja de vida de este equipo")

    evidence_result = await db.execute(
        select(WorkOrderEvidence)
        .where(WorkOrderEvidence.work_order_id == wo.id)
        .order_by(WorkOrderEvidence.uploaded_at, WorkOrderEvidence.id)
    )
    evidence = [
        EquipmentLifeEvidence(
            id=item.id,
            filename=item.filename,
            mime_type=item.mime_type,
            stage=item.stage,
            uploaded_by_name=item.uploaded_by_name,
            uploaded_at=item.uploaded_at,
        )
        for item in evidence_result.scalars().all()
    ]
    equipment = wo.equipment
    response = EquipmentLifeWorkOrderView(
        work_order_id=wo.id,
        equipment_id=equipment.id,
        ot_number=wo.ot_number,
        google_ot_url=wo.google_ot_url,
        original_ot_number=wo.original_ot_number,
        is_historical=wo.is_historical,
        hallazgo_folio=wo.hallazgo_folio,
        hallazgo_kind=wo.hallazgo_kind,
        hallazgo_priority=wo.hallazgo_priority,
        hallazgo_status=wo.hallazgo_status,
        hallazgo_review_notes=wo.hallazgo_review_notes,
        hallazgo_reviewed_at=wo.hallazgo_reviewed_at,
        hallazgo_reviewed_by_name=wo.hallazgo_reviewed_by.full_name if wo.hallazgo_reviewed_by else None,
        event_date=_work_order_event_date(wo),
        title=wo.title,
        description=wo.description,
        request_date=wo.request_date,
        execution_date=wo.execution_date,
        scheduled_date=wo.scheduled_date,
        due_date=wo.due_date,
        plant_area_name=wo.plant_area or (equipment.plant_area.name if equipment.plant_area else None),
        section_name=wo.section_name or (equipment.area.name if equipment.area else None),
        equipment_name=wo.equipment_name_snapshot or equipment.name,
        area_name=wo.area.name if wo.area else None,
        requested_by=wo.requested_by,
        approved_by=wo.approved_by,
        performed_by=_performer_name(wo),
        responsible_user=wo.responsible_user.full_name if wo.responsible_user else None,
        participants=[person.full_name for person in (wo.participants or [])],
        participant_names=[name.strip() for name in (wo.participant_names or "").split(",") if name.strip()],
        observations=wo.observations,
        completion_notes=wo.completion_notes,
        resources_required=wo.resources_required,
        risks=wo.risks,
        material_codes=wo.material_codes,
        maintenance_type=life_service._maintenance_text(wo.maintenance_type),
        estimated_time=wo.estimated_time,
        loto_status=wo.loto_status,
        loto_controls=wo.loto_controls or [],
        status=life_service._status_text(wo.status),
        is_planned=wo.is_planned,
        submitted_for_review=wo.submitted_for_review,
        is_external_work=wo.is_external_work,
        external_executor_name=wo.external_executor_name,
        external_company=wo.external_company,
        external_quote_number=wo.external_quote_number,
        external_oc_number=wo.external_oc_number,
        external_invoice_number=wo.external_invoice_number,
        external_account_number=wo.external_account_number,
        work_time_mode=wo.work_time_mode,
        work_start_time=wo.work_start_time,
        work_end_time=wo.work_end_time,
        worked_duration_minutes=wo.worked_duration_minutes or (
            int(wo.actual_duration_minutes) if wo.actual_duration_minutes else None
        ),
        actual_duration_minutes=wo.actual_duration_minutes,
        folio=wo.folio,
        voucher_number=wo.voucher_number,
        voucher_date=wo.voucher_date,
        requested_signature=wo.requested_signature,
        approved_signature=wo.approved_signature,
        created_by=wo.created_by.full_name if wo.created_by else None,
        created_at=wo.created_at,
        updated_at=wo.updated_at,
        started_at=wo.started_at,
        started_by=wo.started_by_user.full_name if wo.started_by_user else None,
        completed_at=wo.completed_at,
        completed_by=wo.completed_by_user.full_name if wo.completed_by_user else None,
        approved_at=wo.approved_at,
        approved_by_user=wo.approved_by_user.full_name if wo.approved_by_user else None,
        requires_supervisor_validation=wo.requires_supervisor_validation,
        supervisor_review_status=wo.supervisor_review_status,
        supervisor_reviewed_at=wo.supervisor_reviewed_at,
        supervisor_review_notes=wo.supervisor_review_notes,
        supervisor_validator=wo.supervisor_validator.full_name if wo.supervisor_validator else None,
        cancellation_reason=wo.cancellation_reason,
        returned_at=wo.returned_at,
        return_reason=wo.return_reason,
        evidence=evidence,
    )
    await db.commit()
    return response


@router.get(
    "/equipment/{equipment_id}/work-orders/{work_order_id}/evidence",
    response_model=list[EquipmentLifeEvidence],
)
async def list_equipment_life_work_order_evidence(
    equipment_id: int,
    work_order_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """List photos for an issued OT through its read-only equipment history."""
    wo = await db.scalar(
        select(WorkOrder).where(
            WorkOrder.id == work_order_id,
            WorkOrder.equipment_id == equipment_id,
        )
    )
    if wo is None or not _eligible_work_order(wo):
        raise HTTPException(status_code=404, detail="OT no disponible en la hoja de vida de este equipo")
    result = await db.scalars(
        select(WorkOrderEvidence)
        .where(WorkOrderEvidence.work_order_id == work_order_id)
        .order_by(WorkOrderEvidence.uploaded_at, WorkOrderEvidence.id)
    )
    return [
        EquipmentLifeEvidence(
            id=item.id,
            filename=item.filename,
            mime_type=item.mime_type,
            stage=item.stage,
            uploaded_by_name=item.uploaded_by_name,
            uploaded_at=item.uploaded_at,
        )
        for item in result.all()
    ]


@router.get(
    "/equipment/{equipment_id}/work-orders/{work_order_id}/evidence/{evidence_id}/content"
)
async def get_equipment_life_work_order_evidence_content(
    equipment_id: int,
    work_order_id: int,
    evidence_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Read private Drive evidence without granting OT edit permissions."""
    wo = await db.scalar(
        select(WorkOrder).where(
            WorkOrder.id == work_order_id,
            WorkOrder.equipment_id == equipment_id,
        )
    )
    if wo is None or not _eligible_work_order(wo):
        raise HTTPException(status_code=404, detail="OT no disponible en la hoja de vida de este equipo")
    evidence = await db.scalar(
        select(WorkOrderEvidence).where(
            WorkOrderEvidence.id == evidence_id,
            WorkOrderEvidence.work_order_id == work_order_id,
        )
    )
    if evidence is None:
        raise HTTPException(status_code=404, detail="Foto de evidencia no encontrada")
    drive_file_id = evidence.drive_file_id
    mime_type = evidence.mime_type
    await db.commit()
    try:
        contents = await asyncio.to_thread(drive_service.download_ot_evidence, drive_file_id)
    except Exception as exc:
        logger.exception("No se pudo leer evidencia %s desde hoja de vida", evidence_id)
        raise HTTPException(status_code=502, detail="No se pudo cargar la foto desde Google Drive") from exc
    return Response(contents, media_type=mime_type, headers={"Cache-Control": "private, max-age=300"})


async def _run_equipment_life_backfill(
    payload: EquipmentLifeBackfillPayload,
    db: AsyncSession,
):
    """Create/update every equipment sheet from the existing OT database."""
    global _equipment_life_backfill_state
    if not life_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configura las variables GOOGLE_EQUIPMENT_LIFE_* en el backend.",
        )

    equipment, orders_by_equipment = await _load_catalog_and_orders(
        db, include_drafts=payload.include_drafts
    )
    legacy_by_equipment: dict[int, list[EquipmentLegacyLifeRecord]] = {item.id: [] for item in equipment}
    legacy_result = await db.scalars(
        select(EquipmentLegacyLifeRecord).order_by(
            EquipmentLegacyLifeRecord.event_date, EquipmentLegacyLifeRecord.id
        )
    )
    for legacy_record in legacy_result.all():
        legacy_by_equipment.setdefault(legacy_record.equipment_id, []).append(legacy_record)
    all_orders_result = await db.execute(select(WorkOrder.equipment_id))
    without_equipment = sum(1 for (equipment_id,) in all_orders_result.all() if equipment_id is None)
    # Do not keep a PostgreSQL connection checked out while each Google Drive
    # sheet is being created or updated. External calls can take minutes.
    await db.commit()
    synced_sheets = 0
    synced_orders = 0
    errors: list[str] = []
    processed_equipment = 0
    processed_sheets = 0
    total_work_orders = sum(len(items) for items in orders_by_equipment.values())
    equipment_with_work_orders = sum(bool(items) for items in orders_by_equipment.values())
    sync_targets: set[int] = set()
    skipped_equipment = 0
    skipped_work_orders = 0

    for item in equipment:
        work_orders = orders_by_equipment.get(item.id, [])
        if payload.retry_failed_only:
            needs_sync = item.life_sheet_sync_status == "FAILED"
        else:
            # A full refresh also upgrades every existing sheet's columns and
            # formatting, including sheets that were already synchronized.
            needs_sync = bool(work_orders) or bool(legacy_by_equipment.get(item.id)) or bool(item.life_sheet_file_id)
        if needs_sync:
            sync_targets.add(item.id)

    total_work_orders = sum(len(orders_by_equipment.get(item_id, [])) for item_id in sync_targets)

    def update_progress(current_equipment: str | None):
        global _equipment_life_backfill_state
        _equipment_life_backfill_state = _equipment_life_backfill_state.model_copy(
            update={
                "equipment_total": len(equipment),
                "equipment_processed": processed_equipment,
                "equipment_with_work_orders": equipment_with_work_orders,
                "sheets_total": len(sync_targets),
                "sheets_processed": processed_sheets,
                "work_orders_total": total_work_orders,
                "work_orders_synced": synced_orders,
                "sheets_synced": synced_sheets,
                "current_equipment": current_equipment,
                "errors_count": len(errors),
            }
        )

    update_progress(None)

    # Retry failed sheets first so a new click immediately resumes where the
    # previous run left errors, while still upgrading/syncing every other sheet.
    for item in sorted(
        equipment,
        key=lambda row: (row.id not in sync_targets, row.life_sheet_sync_status != "FAILED", row.name.casefold()),
    ):
        work_orders = orders_by_equipment.get(item.id, [])
        if item.id not in sync_targets:
            processed_equipment += 1
            update_progress(None)
            continue
        update_progress(item.name)
        try:
            # Await each Drive/Sheets operation before starting the next sheet.
            result = await asyncio.to_thread(
                life_service.sync_equipment_history,
                equipment_id=item.id,
                equipment_name=item.name,
                section_name=item.area.name if item.area else None,
                plant_area_name=item.plant_area.name if item.plant_area else None,
                existing_file_id=item.life_sheet_file_id,
                work_orders=work_orders,
                legacy_records=legacy_by_equipment.get(item.id, []),
            )
            item.life_sheet_file_id = result["file_id"]
            item.life_sheet_url = result["url"]
            item.life_sheet_sync_status = "SYNCED"
            item.life_sheet_sync_error = None
            item.life_sheet_synced_at = datetime.now(timezone.utc)
            synced_sheets += 1
            synced_orders += len(work_orders)
        except Exception as exc:  # noqa: BLE001 - one bad sheet must not stop the backfill
            item.life_sheet_sync_status = "FAILED"
            item.life_sheet_sync_error = str(exc)[:500]
            errors.append(f"{item.name} (ID {item.id}): {str(exc)[:250]}")
        await db.commit()
        processed_equipment += 1
        processed_sheets += 1
        update_progress(None)

    return EquipmentLifeBackfillResult(
        equipment_total=len(equipment),
        equipment_with_work_orders=sum(bool(items) for items in orders_by_equipment.values()),
        sheets_synced=synced_sheets,
        work_orders_synced=synced_orders,
        work_orders_without_equipment=without_equipment,
        errors=errors[:50],
        equipment_skipped=skipped_equipment,
        work_orders_skipped=skipped_work_orders,
    )


@router.post("/backfill-legacy", response_model=EquipmentLifeBackfillResult)
async def backfill_equipment_life(
    payload: EquipmentLifeBackfillPayload = EquipmentLifeBackfillPayload(),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Start one idempotent import without holding an HTTP request open."""
    if _equipment_life_backfill_lock.locked():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya hay una importación de hojas de vida en curso. Espera a que termine.",
        )
    async with _equipment_life_backfill_lock:
        return await _run_equipment_life_backfill(payload, db)


async def _run_equipment_life_backfill_job(payload: EquipmentLifeBackfillPayload):
    global _equipment_life_backfill_state
    async with _equipment_life_backfill_lock:
        try:
            # The background job owns its session. The HTTP request can return
            # immediately while the Google Drive calls continue.
            async with async_session() as db:
                result = await _run_equipment_life_backfill(payload, db)
                await db.commit()
            _equipment_life_backfill_state = EquipmentLifeBackfillStatus(
                status="completed",
                started_at=_equipment_life_backfill_state.started_at,
                finished_at=datetime.now(timezone.utc),
                equipment_total=result.equipment_total,
                equipment_processed=result.equipment_total,
                equipment_with_work_orders=result.equipment_with_work_orders,
                sheets_total=_equipment_life_backfill_state.sheets_total,
                sheets_processed=_equipment_life_backfill_state.sheets_processed,
                work_orders_total=_equipment_life_backfill_state.work_orders_total,
                work_orders_synced=result.work_orders_synced,
                sheets_synced=result.sheets_synced,
                errors_count=len(result.errors),
                result=result,
            )
        except Exception as exc:  # noqa: BLE001 - persist a safe job error
            logger.exception("Error en la importación de hojas de vida")
            _equipment_life_backfill_state = EquipmentLifeBackfillStatus(
                status="failed",
                started_at=_equipment_life_backfill_state.started_at,
                finished_at=datetime.now(timezone.utc),
                equipment_total=_equipment_life_backfill_state.equipment_total,
                equipment_processed=_equipment_life_backfill_state.equipment_processed,
                equipment_with_work_orders=_equipment_life_backfill_state.equipment_with_work_orders,
                sheets_total=_equipment_life_backfill_state.sheets_total,
                sheets_processed=_equipment_life_backfill_state.sheets_processed,
                work_orders_total=_equipment_life_backfill_state.work_orders_total,
                work_orders_synced=_equipment_life_backfill_state.work_orders_synced,
                sheets_synced=_equipment_life_backfill_state.sheets_synced,
                errors_count=_equipment_life_backfill_state.errors_count + 1,
                error=str(exc)[:500],
            )


@router.post("/backfill", response_model=EquipmentLifeBackfillAccepted, status_code=202)
async def start_equipment_life_backfill(
    payload: EquipmentLifeBackfillPayload = EquipmentLifeBackfillPayload(),
    _: User = Depends(admin_only),
):
    """Start one idempotent import without holding an HTTP request open."""
    global _equipment_life_backfill_task, _equipment_life_backfill_state
    if (_equipment_life_backfill_task and not _equipment_life_backfill_task.done()) or _equipment_life_backfill_lock.locked():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ya hay una importación en curso.")
    _equipment_life_backfill_state = EquipmentLifeBackfillStatus(
        status="running",
        started_at=datetime.now(timezone.utc),
    )
    _equipment_life_backfill_task = asyncio.create_task(
        _run_equipment_life_backfill_job(payload)
    )
    return EquipmentLifeBackfillAccepted(
        status="started",
        message="La importación comenzó en segundo plano.",
    )
