"""Catalog CRUD for plant areas, sections, and physical equipment."""

import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import Date, cast, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.dependencies import get_current_user, require_roles
from app.db.session import get_db
from app.models.user import User, UserRole
from app.models.area import Area
from app.models.equipment import Equipment
from app.models.equipment_merge import EquipmentMergeHistory
from app.models.equipment_legacy_life import EquipmentLegacyLifeRecord
from app.models.plant_area_merge import PlantAreaMergeHistory
from app.models.section_merge import SectionMergeHistory
from app.models.plant_area import PlantArea, plant_area_sections
from app.models.maintenance import MaintenanceRecord
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.models.preventive import PreventivePlan
from app.models.supervisor_area import (
    supervisor_areas,
    supervisor_plant_areas,
    supervisor_area_section_exclusions,
)
from app.schemas.catalog import (
    AreaCreate,
    AreaResponse,
    AreaWithEquipment,
    AreaUpdate,
    PlantAreaCreate,
    PlantAreaResponse,
    PlantAreaUpdate,
    PlantAreaSectionCreate,
    PlantAreaWorkOrderBrief,
    PlantAreaMergeRequest,
    PlantAreaMergeResponse,
    PlantAreaMergeHistoryResponse,
    PlantAreaMergeRevertResponse,
    SectionMergeRequest,
    SectionMergeOption,
    SectionMergeResponse,
    SectionMergeHistoryResponse,
    SectionMergeRevertResponse,
    EquipmentCreate,
    EquipmentResponse,
    EquipmentUpdate,
    EquipmentBrief,
    EquipmentInventoryUpdate,
    EquipmentInventoryResponse,
    EquipmentMergeRequest,
    EquipmentMergeResponse,
    EquipmentMergeHistoryResponse,
    EquipmentMergeRevertResponse,
    InventoryCatalogNamesUpdate,
    InventoryCatalogNamesResponse,
    InventoryImportPayload,
    InventoryImportResult,
    HierarchyEquipment,
    PlantAreaWithSections,
    SectionWithEquipment,
)
from app.services.audit_service import create_audit_log

router = APIRouter(prefix="/api/catalogs", tags=["catalogs"])


def _plant_area_key(value: str | None) -> str:
    normalized = unicodedata.normalize("NFD", " ".join((value or "").split())).casefold()
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn")


def _snapshot_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_snapshot_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _snapshot_value(item) for key, item in value.items()}
    return value


def _restore_equipment_snapshot(equipment: Equipment, values: dict) -> None:
    date_fields = {"purchase_receipt_date", "warranty_end", "last_maintenance_date"}
    datetime_fields = {"created_at", "updated_at", "life_sheet_synced_at"}
    decimal_fields = {"weight", "initial_value"}
    for field, value in values.items():
        if field == "id":
            continue
        if value is not None and field in date_fields:
            value = date.fromisoformat(value)
        elif value is not None and field in datetime_fields:
            value = datetime.fromisoformat(value)
        elif value is not None and field in decimal_fields:
            value = Decimal(value)
        setattr(equipment, field, value)


async def _section_parent_areas(
    db: AsyncSession, section_ids: set[int]
) -> dict[int, list[tuple[int, str]]]:
    """Map sections to linked parent areas for legacy equipment without a parent id."""
    if not section_ids:
        return {}
    result = await db.execute(
        select(plant_area_sections.c.section_id, PlantArea.id, PlantArea.name)
        .join(PlantArea, PlantArea.id == plant_area_sections.c.plant_area_id)
        .where(plant_area_sections.c.section_id.in_(section_ids))
        .order_by(PlantArea.name)
    )
    parents: dict[int, list[tuple[int, str]]] = {}
    for section_id, plant_area_id, plant_area_name in result.all():
        parents.setdefault(section_id, []).append((plant_area_id, plant_area_name))
    return parents


async def _has_area_name_conflict(
    db: AsyncSession,
    *,
    name: str,
    exclude_section_id: int | None = None,
    section_id: int | None = None,
) -> bool:
    """Prevent duplicate section names within the same area, while allowing
    identical section names in different plant areas.
    """
    normalized_name = name.strip().lower()
    parent_ids: list[int] = []
    if section_id is not None:
        parent_ids = list((await db.execute(
            select(plant_area_sections.c.plant_area_id).where(
                plant_area_sections.c.section_id == section_id
            )
        )).scalars().all())

    query = select(Area.id).where(
        func.lower(func.trim(Area.name)) == normalized_name
    )
    if exclude_section_id is not None:
        query = query.where(Area.id != exclude_section_id)
    if parent_ids:
        query = query.join(
            plant_area_sections, plant_area_sections.c.section_id == Area.id
        ).where(plant_area_sections.c.plant_area_id.in_(parent_ids))
    else:
        # For a section without an area, only another unassigned section is a
        # conflict; same-named sections under plant areas are independent.
        linked_section_ids = select(plant_area_sections.c.section_id)
        query = query.where(~Area.id.in_(linked_section_ids))
    return await db.scalar(query.limit(1)) is not None

admin_only = require_roles(UserRole.ADMIN)


def _can_manage_inventory_catalog_names(user: User) -> bool:
    return user.role == UserRole.ADMIN or (
        user.role == UserRole.WORKER and user.can_manage_equipment_inventory
    )
catalog_writer = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)


# --------------------------------------------------------------------------
# Hierarchical inventory catalog (plant area -> section -> physical equipment)
# --------------------------------------------------------------------------
async def _load_catalog_hierarchy(
    db: AsyncSession,
    *,
    include_inactive: bool = False,
) -> list[PlantAreaWithSections]:
    statement = select(PlantArea.id, PlantArea.name, PlantArea.is_active).where(
        PlantArea.merged_into_plant_area_id.is_(None)
    )
    if not include_inactive:
        statement = statement.where(PlantArea.is_active.is_(True))
    plants = (await db.execute(statement.order_by(PlantArea.name))).all()
    if not plants:
        return []

    plant_ids = [plant_id for plant_id, _, _ in plants]
    section_rows = (
        await db.execute(
            select(plant_area_sections.c.plant_area_id, Area.id, Area.name)
            .join(Area, Area.id == plant_area_sections.c.section_id)
            .where(
                plant_area_sections.c.plant_area_id.in_(plant_ids),
                Area.merged_into_area_id.is_(None),
            )
            .order_by(Area.name)
        )
    ).all()
    section_ids = list({section_id for _, section_id, _ in section_rows})
    equipment_rows = []
    if section_ids:
        equipment_rows = (
            await db.execute(
                select(
                    Equipment.id,
                    Equipment.area_id,
                    Equipment.name,
                    Equipment.plant_area_id,
                    Equipment.inventory_code,
                    Equipment.category,
                    Equipment.location,
                    Equipment.operational_status,
                )
                .where(
                    Equipment.area_id.in_(section_ids),
                    Equipment.merged_into_equipment_id.is_(None),
                )
                .order_by(Equipment.name, Equipment.id)
            )
        ).all()

    section_parent_ids: dict[int, set[int]] = {}
    sections_by_plant: dict[int, list[tuple[int, str]]] = {}
    for plant_id, section_id, section_name in section_rows:
        section_parent_ids.setdefault(section_id, set()).add(plant_id)
        sections_by_plant.setdefault(plant_id, []).append((section_id, section_name))
    equipment_by_section: dict[int, list[HierarchyEquipment]] = {}
    for row in equipment_rows:
        equipment_by_section.setdefault(row.area_id, []).append(
            HierarchyEquipment(
                id=row.id,
                name=row.name,
                plant_area_id=row.plant_area_id,
                inventory_code=row.inventory_code,
                category=row.category,
                location=row.location,
                operational_status=row.operational_status,
            )
        )

    response: list[PlantAreaWithSections] = []
    for plant_id, plant_name, is_active in plants:
        sections: list[SectionWithEquipment] = []
        for section_id, section_name in sections_by_plant.get(plant_id, []):
            equipment = [
                item
                for item in equipment_by_section.get(section_id, [])
                if item.plant_area_id == plant_id
                or (item.plant_area_id is None and len(section_parent_ids[section_id]) == 1)
            ]
            sections.append(
                SectionWithEquipment(
                    id=section_id,
                    name=section_name,
                    equipment=equipment,
                )
            )
        response.append(
            PlantAreaWithSections(
                id=plant_id,
                name=plant_name,
                is_active=is_active,
                sections=sections,
            )
        )
    return response


@router.get("/hierarchy", response_model=list[PlantAreaWithSections])
async def get_catalog_hierarchy(
    include_inactive: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the inventory hierarchy while preserving the legacy /tree API."""
    if include_inactive and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Solo administradores pueden ver áreas inactivas")
    return await _load_catalog_hierarchy(db, include_inactive=include_inactive)


@router.get("/hallazgo-options", response_model=list[PlantAreaWithSections])
async def get_hallazgo_catalog_options(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return equipment options, applying the supervisor's saved scope on the server."""
    hierarchy = await _load_catalog_hierarchy(db)
    if current_user.role != UserRole.SUPERVISOR:
        return hierarchy

    allowed_section_ids = set(current_user.area_ids)
    assigned_plant_area_ids = set(current_user.plant_area_ids)

    visible_areas: list[PlantAreaWithSections] = []
    visible_linked_section_ids: set[int] = set()
    for plant_area in hierarchy:
        if plant_area.id not in assigned_plant_area_ids:
            continue
        sections = [
            section
            for section in plant_area.sections
            if section.id in allowed_section_ids
        ]
        if sections:
            visible_areas.append(
                PlantAreaWithSections(
                    id=plant_area.id,
                    name=plant_area.name,
                    is_active=plant_area.is_active,
                    sections=sections,
                )
            )
            visible_linked_section_ids.update(section.id for section in sections)

    # Older supervisors can have explicitly assigned sections that have no
    # parent plant area. Preserve those options in a separate, clearly named
    # group without exposing equipment scoped to an unrelated parent area.
    legacy_section_ids = set(current_user.legacy_section_ids) - visible_linked_section_ids
    if legacy_section_ids:
        section_rows = (
            await db.execute(
                select(Area.id, Area.name)
                .where(Area.id.in_(legacy_section_ids))
                .order_by(Area.name)
            )
        ).all()
        equipment_rows = (
            await db.execute(
                select(
                    Equipment.id,
                    Equipment.area_id,
                    Equipment.name,
                    Equipment.plant_area_id,
                    Equipment.inventory_code,
                    Equipment.category,
                    Equipment.location,
                    Equipment.operational_status,
                )
                .where(
                    Equipment.area_id.in_(legacy_section_ids),
                    Equipment.merged_into_equipment_id.is_(None),
                )
                .order_by(Equipment.name, Equipment.id)
            )
        ).all()
        equipment_by_section: dict[int, list[HierarchyEquipment]] = {}
        for row in equipment_rows:
            if row.plant_area_id is None or row.plant_area_id in assigned_plant_area_ids:
                equipment_by_section.setdefault(row.area_id, []).append(
                    HierarchyEquipment(
                        id=row.id,
                        name=row.name,
                        plant_area_id=row.plant_area_id,
                        inventory_code=row.inventory_code,
                        category=row.category,
                        location=row.location,
                        operational_status=row.operational_status,
                    )
                )
        sections = [
            SectionWithEquipment(
                id=section_id,
                name=section_name,
                equipment=equipment_by_section.get(section_id, []),
            )
            for section_id, section_name in section_rows
        ]
        if sections:
            visible_areas.append(
                PlantAreaWithSections(
                    id=-1,
                    name="Secciones sin área general",
                    is_active=True,
                    sections=sections,
                )
            )

    return visible_areas


# --------------------------------------------------------------------------
# Plant areas (general areas) -> sections -> equipment
# --------------------------------------------------------------------------
@router.get("/plant-areas", response_model=list[PlantAreaResponse])
async def list_plant_areas(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(PlantArea)
        .where(PlantArea.merged_into_plant_area_id.is_(None))
        .order_by(PlantArea.name)
    )
    return result.scalars().all()


@router.post("/plant-areas/{plant_area_id}/sections", status_code=status.HTTP_201_CREATED)
async def create_or_link_plant_area_section(
    plant_area_id: int,
    payload: PlantAreaSectionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Create a section row that belongs only to the selected parent area.

    OTs store their own area/section/equipment snapshot, so linking catalog
    rows here does not rewrite historical work orders.
    """
    plant_area = await db.get(PlantArea, plant_area_id)
    if plant_area is None:
        raise HTTPException(status_code=404, detail="Área general no encontrada")
    if plant_area.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta área fue unificada; usa el área principal.")

    name = " ".join(payload.name.split())
    existing = await db.scalar(
        select(Area.id)
        .join(plant_area_sections, plant_area_sections.c.section_id == Area.id)
        .where(
            plant_area_sections.c.plant_area_id == plant_area_id,
            func.lower(func.trim(Area.name)) == name.lower(),
        )
        .limit(1)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Ya existe una sección con ese nombre en esta área")

    # A new section row belongs to this plant area only. Identical names in
    # other areas are valid and must not cause the section to be shared.
    section = Area(name=name)
    db.add(section)
    await db.flush()

    await db.execute(
        insert(plant_area_sections).values(
            plant_area_id=plant_area_id,
            section_id=section.id,
        )
    )
    # Legacy equipment rows did not have a plant-area assignment. Attach only
    # those unscoped rows; equipment already scoped elsewhere remains there.
    await db.execute(
        update(Equipment)
        .where(
            Equipment.area_id == section.id,
            Equipment.plant_area_id.is_(None),
        )
        .values(plant_area_id=plant_area_id)
    )
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="LINK",
        entity_type="PlantAreaSection",
        entity_id=section.id,
        new_data={
            "plant_area_id": plant_area.id,
            "plant_area_name": plant_area.name,
            "section_id": section.id,
            "section_name": section.name,
            "created": True,
        },
    )
    await db.flush()
    return {"section_id": section.id, "section_name": section.name, "created": True}


@router.post("/plant-areas/{plant_area_id}/sections/{section_id}", status_code=status.HTTP_201_CREATED)
async def link_existing_plant_area_section(
    plant_area_id: int,
    section_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    plant_area = await db.get(PlantArea, plant_area_id)
    section = await db.get(Area, section_id)
    if plant_area is None or section is None:
        raise HTTPException(status_code=404, detail="Área o sección no encontrada")
    if plant_area.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta área fue unificada; administra sus secciones desde el área principal.")
    if section.merged_into_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta sección fue unificada; selecciona la sección principal.")
    if plant_area.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta área fue unificada; usa el área principal.")
    linked = await db.scalar(
        select(plant_area_sections.c.section_id).where(
            plant_area_sections.c.plant_area_id == plant_area_id,
            plant_area_sections.c.section_id == section_id,
        )
    )
    if linked is not None:
        raise HTTPException(status_code=409, detail="La sección ya está asociada a esta área")
    duplicate_name = await db.scalar(
        select(Area.id)
        .join(plant_area_sections, plant_area_sections.c.section_id == Area.id)
        .where(
            plant_area_sections.c.plant_area_id == plant_area_id,
            func.lower(func.trim(Area.name)) == section.name.strip().lower(),
        )
        .limit(1)
    )
    if duplicate_name is not None:
        raise HTTPException(status_code=409, detail="Ya existe una sección con ese nombre en esta área")
    already_scoped = await db.scalar(
        select(plant_area_sections.c.plant_area_id)
        .where(plant_area_sections.c.section_id == section_id)
        .limit(1)
    )
    if already_scoped is not None:
        raise HTTPException(
            status_code=409,
            detail="Esta sección ya pertenece a un área. Crea una sección nueva para mantenerlas separadas.",
        )
    await db.execute(
        insert(plant_area_sections).values(
            plant_area_id=plant_area_id,
            section_id=section_id,
        )
    )
    await db.execute(
        update(Equipment)
        .where(Equipment.area_id == section_id, Equipment.plant_area_id.is_(None))
        .values(plant_area_id=plant_area_id)
    )
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="LINK",
        entity_type="PlantAreaSection",
        entity_id=section.id,
        new_data={"plant_area_id": plant_area.id, "section_id": section.id},
    )
    await db.flush()
    return {"section_id": section.id, "section_name": section.name}


@router.delete(
    "/plant-areas/{plant_area_id}/sections/{section_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def unlink_plant_area_section(
    plant_area_id: int,
    section_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    plant_area = await db.get(PlantArea, plant_area_id)
    section = await db.get(Area, section_id)
    if plant_area is None or section is None:
        raise HTTPException(status_code=404, detail="Área o sección no encontrada")
    if section.merged_into_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta sección fue unificada; administra la sección principal.")
    linked = await db.scalar(
        select(plant_area_sections.c.section_id).where(
            plant_area_sections.c.plant_area_id == plant_area_id,
            plant_area_sections.c.section_id == section_id,
        )
    )
    if linked is None:
        raise HTTPException(status_code=404, detail="La sección no está asociada a esta área")
    await db.execute(
        delete(plant_area_sections).where(
            plant_area_sections.c.plant_area_id == plant_area_id,
            plant_area_sections.c.section_id == section_id,
        )
    )
    await db.execute(
        update(Equipment)
        .where(Equipment.area_id == section_id, Equipment.plant_area_id == plant_area_id)
        .values(plant_area_id=None)
    )
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="UNLINK",
        entity_type="PlantAreaSection",
        entity_id=section.id,
        previous_data={"plant_area_id": plant_area.id, "section_id": section.id},
    )
    await db.flush()


@router.post("/plant-areas", response_model=PlantAreaResponse, status_code=status.HTTP_201_CREATED)
async def create_plant_area(
    payload: PlantAreaCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="El nombre del área general no puede estar vacío")
    duplicate = await db.scalar(select(PlantArea.id).where(PlantArea.name.ilike(name)).limit(1))
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="Ya existe un área general con ese nombre")
    area = PlantArea(name=name)
    db.add(area)
    await db.flush()
    await create_audit_log(
        db, user_id=current_user.id, action="CREATE",
        entity_type="PlantArea", entity_id=area.id, new_data={"name": area.name},
    )
    await db.refresh(area)
    return area


@router.patch("/plant-areas/{plant_area_id}", response_model=PlantAreaResponse)
async def update_plant_area(
    plant_area_id: int,
    payload: PlantAreaUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    area = await db.get(PlantArea, plant_area_id)
    if area is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área general no encontrada")
    if area.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta área fue unificada; edita el área principal.")
    previous = {"name": area.name, "is_active": area.is_active}
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="El nombre del área general no puede estar vacío")
        duplicate = await db.scalar(
            select(PlantArea.id).where(
                PlantArea.id != plant_area_id,
                PlantArea.name.ilike(name),
            ).limit(1)
        )
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="Ya existe un área general con ese nombre")
        area.name = name
    if payload.is_active is not None:
        area.is_active = payload.is_active
    await create_audit_log(
        db, user_id=current_user.id, action="UPDATE",
        entity_type="PlantArea", entity_id=area.id,
        previous_data=previous,
        new_data={"name": area.name, "is_active": area.is_active},
    )
    await db.refresh(area)
    return area


@router.delete("/plant-areas/{plant_area_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_plant_area(
    plant_area_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    area = await db.get(PlantArea, plant_area_id)
    if area is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área general no encontrada")
    if area.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta área fue unificada y no se puede eliminar.")
    normalized_name = area.name.strip().upper()
    has_work_order = await db.scalar(
        select(WorkOrder.id)
        .where(func.upper(func.trim(WorkOrder.plant_area)) == normalized_name)
        .limit(1)
    )
    if has_work_order is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No se puede eliminar el área general porque tiene OTs asociadas",
        )
    await create_audit_log(
        db, user_id=current_user.id, action="DELETE",
        entity_type="PlantArea", entity_id=area.id,
        previous_data={"name": area.name},
    )
    await db.delete(area)


@router.post("/plant-areas/{canonical_plant_area_id}/merge", response_model=PlantAreaMergeResponse)
async def merge_plant_areas(
    canonical_plant_area_id: int,
    payload: PlantAreaMergeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    source_ids = payload.source_plant_area_ids
    if canonical_plant_area_id in source_ids:
        raise HTTPException(status_code=422, detail="El área principal no puede estar entre las duplicadas.")

    all_ids = [canonical_plant_area_id, *source_ids]
    rows = (await db.execute(
        select(PlantArea).where(PlantArea.id.in_(all_ids)).order_by(PlantArea.id).with_for_update()
    )).scalars().all()
    areas_by_id = {area.id: area for area in rows}
    if len(areas_by_id) != len(set(all_ids)):
        raise HTTPException(status_code=404, detail="Una o más áreas generales no existen.")
    canonical = areas_by_id[canonical_plant_area_id]
    sources = [areas_by_id[area_id] for area_id in source_ids]
    if canonical.merged_into_plant_area_id is not None:
        raise HTTPException(status_code=409, detail="El área principal ya fue unificada con otra.")
    if any(area.merged_into_plant_area_id is not None for area in sources):
        raise HTTPException(status_code=409, detail="Una de las áreas seleccionadas ya fue unificada.")

    active_merges = (await db.execute(
        select(PlantAreaMergeHistory).where(PlantAreaMergeHistory.status == "ACTIVE")
    )).scalars().all()
    already_in_active_merge = {
        merge.canonical_plant_area_id for merge in active_merges
    } | {
        int(area_id)
        for merge in active_merges
        for area_id in (merge.source_plant_area_ids or [])
    }
    if any(area_id in already_in_active_merge for area_id in all_ids):
        raise HTTPException(
            status_code=409,
            detail="Una de estas áreas ya participa en una unificación activa. Reviértela primero o selecciona juntas todas las duplicadas.",
        )
    aliases_by_key: dict[str, int] = {}
    for active_merge in active_merges:
        for alias in active_merge.source_plant_area_names or []:
            aliases_by_key[_plant_area_key(alias)] = active_merge.canonical_plant_area_id
    for source in sources:
        existing_canonical = aliases_by_key.get(_plant_area_key(source.name))
        if existing_canonical is not None and existing_canonical != canonical.id:
            raise HTTPException(
                status_code=409,
                detail=f"El nombre histórico «{source.name}» ya corresponde a otra área principal.",
            )

    equipment_rows = (await db.execute(
        select(Equipment.id, Equipment.plant_area_id)
        .where(Equipment.plant_area_id.in_(all_ids))
        .order_by(Equipment.id)
    )).all()
    section_rows = (await db.execute(
        select(plant_area_sections.c.plant_area_id, plant_area_sections.c.section_id)
        .where(plant_area_sections.c.plant_area_id.in_(all_ids))
        .order_by(plant_area_sections.c.plant_area_id, plant_area_sections.c.section_id)
    )).all()
    supervisor_rows = (await db.execute(
        select(supervisor_plant_areas.c.supervisor_id, supervisor_plant_areas.c.plant_area_id)
        .where(supervisor_plant_areas.c.plant_area_id.in_(all_ids))
        .order_by(supervisor_plant_areas.c.supervisor_id, supervisor_plant_areas.c.plant_area_id)
    )).all()
    snapshot = {
        "canonical": {"name": canonical.name, "is_active": canonical.is_active},
        "canonical_after": {
            "name": canonical.name,
            "is_active": bool(canonical.is_active or any(source.is_active for source in sources)),
        },
        "sources": [
            {"id": source.id, "name": source.name, "is_active": source.is_active}
            for source in sources
        ],
        "equipment": [{"id": row.id, "plant_area_id": row.plant_area_id} for row in equipment_rows],
        "plant_area_sections": [
            {"plant_area_id": row.plant_area_id, "section_id": row.section_id}
            for row in section_rows
        ],
        "supervisor_plant_areas": [
            {"supervisor_id": row.supervisor_id, "plant_area_id": row.plant_area_id}
            for row in supervisor_rows
        ],
    }

    source_set = set(source_ids)
    canonical_section_ids = {row.section_id for row in section_rows if row.plant_area_id == canonical.id}
    source_section_ids = {row.section_id for row in section_rows if row.plant_area_id in source_set}
    canonical_supervisors = {row.supervisor_id for row in supervisor_rows if row.plant_area_id == canonical.id}
    source_supervisors = {row.supervisor_id for row in supervisor_rows if row.plant_area_id in source_set}
    sections_moved = len(source_section_ids - canonical_section_ids)
    supervisors_moved = len(source_supervisors - canonical_supervisors)

    await db.execute(
        update(Equipment).where(Equipment.plant_area_id.in_(source_ids)).values(plant_area_id=canonical.id)
    )
    for section_id in source_section_ids - canonical_section_ids:
        await db.execute(insert(plant_area_sections).values(plant_area_id=canonical.id, section_id=section_id))
    await db.execute(delete(plant_area_sections).where(plant_area_sections.c.plant_area_id.in_(source_ids)))
    for supervisor_id in source_supervisors - canonical_supervisors:
        await db.execute(insert(supervisor_plant_areas).values(supervisor_id=supervisor_id, plant_area_id=canonical.id))
    await db.execute(delete(supervisor_plant_areas).where(supervisor_plant_areas.c.plant_area_id.in_(source_ids)))

    for source in sources:
        source.merged_into_plant_area_id = canonical.id
        source.is_active = False
    canonical.is_active = snapshot["canonical_after"]["is_active"]
    history = PlantAreaMergeHistory(
        canonical_plant_area_id=canonical.id,
        canonical_plant_area_name=canonical.name,
        source_plant_area_ids=source_ids,
        source_plant_area_names=[source.name for source in sources],
        equipment_moved=sum(row.plant_area_id in source_set for row in equipment_rows),
        sections_moved=sections_moved,
        supervisor_assignments_moved=supervisors_moved,
        snapshot=snapshot,
        created_by_user_id=current_user.id,
    )
    db.add(history)
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="MERGE_PLANT_AREAS",
        entity_type="PlantArea",
        entity_id=canonical.id,
        previous_data={"merged_plant_area_ids": source_ids, "names": [area.name for area in sources]},
        new_data={
            "canonical_plant_area_id": canonical.id,
            "equipment_moved": history.equipment_moved,
            "sections_moved": sections_moved,
            "supervisor_assignments_moved": supervisors_moved,
        },
    )
    await db.commit()
    return PlantAreaMergeResponse(
        canonical_plant_area_id=canonical.id,
        merged_plant_area_ids=source_ids,
        equipment_moved=history.equipment_moved,
        sections_moved=sections_moved,
        supervisor_assignments_moved=supervisors_moved,
    )


@router.get("/plant-area-merges", response_model=list[PlantAreaMergeHistoryResponse])
async def list_plant_area_merges(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    rows = (await db.execute(
        select(PlantAreaMergeHistory).order_by(
            PlantAreaMergeHistory.created_at.desc(), PlantAreaMergeHistory.id.desc()
        )
    )).scalars().all()
    return [
        PlantAreaMergeHistoryResponse(
            id=row.id,
            canonical_plant_area_id=row.canonical_plant_area_id,
            canonical_plant_area_name=row.canonical_plant_area_name,
            source_plant_area_ids=row.source_plant_area_ids,
            source_plant_area_names=row.source_plant_area_names,
            equipment_moved=row.equipment_moved,
            sections_moved=row.sections_moved,
            supervisor_assignments_moved=row.supervisor_assignments_moved,
            status=row.status,
            created_at=row.created_at,
            reverted_at=row.reverted_at,
        )
        for row in rows
    ]


@router.post("/plant-area-merges/{merge_id}/revert", response_model=PlantAreaMergeRevertResponse)
async def revert_plant_area_merge(
    merge_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    merge = await db.scalar(
        select(PlantAreaMergeHistory).where(PlantAreaMergeHistory.id == merge_id).with_for_update()
    )
    if merge is None:
        raise HTTPException(status_code=404, detail="No se encontró el historial de unificación.")
    if merge.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Esta unificación ya fue revertida.")

    snapshot = merge.snapshot or {}
    source_ids = merge.source_plant_area_ids or []
    all_ids = [merge.canonical_plant_area_id, *source_ids]
    areas = (await db.execute(
        select(PlantArea).where(PlantArea.id.in_(all_ids)).order_by(PlantArea.id).with_for_update()
    )).scalars().all()
    areas_by_id = {area.id: area for area in areas}
    if len(areas_by_id) != len(set(all_ids)):
        raise HTTPException(status_code=409, detail="Falta un área del registro original; no se revirtió ningún cambio.")
    canonical = areas_by_id[merge.canonical_plant_area_id]
    if (
        canonical.merged_into_plant_area_id is not None
        or canonical.name != snapshot["canonical_after"]["name"]
        or canonical.is_active != snapshot["canonical_after"]["is_active"]
    ):
        raise HTTPException(status_code=409, detail="El área principal cambió después de la unión; no se revirtió ningún cambio.")
    for source in snapshot.get("sources", []):
        area = areas_by_id[int(source["id"])]
        if area.merged_into_plant_area_id != canonical.id:
            raise HTTPException(status_code=409, detail="Los vínculos de áreas cambiaron; no se revirtió ningún cambio.")

    expected_equipment = {int(row["id"]) for row in snapshot.get("equipment", [])}
    current_equipment = set((await db.execute(
        select(Equipment.id).where(Equipment.plant_area_id == canonical.id)
    )).scalars().all())
    if current_equipment != expected_equipment:
        raise HTTPException(status_code=409, detail="Se modificó el inventario desde la unificación; revierte o reasigna esos cambios primero.")

    expected_sections = {
        int(row["section_id"]) for row in snapshot.get("plant_area_sections", [])
    }
    current_sections = set((await db.execute(
        select(plant_area_sections.c.section_id).where(plant_area_sections.c.plant_area_id == canonical.id)
    )).scalars().all())
    remaining_source_sections = await db.scalar(
        select(plant_area_sections.c.section_id).where(plant_area_sections.c.plant_area_id.in_(source_ids)).limit(1)
    )
    if current_sections != expected_sections or remaining_source_sections is not None:
        raise HTTPException(status_code=409, detail="Se modificaron las secciones desde la unificación; no se revirtió ningún cambio.")

    expected_supervisors = {
        int(row["supervisor_id"]) for row in snapshot.get("supervisor_plant_areas", [])
    }
    current_supervisors = set((await db.execute(
        select(supervisor_plant_areas.c.supervisor_id).where(
            supervisor_plant_areas.c.plant_area_id == canonical.id
        )
    )).scalars().all())
    remaining_source_supervisors = await db.scalar(
        select(supervisor_plant_areas.c.supervisor_id)
        .where(supervisor_plant_areas.c.plant_area_id.in_(source_ids)).limit(1)
    )
    if current_supervisors != expected_supervisors or remaining_source_supervisors is not None:
        raise HTTPException(status_code=409, detail="Se modificaron los permisos desde la unificación; no se revirtió ningún cambio.")

    for row in snapshot.get("equipment", []):
        if row["plant_area_id"] != canonical.id:
            await db.execute(
                update(Equipment).where(Equipment.id == int(row["id"])).values(plant_area_id=int(row["plant_area_id"]))
            )
    await db.execute(delete(plant_area_sections).where(plant_area_sections.c.plant_area_id.in_(all_ids)))
    for row in snapshot.get("plant_area_sections", []):
        await db.execute(insert(plant_area_sections).values(
            plant_area_id=int(row["plant_area_id"]), section_id=int(row["section_id"])
        ))
    await db.execute(delete(supervisor_plant_areas).where(supervisor_plant_areas.c.plant_area_id.in_(all_ids)))
    for row in snapshot.get("supervisor_plant_areas", []):
        await db.execute(insert(supervisor_plant_areas).values(
            supervisor_id=int(row["supervisor_id"]), plant_area_id=int(row["plant_area_id"])
        ))

    canonical.name = snapshot["canonical"]["name"]
    canonical.is_active = snapshot["canonical"]["is_active"]
    for source_data in snapshot.get("sources", []):
        source = areas_by_id[int(source_data["id"])]
        source.merged_into_plant_area_id = None
        source.is_active = source_data["is_active"]
    merge.status = "REVERTED"
    merge.reverted_by_user_id = current_user.id
    merge.reverted_at = datetime.now(timezone.utc)
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="REVERT_PLANT_AREA_MERGE",
        entity_type="PlantAreaMergeHistory",
        entity_id=merge.id,
        previous_data={"status": "ACTIVE", "canonical_plant_area_id": canonical.id, "source_plant_area_ids": source_ids},
        new_data={"status": "REVERTED"},
    )
    await db.commit()
    return PlantAreaMergeRevertResponse(merge_id=merge.id, status=merge.status)


@router.get("/plant-areas/{plant_area_id}/work-orders", response_model=list[PlantAreaWorkOrderBrief])
async def list_plant_area_work_orders(
    plant_area_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    area = await db.get(PlantArea, plant_area_id)
    if area is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área general no encontrada")
    normalized_name = area.name.strip().upper()
    result = await db.execute(
        select(WorkOrder)
        .where(func.upper(func.trim(WorkOrder.plant_area)) == normalized_name)
        .order_by(WorkOrder.created_at.desc(), WorkOrder.id.desc())
    )
    return result.scalars().all()


@router.post("/inventory/import", response_model=InventoryImportResult)
async def import_inventory_catalog(
    payload: InventoryImportPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
) -> InventoryImportResult:
    """Upsert the workbook's physical inventory without rewriting old OTs."""
    seen_codes: set[str] = set()
    plant_areas: dict[str, PlantArea] = {}
    sections: dict[tuple[int, str], Area] = {}
    areas_created = sections_created = links_created = 0
    equipment_created = equipment_updated = skipped = 0
    errors: list[str] = []

    current_areas = (await db.execute(
        select(PlantArea).where(PlantArea.merged_into_plant_area_id.is_(None))
    )).scalars().all()
    plant_areas.update({_plant_area_key(area.name): area for area in current_areas})
    current_by_id = {area.id: area for area in current_areas}
    active_area_merges = (await db.execute(
        select(PlantAreaMergeHistory).where(PlantAreaMergeHistory.status == "ACTIVE")
    )).scalars().all()
    for merge in active_area_merges:
        canonical_area = current_by_id.get(merge.canonical_plant_area_id)
        if canonical_area:
            for historical_name in merge.source_plant_area_names or []:
                plant_areas.setdefault(_plant_area_key(historical_name), canonical_area)

    def clean(value: str | None) -> str:
        return " ".join((value or "").strip().split())

    def key(value: str) -> str:
        return "".join(
            char for char in unicodedata.normalize("NFD", clean(value)).casefold()
            if unicodedata.category(char) != "Mn"
        )

    for item in payload.items:
        code = clean(item.inventory_code)
        plant_name = clean(item.plant_area)
        section_name = clean(item.section)
        equipment_name = clean(item.equipment)
        if not code or not plant_name or not section_name or not equipment_name:
            skipped += 1
            errors.append(f"Registro incompleto para ID {code or '[sin ID]'}.")
            continue
        code = code.upper()
        if code in seen_codes:
            skipped += 1
            errors.append(f"ID de inventario repetido en la importación: {code}.")
            continue
        seen_codes.add(code)

        plant_key = key(plant_name)
        plant = plant_areas.get(plant_key)
        if plant is None:
            plant = PlantArea(name=plant_name)
            db.add(plant)
            await db.flush()
            current_by_id[plant.id] = plant
            areas_created += 1
            plant_areas[plant_key] = plant

        section_key = key(section_name)
        section_scope_key = (plant.id, section_key)
        section = sections.get(section_scope_key)
        if section is None:
            linked_sections = (await db.execute(
                select(Area)
                .join(plant_area_sections, plant_area_sections.c.section_id == Area.id)
                .where(
                    plant_area_sections.c.plant_area_id == plant.id,
                    func.lower(func.trim(Area.name)) == section_name.lower(),
                )
                .order_by(Area.id)
            )).scalars().all()
            section = linked_sections[0] if linked_sections else None
            if section is None:
                section = Area(name=section_name)
                db.add(section)
                await db.flush()
                sections_created += 1
                await db.execute(
                    insert(plant_area_sections).values(
                        plant_area_id=plant.id,
                        section_id=section.id,
                    )
                )
                links_created += 1
            sections[section_scope_key] = section

        equipment = await db.scalar(
            select(Equipment).where(Equipment.inventory_code == code)
        )
        values = {
            "name": equipment_name,
            "area_id": section.id,
            "plant_area_id": plant.id,
            "inventory_code": code,
        }
        optional_fields = (
            "category",
            "model",
            "dimensions",
            "weight",
            "unit",
            "description",
            "location",
            "purchase_receipt_date",
            "purchased_from",
            "warranty_end",
            "web1",
            "initial_value",
            "impeller_diameter",
            "flow_rate",
            "total_manometric_head",
            "rotation_speed",
            "npsh",
            "operational_status",
            "general_spare_parts",
            "observations",
            "power_hp",
            "power_kw",
            "voltage",
            "current",
            "revolutions",
            "efficiency",
            "capacity",
        )
        for field in optional_fields:
            value = getattr(item, field)
            if isinstance(value, str):
                value = clean(value) or None
            # Empty workbook cells mean "no update". This keeps existing
            # inventory details from being erased by blanks in a new import.
            if value is not None:
                values[field] = value
        if equipment is None:
            db.add(Equipment(**values))
            equipment_created += 1
        else:
            for field, value in values.items():
                setattr(equipment, field, value)
            equipment_updated += 1

    await db.flush()
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="IMPORT",
        entity_type="InventoryCatalog",
        entity_id=None,
        new_data={
            "received": len(payload.items),
            "areas_created": areas_created,
            "sections_created": sections_created,
            "links_created": links_created,
            "equipment_created": equipment_created,
            "equipment_updated": equipment_updated,
            "skipped": skipped,
        },
    )
    return InventoryImportResult(
        received=len(payload.items),
        areas_created=areas_created,
        sections_created=sections_created,
        links_created=links_created,
        equipment_created=equipment_created,
        equipment_updated=equipment_updated,
        skipped=skipped,
        errors=errors[:100],
    )


# --------------------------------------------------------------------------
# Combined tree (areas -> equipment) for the form selectors
# --------------------------------------------------------------------------
@router.get("/tree", response_model=list[AreaWithEquipment])
async def get_catalog_tree(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    section_rows = (
        await db.execute(
            select(Area.id, Area.name)
            .where(Area.merged_into_area_id.is_(None))
            .order_by(Area.name)
        )
    ).all()
    section_ids = {section_id for section_id, _ in section_rows}
    parents_by_section = await _section_parent_areas(db, section_ids)
    equipment_rows = []
    if section_ids:
        equipment_rows = (
            await db.execute(
                select(
                    Equipment.id,
                    Equipment.area_id,
                    Equipment.name,
                    Equipment.plant_area_id,
                    Equipment.inventory_code,
                    Equipment.category,
                    Equipment.location,
                    Equipment.operational_status,
                )
                .where(
                    Equipment.area_id.in_(section_ids),
                    Equipment.merged_into_equipment_id.is_(None),
                )
                .order_by(Equipment.name, Equipment.id)
            )
        ).all()
    equipment_by_section: dict[int, list[EquipmentBrief]] = {}
    for row in equipment_rows:
        equipment_by_section.setdefault(row.area_id, []).append(
            EquipmentBrief(
                id=row.id,
                name=row.name,
                plant_area_id=row.plant_area_id,
                inventory_code=row.inventory_code,
                category=row.category,
                location=row.location,
                operational_status=row.operational_status,
            )
        )
    return [
        AreaWithEquipment(
            id=section_id,
            name=section_name,
            plant_area_names=sorted(
                area_name for _, area_name in parents_by_section.get(section_id, [])
            ),
            equipment=equipment_by_section.get(section_id, []),
        )
        for section_id, section_name in section_rows
    ]


# --------------------------------------------------------------------------
# Reversible section unification
# --------------------------------------------------------------------------
@router.get("/section-merge-options", response_model=list[SectionMergeOption])
async def list_section_merge_options(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(admin_only),
):
    rows = (await db.execute(
        select(Area.id, Area.name, plant_area_sections.c.plant_area_id, PlantArea.name)
        .outerjoin(plant_area_sections, plant_area_sections.c.section_id == Area.id)
        .outerjoin(PlantArea, PlantArea.id == plant_area_sections.c.plant_area_id)
        .where(Area.merged_into_area_id.is_(None))
        .order_by(Area.name, PlantArea.name)
    )).all()
    counts = dict((await db.execute(
        select(Equipment.area_id, func.count(Equipment.id))
        .where(Equipment.merged_into_equipment_id.is_(None))
        .group_by(Equipment.area_id)
    )).all())
    seen: set[int] = set()
    result = []
    for section_id, name, plant_area_id, plant_area_name in rows:
        if section_id in seen:
            continue
        seen.add(section_id)
        result.append(SectionMergeOption(
            id=section_id, name=name, plant_area_id=plant_area_id,
            plant_area_name=plant_area_name, equipment_count=int(counts.get(section_id, 0)),
        ))
    return result


@router.post("/sections/{canonical_section_id}/merge", response_model=SectionMergeResponse)
async def merge_sections(
    canonical_section_id: int,
    payload: SectionMergeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    source_ids = payload.source_section_ids
    if canonical_section_id in source_ids:
        raise HTTPException(status_code=422, detail="La sección principal no puede estar entre las duplicadas.")
    all_ids = [canonical_section_id, *source_ids]
    rows = (await db.execute(
        select(Area).where(Area.id.in_(all_ids)).order_by(Area.id).with_for_update()
    )).scalars().all()
    sections_by_id = {row.id: row for row in rows}
    if len(sections_by_id) != len(set(all_ids)):
        raise HTTPException(status_code=404, detail="Una o más secciones no existen.")
    canonical = sections_by_id[canonical_section_id]
    sources = [sections_by_id[item] for item in source_ids]
    if canonical.merged_into_area_id is not None or any(item.merged_into_area_id is not None for item in sources):
        raise HTTPException(status_code=409, detail="Una sección seleccionada ya fue unificada.")

    active_merges = (await db.execute(
        select(SectionMergeHistory).where(SectionMergeHistory.status == "ACTIVE")
    )).scalars().all()
    active_ids = {
        int(section_id)
        for merge in active_merges
        for section_id in [merge.canonical_section_id, *(merge.source_section_ids or [])]
    }
    if active_ids.intersection(all_ids):
        raise HTTPException(status_code=409, detail="Una sección ya participa en una unificación activa. Revierte esa unión primero.")

    parent_rows = (await db.execute(
        select(plant_area_sections.c.plant_area_id, plant_area_sections.c.section_id)
        .where(plant_area_sections.c.section_id.in_(all_ids))
        .order_by(plant_area_sections.c.plant_area_id, plant_area_sections.c.section_id)
    )).all()
    parent_ids_by_section = {item: set() for item in all_ids}
    for parent_id, section_id in parent_rows:
        parent_ids_by_section[section_id].add(parent_id)
    canonical_parents = parent_ids_by_section[canonical_section_id]
    if any(parent_ids_by_section[item] != canonical_parents for item in source_ids):
        raise HTTPException(
            status_code=409,
            detail="Solo se pueden unificar secciones que pertenezcan exactamente a la misma área general. Las secciones sin área se pueden unificar entre sí.",
        )

    equipment_rows = (await db.execute(
        select(Equipment.id, Equipment.area_id).where(Equipment.area_id.in_(source_ids)).order_by(Equipment.id)
    )).all()
    work_order_rows = (await db.execute(
        select(WorkOrder.id, WorkOrder.area_id, WorkOrder.section_name)
        .where(WorkOrder.area_id.in_(source_ids)).order_by(WorkOrder.id)
    )).all()
    maintenance_rows = (await db.execute(
        select(MaintenanceRecord.id, MaintenanceRecord.area_id)
        .where(MaintenanceRecord.area_id.in_(source_ids)).order_by(MaintenanceRecord.id)
    )).all()
    direct_user_rows = (await db.execute(
        select(User.id, User.area_id).where(User.area_id.in_(source_ids)).order_by(User.id)
    )).all()
    supervisor_rows = (await db.execute(
        select(supervisor_areas.c.supervisor_id, supervisor_areas.c.area_id)
        .where(supervisor_areas.c.area_id.in_(all_ids))
        .order_by(supervisor_areas.c.supervisor_id, supervisor_areas.c.area_id)
    )).all()
    exclusion_rows = (await db.execute(
        select(supervisor_area_section_exclusions.c.supervisor_id, supervisor_area_section_exclusions.c.section_id)
        .where(supervisor_area_section_exclusions.c.section_id.in_(all_ids))
        .order_by(supervisor_area_section_exclusions.c.supervisor_id, supervisor_area_section_exclusions.c.section_id)
    )).all()
    snapshot = {
        "canonical_name": canonical.name,
        "sources": [{"id": item.id, "name": item.name} for item in sources],
        "parent_links": [{"plant_area_id": row.plant_area_id, "section_id": row.section_id} for row in parent_rows],
        "equipment": [{"id": row.id, "area_id": row.area_id} for row in equipment_rows],
        "work_orders": [{"id": row.id, "area_id": row.area_id, "section_name": row.section_name} for row in work_order_rows],
        "maintenance_records": [{"id": row.id, "area_id": row.area_id} for row in maintenance_rows],
        "users": [{"id": row.id, "area_id": row.area_id} for row in direct_user_rows],
        "supervisor_areas": [{"supervisor_id": row.supervisor_id, "area_id": row.area_id} for row in supervisor_rows],
        "exclusions": [{"supervisor_id": row.supervisor_id, "section_id": row.section_id} for row in exclusion_rows],
    }

    async def move_records(model, record_rows):
        ids = [row.id for row in record_rows]
        if ids:
            await db.execute(update(model).where(model.id.in_(ids)).values(area_id=canonical.id))

    await move_records(Equipment, equipment_rows)
    for source in sources:
        await db.execute(
            update(WorkOrder).where(WorkOrder.area_id == source.id).values(
                area_id=canonical.id,
                section_name=func.coalesce(WorkOrder.section_name, source.name),
            )
        )
    await move_records(MaintenanceRecord, maintenance_rows)
    await db.execute(update(User).where(User.area_id.in_(source_ids)).values(area_id=canonical.id))

    existing_supervisor_pairs = {(row.supervisor_id, row.area_id) for row in supervisor_rows}
    for row in supervisor_rows:
        pair = (row.supervisor_id, canonical.id)
        if row.area_id != canonical.id and pair not in existing_supervisor_pairs:
            await db.execute(insert(supervisor_areas).values(supervisor_id=row.supervisor_id, area_id=canonical.id))
    await db.execute(delete(supervisor_areas).where(supervisor_areas.c.area_id.in_(source_ids)))
    existing_exclusions = {(row.supervisor_id, row.section_id) for row in exclusion_rows}
    for row in exclusion_rows:
        pair = (row.supervisor_id, canonical.id)
        if row.section_id != canonical.id and pair not in existing_exclusions:
            await db.execute(insert(supervisor_area_section_exclusions).values(supervisor_id=row.supervisor_id, section_id=canonical.id))
    await db.execute(delete(supervisor_area_section_exclusions).where(
        supervisor_area_section_exclusions.c.section_id.in_(source_ids)
    ))

    await db.execute(delete(plant_area_sections).where(plant_area_sections.c.section_id.in_(all_ids)))
    if canonical_parents:
        for parent_id in sorted(canonical_parents):
            await db.execute(insert(plant_area_sections).values(plant_area_id=parent_id, section_id=canonical.id))
    for source in sources:
        source.merged_into_area_id = canonical.id

    history = SectionMergeHistory(
        canonical_section_id=canonical.id,
        canonical_section_name=canonical.name,
        source_section_ids=source_ids,
        source_section_names=[item.name for item in sources],
        equipment_moved=len(equipment_rows),
        work_orders_moved=len(work_order_rows),
        maintenance_records_moved=len(maintenance_rows),
        supervisor_assignments_moved=len({row.supervisor_id for row in supervisor_rows if row.area_id != canonical.id}),
        snapshot=snapshot,
        created_by_user_id=current_user.id,
    )
    db.add(history)
    await create_audit_log(
        db, user_id=current_user.id, action="MERGE_SECTIONS", entity_type="Area",
        entity_id=canonical.id,
        previous_data={"merged_section_ids": source_ids, "names": [item.name for item in sources]},
        new_data={
            "canonical_section_id": canonical.id,
            "equipment_moved": len(equipment_rows),
            "work_orders_moved": len(work_order_rows),
            "maintenance_records_moved": len(maintenance_rows),
            "supervisor_assignments_moved": history.supervisor_assignments_moved,
        },
    )
    await db.commit()
    return SectionMergeResponse(
        canonical_section_id=canonical.id,
        merged_section_ids=source_ids,
        equipment_moved=len(equipment_rows),
        work_orders_moved=len(work_order_rows),
        maintenance_records_moved=len(maintenance_rows),
        supervisor_assignments_moved=history.supervisor_assignments_moved,
    )


@router.get("/section-merges", response_model=list[SectionMergeHistoryResponse])
async def list_section_merges(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(admin_only),
):
    rows = (await db.execute(select(SectionMergeHistory).order_by(
        SectionMergeHistory.created_at.desc(), SectionMergeHistory.id.desc()
    ))).scalars().all()
    return [SectionMergeHistoryResponse(
        id=row.id, canonical_section_id=row.canonical_section_id,
        canonical_section_name=row.canonical_section_name,
        source_section_ids=row.source_section_ids, source_section_names=row.source_section_names,
        equipment_moved=row.equipment_moved, work_orders_moved=row.work_orders_moved,
        maintenance_records_moved=row.maintenance_records_moved,
        supervisor_assignments_moved=row.supervisor_assignments_moved,
        status=row.status, created_at=row.created_at, reverted_at=row.reverted_at,
    ) for row in rows]


@router.post("/section-merges/{merge_id}/revert", response_model=SectionMergeRevertResponse)
async def revert_section_merge(
    merge_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(admin_only),
):
    merge = await db.scalar(select(SectionMergeHistory).where(
        SectionMergeHistory.id == merge_id
    ).with_for_update())
    if merge is None:
        raise HTTPException(status_code=404, detail="No se encontró el historial de unificación.")
    if merge.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Esta unificación ya fue revertida.")
    snapshot = merge.snapshot or {}
    source_ids = [int(item) for item in merge.source_section_ids or []]
    all_ids = [merge.canonical_section_id, *source_ids]
    sections = (await db.execute(select(Area).where(Area.id.in_(all_ids)).order_by(Area.id).with_for_update())).scalars().all()
    section_by_id = {item.id: item for item in sections}
    if len(section_by_id) != len(set(all_ids)):
        raise HTTPException(status_code=409, detail="Falta una sección del registro original; no se revirtió ningún cambio.")
    canonical = section_by_id[merge.canonical_section_id]
    if canonical.merged_into_area_id is not None or canonical.name != snapshot["canonical_name"]:
        raise HTTPException(status_code=409, detail="La sección principal cambió después de la unión; no se revirtió ningún cambio.")
    if any(section_by_id[source_id].merged_into_area_id != canonical.id for source_id in source_ids):
        raise HTTPException(status_code=409, detail="Los vínculos de secciones cambiaron; no se revirtió ningún cambio.")

    async def ensure_moved(model, rows, field="area_id"):
        ids = [int(row["id"]) for row in rows]
        if ids:
            present = set((await db.execute(select(model.id).where(
                model.id.in_(ids), getattr(model, field) == canonical.id
            ))).scalars().all())
            if present != set(ids):
                raise HTTPException(status_code=409, detail="Algunos registros cambiaron después de la unión; no se revirtió ningún cambio.")

    await ensure_moved(Equipment, snapshot.get("equipment", []))
    await ensure_moved(WorkOrder, snapshot.get("work_orders", []))
    await ensure_moved(MaintenanceRecord, snapshot.get("maintenance_records", []))
    await ensure_moved(User, snapshot.get("users", []))
    for row in snapshot.get("work_orders", []):
        current_name = await db.scalar(select(WorkOrder.section_name).where(WorkOrder.id == int(row["id"])))
        source = section_by_id[int(row["area_id"])]
        expected_name = row["section_name"] or source.name
        if current_name != expected_name:
            raise HTTPException(status_code=409, detail="Se modificó el nombre histórico de una OT; no se revirtió ningún cambio.")

    expected_parents = {int(row["plant_area_id"]) for row in snapshot.get("parent_links", [])}
    current_parents = set((await db.execute(select(plant_area_sections.c.plant_area_id).where(
        plant_area_sections.c.section_id == canonical.id
    ))).scalars().all())
    source_parent_link = await db.scalar(select(plant_area_sections.c.plant_area_id).where(
        plant_area_sections.c.section_id.in_(source_ids)
    ).limit(1))
    if current_parents != expected_parents or source_parent_link is not None:
        raise HTTPException(status_code=409, detail="Se cambiaron los vínculos con áreas generales; no se revirtió ningún cambio.")

    expected_scope = {(int(row["supervisor_id"]), int(row["area_id"])) for row in snapshot.get("supervisor_areas", [])}
    expected_exclusions = {(int(row["supervisor_id"]), int(row["section_id"])) for row in snapshot.get("exclusions", [])}
    current_scope_rows = (await db.execute(select(supervisor_areas.c.supervisor_id, supervisor_areas.c.area_id).where(
        supervisor_areas.c.area_id.in_(all_ids)
    ))).all()
    current_exclusion_rows = (await db.execute(select(
        supervisor_area_section_exclusions.c.supervisor_id,
        supervisor_area_section_exclusions.c.section_id,
    ).where(supervisor_area_section_exclusions.c.section_id.in_(all_ids)))).all()
    mapped_scope = {(int(row.supervisor_id), merge.canonical_section_id) for row in current_scope_rows}
    mapped_exclusions = {(int(row.supervisor_id), merge.canonical_section_id) for row in current_exclusion_rows}
    after_scope = {(user_id, merge.canonical_section_id) for user_id, _ in expected_scope}
    after_exclusions = {(user_id, merge.canonical_section_id) for user_id, _ in expected_exclusions}
    if mapped_scope != after_scope or mapped_exclusions != after_exclusions:
        raise HTTPException(status_code=409, detail="Se cambiaron los permisos de supervisores; no se revirtió ningún cambio.")

    async def restore_ids(model, rows):
        for row in rows:
            await db.execute(update(model).where(model.id == int(row["id"])).values(area_id=int(row["area_id"])))
    await restore_ids(Equipment, snapshot.get("equipment", []))
    await restore_ids(WorkOrder, snapshot.get("work_orders", []))
    for row in snapshot.get("work_orders", []):
        await db.execute(update(WorkOrder).where(WorkOrder.id == int(row["id"])).values(section_name=row["section_name"]))
    await restore_ids(MaintenanceRecord, snapshot.get("maintenance_records", []))
    for row in snapshot.get("users", []):
        await db.execute(update(User).where(User.id == int(row["id"])).values(area_id=int(row["area_id"])))
    await db.execute(delete(supervisor_areas).where(supervisor_areas.c.area_id.in_(all_ids)))
    for row in snapshot.get("supervisor_areas", []):
        await db.execute(insert(supervisor_areas).values(supervisor_id=int(row["supervisor_id"]), area_id=int(row["area_id"])))
    await db.execute(delete(supervisor_area_section_exclusions).where(
        supervisor_area_section_exclusions.c.section_id.in_(all_ids)
    ))
    for row in snapshot.get("exclusions", []):
        await db.execute(insert(supervisor_area_section_exclusions).values(
            supervisor_id=int(row["supervisor_id"]), section_id=int(row["section_id"])
        ))
    await db.execute(delete(plant_area_sections).where(plant_area_sections.c.section_id.in_(all_ids)))
    for row in snapshot.get("parent_links", []):
        await db.execute(insert(plant_area_sections).values(
            plant_area_id=int(row["plant_area_id"]), section_id=int(row["section_id"])
        ))
    for item in snapshot.get("sources", []):
        section_by_id[int(item["id"])].merged_into_area_id = None
    merge.status = "REVERTED"
    merge.reverted_by_user_id = current_user.id
    merge.reverted_at = datetime.now(timezone.utc)
    await create_audit_log(
        db, user_id=current_user.id, action="REVERT_SECTION_MERGE",
        entity_type="SectionMergeHistory", entity_id=merge.id,
        previous_data={"status": "ACTIVE", "canonical_section_id": canonical.id, "source_section_ids": source_ids},
        new_data={"status": "REVERTED"},
    )
    await db.commit()
    return SectionMergeRevertResponse(merge_id=merge.id, status=merge.status)


# --------------------------------------------------------------------------
# Areas
# --------------------------------------------------------------------------
@router.get("/areas", response_model=list[AreaResponse])
async def list_areas(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Area).where(Area.merged_into_area_id.is_(None)).order_by(Area.name)
    )
    return result.scalars().all()


@router.post("/areas", response_model=AreaResponse, status_code=status.HTTP_201_CREATED)
async def create_area(
    payload: AreaCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="El nombre del área no puede estar vacío")
    if await _has_area_name_conflict(db, name=name):
        raise HTTPException(status_code=409, detail="Ya existe un área con ese nombre")
    area = Area(name=name)
    db.add(area)
    await db.flush()
    await create_audit_log(
        db, user_id=current_user.id, action="CREATE",
        entity_type="Area", entity_id=area.id, new_data={"name": area.name},
    )
    await db.refresh(area)
    return area


@router.patch("/areas/{area_id}", response_model=AreaResponse)
async def update_area(
    area_id: int,
    payload: AreaUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(Area).where(Area.id == area_id))
    area = result.scalar_one_or_none()
    if area is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área no encontrada")
    if area.merged_into_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta sección fue unificada; edita la sección principal.")
    previous = {"name": area.name}
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="El nombre del área no puede estar vacío")
        if await _has_area_name_conflict(
            db, name=name, exclude_section_id=area_id, section_id=area_id
        ):
            raise HTTPException(status_code=409, detail="Ya existe una sección con ese nombre en esta área")
        area.name = name
    await create_audit_log(
        db, user_id=current_user.id, action="UPDATE",
        entity_type="Area", entity_id=area.id,
        previous_data=previous, new_data={"name": area.name},
    )
    await db.refresh(area)
    return area


@router.delete("/areas/{area_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_area(
    area_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(Area).where(Area.id == area_id))
    area = result.scalar_one_or_none()
    if area is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área no encontrada")
    if area.merged_into_area_id is not None:
        raise HTTPException(status_code=409, detail="Esta sección fue unificada y se conserva como referencia histórica.")
    dependencies = [
        ("tipos de equipo", select(Equipment.id).where(Equipment.area_id == area_id)),
        ("órdenes de trabajo", select(WorkOrder.id).where(WorkOrder.area_id == area_id)),
        ("registros de mantención", select(MaintenanceRecord.id).where(MaintenanceRecord.area_id == area_id)),
        ("usuarios", select(User.id).where(User.area_id == area_id)),
        ("asignaciones de supervisores", select(supervisor_areas.c.supervisor_id).where(supervisor_areas.c.area_id == area_id)),
    ]
    for label, query in dependencies:
        if (await db.execute(query.limit(1))).first() is not None:
            raise HTTPException(
                status_code=409,
                detail=f"No se puede eliminar el área porque tiene {label} asociados",
            )
    await create_audit_log(
        db, user_id=current_user.id, action="DELETE",
        entity_type="Area", entity_id=area.id, previous_data={"name": area.name},
    )
    await db.delete(area)


# --------------------------------------------------------------------------
# Equipment (types, belongs directly to an area)
# --------------------------------------------------------------------------
@router.get("/equipment", response_model=list[EquipmentResponse])
async def list_equipment(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Equipment)
        .where(Equipment.merged_into_equipment_id.is_(None))
        .order_by(Equipment.name)
    )
    return result.scalars().all()


@router.get("/equipment-inventory", response_model=list[EquipmentInventoryResponse])
async def list_equipment_inventory(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Equipment, Area.id, Area.name, PlantArea.id, PlantArea.name)
        .outerjoin(Area, Equipment.area_id == Area.id)
        .outerjoin(PlantArea, Equipment.plant_area_id == PlantArea.id)
        .where(Equipment.merged_into_equipment_id.is_(None))
        .order_by(Equipment.name, Equipment.id)
    )
    equipment_rows = result.all()
    equipment_ids = [equipment.id for equipment, *_ in equipment_rows]
    section_ids = {equipment.area_id for equipment, *_ in equipment_rows}
    parent_areas = await _section_parent_areas(db, section_ids)
    latest_work_order_dates: dict[int, object] = {}
    if equipment_ids:
        execution_date = func.coalesce(
            WorkOrder.execution_date, cast(WorkOrder.completed_at, Date)
        )
        latest_result = await db.execute(
            select(WorkOrder.equipment_id, func.max(execution_date))
            .where(
                WorkOrder.equipment_id.in_(equipment_ids),
                WorkOrder.status.in_(
                    [WorkOrderStatus.COMPLETED.value, WorkOrderStatus.APPROVED.value]
                ),
                execution_date.is_not(None),
            )
            .group_by(WorkOrder.equipment_id)
        )
        latest_work_order_dates = dict(latest_result.all())

    rows = []
    for equipment, area_id, area_name, plant_area_id, plant_area_name in equipment_rows:
        # Older catalog equipment may only have the legacy section (area_id).
        # If that section belongs to one parent area, display it in that area;
        # when the section belongs to several, keep it explicitly unassigned.
        if plant_area_id is None:
            candidates = parent_areas.get(equipment.area_id, [])
            if len(candidates) == 1:
                plant_area_id, plant_area_name = candidates[0]
        item = EquipmentInventoryResponse(
            **{
                field: getattr(equipment, field)
                for field in EquipmentInventoryResponse.model_fields
                if field not in {"area_id", "plant_area_id", "area_name", "plant_area_name"}
            },
            area_id=area_id,
            plant_area_id=plant_area_id,
            area_name=area_name,
            plant_area_name=plant_area_name,
        )
        item.last_maintenance_date = latest_work_order_dates.get(equipment.id)
        if current_user.role != UserRole.ADMIN:
            item.initial_value = None
        rows.append(item)
    return rows


@router.patch("/equipment/{equipment_id}/inventory", response_model=EquipmentInventoryResponse)
async def update_equipment_inventory(
    equipment_id: int,
    payload: EquipmentInventoryUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    can_edit_inventory = current_user.role == UserRole.ADMIN or (
        current_user.role == UserRole.WORKER
        and current_user.can_manage_equipment_inventory
    )
    if not can_edit_inventory:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para editar el inventario de equipos.",
        )
    if (
        current_user.role != UserRole.ADMIN
        and "initial_value" in payload.model_fields_set
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo un administrador puede modificar el valor inicial.",
        )
    result = await db.execute(
        select(Equipment, Area.id, Area.name, PlantArea.id, PlantArea.name)
        .outerjoin(Area, Equipment.area_id == Area.id)
        .outerjoin(PlantArea, Equipment.plant_area_id == PlantArea.id)
        .where(Equipment.id == equipment_id)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Equipo no encontrado")
    equipment, area_id, area_name, plant_area_id, plant_area_name = row
    if plant_area_id is None:
        candidates = (await _section_parent_areas(db, {equipment.area_id})).get(
            equipment.area_id, []
        )
        if len(candidates) == 1:
            plant_area_id, plant_area_name = candidates[0]
    changes = payload.model_dump(exclude_unset=True, mode="json")
    previous = {
        key: (getattr(equipment, key).isoformat() if hasattr(getattr(equipment, key), "isoformat") else getattr(equipment, key))
        for key in changes
    }
    for key, value in payload.model_dump(exclude_unset=True).items():
        if isinstance(value, str):
            value = value.strip() or None
        setattr(equipment, key, value)
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="UPDATE",
        entity_type="EquipmentInventory",
        entity_id=equipment.id,
        previous_data=jsonable_encoder(previous),
        new_data=changes,
    )
    await db.flush()
    response = EquipmentInventoryResponse(
        **{
            field: getattr(equipment, field)
            for field in EquipmentInventoryResponse.model_fields
            if field not in {"area_id", "plant_area_id", "area_name", "plant_area_name"}
        },
        area_id=area_id,
        plant_area_id=plant_area_id,
        area_name=area_name,
        plant_area_name=plant_area_name,
    )
    execution_date = func.coalesce(
        WorkOrder.execution_date, cast(WorkOrder.completed_at, Date)
    )
    response.last_maintenance_date = await db.scalar(
        select(func.max(execution_date)).where(
            WorkOrder.equipment_id == equipment.id,
            WorkOrder.status.in_(
                [WorkOrderStatus.COMPLETED.value, WorkOrderStatus.APPROVED.value]
            ),
            execution_date.is_not(None),
        )
    )
    if current_user.role != UserRole.ADMIN:
        response.initial_value = None
    return response


@router.post(
    "/equipment/{canonical_equipment_id}/merge",
    response_model=EquipmentMergeResponse,
)
async def merge_equipment_records(
    canonical_equipment_id: int,
    payload: EquipmentMergeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Move linked history to one canonical equipment and retain merged aliases."""
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Solo administradores pueden unificar equipos.")
    source_ids = payload.source_equipment_ids
    if canonical_equipment_id in source_ids:
        raise HTTPException(status_code=422, detail="El equipo principal no puede estar entre los duplicados.")

    requested_ids = [canonical_equipment_id, *source_ids]
    rows = (await db.execute(
        select(Equipment)
        .where(Equipment.id.in_(requested_ids))
        .order_by(Equipment.id)
        .with_for_update()
    )).scalars().all()
    equipment_by_id = {item.id: item for item in rows}
    if len(equipment_by_id) != len(set(requested_ids)):
        raise HTTPException(status_code=404, detail="Uno o más equipos no existen en el inventario.")
    canonical = equipment_by_id[canonical_equipment_id]
    if canonical.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="El equipo principal ya fue unificado con otro.")
    sources = [equipment_by_id[item_id] for item_id in source_ids]
    already_merged = [item.id for item in sources if item.merged_into_equipment_id is not None]
    if already_merged:
        raise HTTPException(status_code=409, detail="Uno de los equipos seleccionados ya fue unificado.")

    work_order_assignments = (await db.execute(
        select(WorkOrder.id, WorkOrder.equipment_id).where(WorkOrder.equipment_id.in_(source_ids))
    )).all()
    maintenance_assignments = (await db.execute(
        select(MaintenanceRecord.id, MaintenanceRecord.equipment_id).where(
            MaintenanceRecord.equipment_id.in_(source_ids)
        )
    )).all()
    preventive_assignments = (await db.execute(
        select(PreventivePlan.id, PreventivePlan.equipment_id).where(
            PreventivePlan.equipment_id.in_(source_ids)
        )
    )).all()
    legacy_life_assignments = (await db.execute(
        select(EquipmentLegacyLifeRecord.id, EquipmentLegacyLifeRecord.equipment_id).where(
            EquipmentLegacyLifeRecord.equipment_id.in_(source_ids)
        )
    )).all()
    child_alias_assignments = (await db.execute(
        select(Equipment.id, Equipment.merged_into_equipment_id).where(
            Equipment.merged_into_equipment_id.in_(source_ids)
        )
    )).all()
    equipment_snapshots = {
        str(item.id): {
            column.name: _snapshot_value(getattr(item, column.name))
            for column in Equipment.__table__.columns
        }
        for item in [canonical, *sources]
    }
    merge_snapshot = {
        "equipment": equipment_snapshots,
        "work_orders": [{"id": row.id, "equipment_id": row.equipment_id} for row in work_order_assignments],
        "maintenance_records": [{"id": row.id, "equipment_id": row.equipment_id} for row in maintenance_assignments],
        "preventive_plans": [{"id": row.id, "equipment_id": row.equipment_id} for row in preventive_assignments],
        "equipment_legacy_life_records": [{"id": row.id, "equipment_id": row.equipment_id} for row in legacy_life_assignments],
        "child_aliases": [{"id": row.id, "merged_into_equipment_id": row.merged_into_equipment_id} for row in child_alias_assignments],
    }

    # Keep the canonical record's values when present; fill only blank fields
    # from duplicates so inventory data is retained without overwriting it.
    ficha_fields = (
        "category", "model", "dimensions", "weight", "unit", "description", "location",
        "purchase_receipt_date", "purchased_from", "warranty_end", "web1", "initial_value",
        "impeller_diameter", "flow_rate", "total_manometric_head", "rotation_speed", "npsh",
        "operational_status", "general_spare_parts", "observations", "power_hp", "power_kw",
        "voltage", "current", "revolutions", "efficiency", "capacity",
    )
    transferred_sheet = False
    for source in sources:
        for field in ficha_fields:
            current = getattr(canonical, field)
            incoming = getattr(source, field)
            if current is None or (isinstance(current, str) and not current.strip()):
                if incoming is not None and (not isinstance(incoming, str) or incoming.strip()):
                    setattr(canonical, field, incoming)
        custom_attributes = list(canonical.custom_attributes or [])
        existing_labels = {str(item.get("label", "")).strip().casefold() for item in custom_attributes}
        for attribute in source.custom_attributes or []:
            label = str(attribute.get("label", "")).strip()
            if label and label.casefold() not in existing_labels:
                custom_attributes.append(attribute)
                existing_labels.add(label.casefold())
        canonical.custom_attributes = custom_attributes
        if not canonical.life_sheet_file_id and source.life_sheet_file_id and not transferred_sheet:
            canonical.life_sheet_file_id = source.life_sheet_file_id
            canonical.life_sheet_url = source.life_sheet_url
            transferred_sheet = True

    work_orders_moved = (await db.execute(
        update(WorkOrder)
        .where(WorkOrder.equipment_id.in_(source_ids))
        .values(equipment_id=canonical_equipment_id)
    )).rowcount
    work_orders_moved = len(work_order_assignments) if work_orders_moved is None or work_orders_moved < 0 else work_orders_moved
    maintenance_moved = (await db.execute(
        update(MaintenanceRecord)
        .where(MaintenanceRecord.equipment_id.in_(source_ids))
        .values(equipment_id=canonical_equipment_id)
    )).rowcount
    maintenance_moved = len(maintenance_assignments) if maintenance_moved is None or maintenance_moved < 0 else maintenance_moved
    plans_moved = (await db.execute(
        update(PreventivePlan)
        .where(PreventivePlan.equipment_id.in_(source_ids))
        .values(equipment_id=canonical_equipment_id)
    )).rowcount
    plans_moved = len(preventive_assignments) if plans_moved is None or plans_moved < 0 else plans_moved
    legacy_life_moved = (await db.execute(
        update(EquipmentLegacyLifeRecord)
        .where(EquipmentLegacyLifeRecord.equipment_id.in_(source_ids))
        .values(equipment_id=canonical_equipment_id)
    )).rowcount
    legacy_life_moved = len(legacy_life_assignments) if legacy_life_moved is None or legacy_life_moved < 0 else legacy_life_moved

    # Flatten any older aliases so historical links resolve directly to the
    # surviving equipment if a canonical record is unified again later.
    await db.execute(
        update(Equipment)
        .where(Equipment.merged_into_equipment_id.in_(source_ids))
        .values(merged_into_equipment_id=canonical_equipment_id)
    )
    for source in sources:
        source.merged_into_equipment_id = canonical_equipment_id
    merge_history = EquipmentMergeHistory(
        canonical_equipment_id=canonical_equipment_id,
        canonical_equipment_name=canonical.name,
        source_equipment_ids=source_ids,
        source_equipment_names=[source.name for source in sources],
        work_orders_moved=work_orders_moved,
        maintenance_records_moved=maintenance_moved,
        preventive_plans_moved=plans_moved,
        snapshot=merge_snapshot,
        created_by_user_id=current_user.id,
    )
    db.add(merge_history)
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="MERGE_EQUIPMENT",
        entity_type="Equipment",
        entity_id=canonical_equipment_id,
        previous_data={"merged_equipment_ids": source_ids},
        new_data={
            "canonical_equipment_id": canonical_equipment_id,
            "work_orders_moved": work_orders_moved,
            "maintenance_records_moved": maintenance_moved,
            "preventive_plans_moved": plans_moved,
        },
    )
    await db.commit()

    life_sheet_status = canonical.life_sheet_sync_status
    try:
        from app.api.routes.equipment_life import sync_equipment_from_database

        synced = await sync_equipment_from_database(db, canonical_equipment_id)
        if synced:
            canonical.life_sheet_sync_status = "SYNCED"
            canonical.life_sheet_sync_error = None
            life_sheet_status = "SYNCED"
        merge_history.life_sheet_sync_status = life_sheet_status
        await db.commit()
    except Exception as exc:  # Drive sync must not undo the database merge.
        canonical.life_sheet_sync_status = "FAILED"
        canonical.life_sheet_sync_error = str(exc)[:500]
        life_sheet_status = "FAILED"
        merge_history.life_sheet_sync_status = life_sheet_status
        await db.commit()

    return EquipmentMergeResponse(
        canonical_equipment_id=canonical_equipment_id,
        merged_equipment_ids=source_ids,
        work_orders_moved=work_orders_moved,
        maintenance_records_moved=maintenance_moved,
        preventive_plans_moved=plans_moved,
        life_sheet_sync_status=life_sheet_status,
    )


@router.get("/equipment-merges", response_model=list[EquipmentMergeHistoryResponse])
async def list_equipment_merges(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Solo administradores pueden revisar unificaciones.")
    rows = (await db.execute(
        select(EquipmentMergeHistory).order_by(EquipmentMergeHistory.created_at.desc(), EquipmentMergeHistory.id.desc())
    )).scalars().all()
    return [
        EquipmentMergeHistoryResponse(
            id=row.id,
            canonical_equipment_id=row.canonical_equipment_id,
            canonical_equipment_name=row.canonical_equipment_name,
            source_equipment_ids=row.source_equipment_ids,
            source_equipment_names=row.source_equipment_names,
            work_orders_moved=row.work_orders_moved,
            maintenance_records_moved=row.maintenance_records_moved,
            preventive_plans_moved=row.preventive_plans_moved,
            status=row.status,
            life_sheet_sync_status=row.life_sheet_sync_status,
            created_at=row.created_at,
            reverted_at=row.reverted_at,
        )
        for row in rows
    ]


@router.post(
    "/equipment-merges/{merge_id}/revert",
    response_model=EquipmentMergeRevertResponse,
)
async def revert_equipment_merge(
    merge_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Solo administradores pueden revertir unificaciones.")
    merge = await db.scalar(
        select(EquipmentMergeHistory)
        .where(EquipmentMergeHistory.id == merge_id)
        .with_for_update()
    )
    if merge is None:
        raise HTTPException(status_code=404, detail="No se encontró el historial de unificación.")
    if merge.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Esta unificación ya fue revertida.")

    snapshot = merge.snapshot or {}
    equipment_snapshots = snapshot.get("equipment", {})
    source_ids = merge.source_equipment_ids or []
    all_ids = [merge.canonical_equipment_id, *source_ids]
    equipment_rows = (await db.execute(
        select(Equipment)
        .where(Equipment.id.in_(all_ids))
        .order_by(Equipment.id)
        .with_for_update()
    )).scalars().all()
    equipment_by_id = {item.id: item for item in equipment_rows}
    if len(equipment_by_id) != len(set(all_ids)):
        raise HTTPException(status_code=409, detail="Falta un equipo del registro original; no se revirtió ningún cambio.")
    canonical = equipment_by_id[merge.canonical_equipment_id]
    if canonical.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="El equipo principal fue unificado nuevamente. Revierte primero esa unificación.")
    if any(equipment_by_id[source_id].merged_into_equipment_id != canonical.id for source_id in source_ids):
        raise HTTPException(status_code=409, detail="Los vínculos de equipos cambiaron después de esta unificación; no se revirtió ningún cambio.")

    async def restore_assignments(model, rows: list[dict], field_name: str = "equipment_id") -> None:
        grouped: dict[int, list[int]] = {}
        for item in rows:
            grouped.setdefault(int(item[field_name]), []).append(int(item["id"]))
        for original_equipment_id, row_ids in grouped.items():
            current_ids = set((await db.execute(
                select(model.id).where(model.id.in_(row_ids), model.equipment_id == canonical.id)
            )).scalars().all())
            if current_ids != set(row_ids):
                raise HTTPException(status_code=409, detail="Algunos registros cambiaron después de la unificación; no se revirtió ningún cambio.")
            await db.execute(
                update(model).where(model.id.in_(row_ids), model.equipment_id == canonical.id)
                .values(equipment_id=original_equipment_id)
            )

    await restore_assignments(WorkOrder, snapshot.get("work_orders", []))
    await restore_assignments(MaintenanceRecord, snapshot.get("maintenance_records", []))
    await restore_assignments(PreventivePlan, snapshot.get("preventive_plans", []))
    await restore_assignments(EquipmentLegacyLifeRecord, snapshot.get("equipment_legacy_life_records", []))

    child_aliases = snapshot.get("child_aliases", [])
    for alias_item in child_aliases:
        alias_id = int(alias_item["id"])
        alias = equipment_by_id.get(alias_id)
        if alias is None:
            alias = await db.scalar(select(Equipment).where(Equipment.id == alias_id).with_for_update())
        if alias is None or alias.merged_into_equipment_id != canonical.id:
            raise HTTPException(status_code=409, detail="La jerarquía de equipos cambió; no se revirtió ningún cambio.")
        alias.merged_into_equipment_id = int(alias_item["merged_into_equipment_id"])

    for equipment_id in all_ids:
        _restore_equipment_snapshot(equipment_by_id[equipment_id], equipment_snapshots[str(equipment_id)])
    merge.status = "REVERTED"
    merge.reverted_by_user_id = current_user.id
    merge.reverted_at = datetime.now(timezone.utc)
    await create_audit_log(
        db,
        user_id=current_user.id,
        action="REVERT_EQUIPMENT_MERGE",
        entity_type="EquipmentMergeHistory",
        entity_id=merge.id,
        previous_data={"status": "ACTIVE", "canonical_equipment_id": canonical.id, "source_equipment_ids": source_ids},
        new_data={"status": "REVERTED"},
    )
    await db.commit()

    life_sheet_status = "SYNCED"
    try:
        from app.api.routes.equipment_life import sync_equipment_from_database

        for equipment_id in all_ids:
            await sync_equipment_from_database(db, equipment_id)
        merge.life_sheet_sync_status = life_sheet_status
        await db.commit()
    except Exception as exc:  # Database rollback remains complete even if Drive is unavailable.
        life_sheet_status = "FAILED"
        merge.life_sheet_sync_status = life_sheet_status
        canonical.life_sheet_sync_status = "FAILED"
        canonical.life_sheet_sync_error = str(exc)[:500]
        await db.commit()

    return EquipmentMergeRevertResponse(
        merge_id=merge.id,
        status=merge.status,
        life_sheet_sync_status=life_sheet_status,
    )


@router.patch("/equipment/{equipment_id}/catalog-names", response_model=InventoryCatalogNamesResponse)
async def update_inventory_catalog_names(
    equipment_id: int,
    payload: InventoryCatalogNamesUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Rename catalog labels atomically without changing equipment assignments."""
    if not _can_manage_inventory_catalog_names(current_user):
        raise HTTPException(status_code=403, detail="No tienes permiso para administrar nombres del inventario.")
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        raise HTTPException(status_code=400, detail="Indica al menos un nombre para actualizar.")

    result = await db.execute(
        select(Equipment, Area, PlantArea)
        .outerjoin(Area, Equipment.area_id == Area.id)
        .outerjoin(PlantArea, Equipment.plant_area_id == PlantArea.id)
        .where(Equipment.id == equipment_id)
        .with_for_update(of=Equipment)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado.")
    equipment, section, plant_area = row
    previous_names = {
        "equipment_name": equipment.name,
        "section_name": section.name if section else None,
        "plant_area_name": plant_area.name if plant_area else None,
    }

    if "equipment_name" in changes:
        equipment.name = changes["equipment_name"]

    if "section_name" in changes:
        if section is None:
            raise HTTPException(status_code=400, detail="Este equipo no tiene una sección asignada.")
        if await _has_area_name_conflict(
            db, name=changes["section_name"], exclude_section_id=section.id, section_id=section.id
        ):
            raise HTTPException(status_code=409, detail="Ya existe una sección con ese nombre en esta área.")
        section.name = changes["section_name"]

    if "plant_area_name" in changes:
        if plant_area is None:
            raise HTTPException(status_code=400, detail="Este equipo no tiene un área general asignada.")
        duplicate_area = await db.scalar(
            select(PlantArea.id).where(
                PlantArea.id != plant_area.id,
                func.lower(func.trim(PlantArea.name)) == changes["plant_area_name"].lower(),
            ).limit(1)
        )
        if duplicate_area is not None:
            raise HTTPException(status_code=409, detail="Ya existe un área general con ese nombre.")
        plant_area.name = changes["plant_area_name"]

    # The assignment IDs remain the same. Work order labels are snapshots, so
    # renaming the live catalog does not rewrite historical OT displays.
    for entity, entity_type, entity_id, field in (
        (equipment, "Equipment", equipment.id, "equipment_name"),
        (section, "Area", section.id if section else None, "section_name"),
        (plant_area, "PlantArea", plant_area.id if plant_area else None, "plant_area_name"),
    ):
        if entity is not None and field in changes:
            await create_audit_log(
                db,
                user_id=current_user.id,
                action="UPDATE",
                entity_type=entity_type,
                entity_id=entity_id,
                previous_data={"name": previous_names[field]},
                new_data={"name": changes[field], "source": "equipment_inventory"},
            )

    await db.flush()
    return InventoryCatalogNamesResponse(
        id=equipment.id,
        name=equipment.name,
        inventory_code=equipment.inventory_code,
        area_id=section.id if section else None,
        plant_area_id=plant_area.id if plant_area else None,
        area_name=section.name if section else None,
        plant_area_name=plant_area.name if plant_area else None,
    )


@router.post("/equipment", response_model=EquipmentResponse, status_code=status.HTTP_201_CREATED)
async def create_equipment(
    payload: EquipmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(catalog_writer),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="El nombre del tipo de equipo no puede estar vacío")
    area = await db.get(Area, payload.area_id)
    if area is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Área no válida")
    if area.merged_into_area_id is not None:
        raise HTTPException(status_code=409, detail="La sección fue unificada; selecciona la sección principal.")
    if (
        current_user.role == UserRole.SUPERVISOR
        and payload.area_id not in current_user.area_ids
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo puedes agregar equipos a tus secciones asignadas",
        )
    duplicate_id = await db.scalar(
        select(Equipment.id).where(
            Equipment.area_id == payload.area_id,
            func.lower(func.trim(Equipment.name)) == name.lower(),
        ).limit(1)
    )
    if duplicate_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe un equipo con ese nombre en esta sección",
        )
    inventory_code = (payload.inventory_code or "").strip().upper() or None
    if inventory_code:
        duplicate_code = await db.scalar(
            select(Equipment.id).where(Equipment.inventory_code == inventory_code).limit(1)
        )
        if duplicate_code is not None:
            raise HTTPException(status_code=409, detail="Ya existe un equipo con ese ID de inventario")
    plant_area_id = payload.plant_area_id
    if plant_area_id is not None:
        selected_plant_area = await db.get(PlantArea, plant_area_id)
        if selected_plant_area is None:
            raise HTTPException(status_code=400, detail="Área de planta no válida")
        if selected_plant_area.merged_into_plant_area_id is not None:
            raise HTTPException(status_code=409, detail="El área fue unificada; selecciona el área principal.")
    if plant_area_id is not None:
        linked = await db.scalar(
            select(plant_area_sections.c.section_id).where(
                plant_area_sections.c.plant_area_id == plant_area_id,
                plant_area_sections.c.section_id == payload.area_id,
            )
        )
        if linked is None:
            raise HTTPException(
                status_code=400,
                detail="Primero vincula la sección seleccionada con esa área.",
            )
    equipment = Equipment(
        name=name,
        area_id=payload.area_id,
        plant_area_id=plant_area_id,
        inventory_code=inventory_code,
        category=(payload.category or "").strip() or None,
        location=(payload.location or "").strip() or None,
        operational_status=(payload.operational_status or "").strip() or None,
    )
    db.add(equipment)
    await db.flush()
    await create_audit_log(
        db, user_id=current_user.id, action="CREATE",
        entity_type="Equipment", entity_id=equipment.id,
        new_data={"name": equipment.name, "area_id": equipment.area_id},
    )
    await db.refresh(equipment)
    return equipment


@router.patch("/equipment/{equipment_id}", response_model=EquipmentResponse)
async def update_equipment(
    equipment_id: int,
    payload: EquipmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(Equipment).where(Equipment.id == equipment_id))
    equipment = result.scalar_one_or_none()
    if equipment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Equipo no encontrado")
    previous = {
        "name": equipment.name,
        "area_id": equipment.area_id,
        "plant_area_id": equipment.plant_area_id,
        "inventory_code": equipment.inventory_code,
        "category": equipment.category,
        "location": equipment.location,
        "operational_status": equipment.operational_status,
    }
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="El nombre del tipo de equipo no puede estar vacío")
        equipment.name = name
    if payload.area_id is not None:
        section = await db.get(Area, payload.area_id)
        if section is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Área no válida")
        if section.merged_into_area_id is not None:
            raise HTTPException(status_code=409, detail="La sección fue unificada; selecciona la sección principal.")
        equipment.area_id = payload.area_id
    if payload.plant_area_id is not None:
        selected_plant_area = await db.get(PlantArea, payload.plant_area_id)
        if selected_plant_area is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Área de planta no válida")
        if selected_plant_area.merged_into_plant_area_id is not None:
            raise HTTPException(status_code=409, detail="El área fue unificada; selecciona el área principal.")
        equipment.plant_area_id = payload.plant_area_id
    target_area_id = payload.area_id if payload.area_id is not None else equipment.area_id
    target_plant_area_id = (
        payload.plant_area_id
        if payload.plant_area_id is not None
        else equipment.plant_area_id
    )
    if target_plant_area_id is not None:
        linked = await db.scalar(
            select(plant_area_sections.c.section_id).where(
                plant_area_sections.c.plant_area_id == target_plant_area_id,
                plant_area_sections.c.section_id == target_area_id,
            )
        )
        if linked is None:
            raise HTTPException(
                status_code=400,
                detail="La sección no está asociada al área general seleccionada.",
            )
    if payload.inventory_code is not None:
        inventory_code = payload.inventory_code.strip().upper() or None
        duplicate = await db.scalar(
            select(Equipment.id).where(
                Equipment.inventory_code == inventory_code,
                Equipment.id != equipment_id,
            ).limit(1)
        ) if inventory_code else None
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="Ya existe un equipo con ese ID de inventario")
        equipment.inventory_code = inventory_code
    if payload.category is not None:
        equipment.category = payload.category.strip() or None
    if payload.location is not None:
        equipment.location = payload.location.strip() or None
    if payload.operational_status is not None:
        equipment.operational_status = payload.operational_status.strip() or None
    await create_audit_log(
        db, user_id=current_user.id, action="UPDATE",
        entity_type="Equipment", entity_id=equipment.id,
        previous_data=previous,
        new_data={
            "name": equipment.name,
            "area_id": equipment.area_id,
            "plant_area_id": equipment.plant_area_id,
            "inventory_code": equipment.inventory_code,
            "category": equipment.category,
            "location": equipment.location,
            "operational_status": equipment.operational_status,
        },
    )
    await db.refresh(equipment)
    return equipment


@router.delete("/equipment/{equipment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_equipment(
    equipment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(Equipment).where(Equipment.id == equipment_id))
    equipment = result.scalar_one_or_none()
    if equipment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Equipo no encontrado")
    if equipment.merged_into_equipment_id is not None:
        raise HTTPException(status_code=409, detail="Este equipo fue unificado y se conserva como referencia histórica.")
    has_merged_aliases = await db.scalar(
        select(Equipment.id).where(Equipment.merged_into_equipment_id == equipment_id).limit(1)
    )
    if has_merged_aliases is not None:
        raise HTTPException(status_code=409, detail="No se puede eliminar el equipo principal mientras conserve equipos unificados.")
    references = [
        select(WorkOrder.id).where(WorkOrder.equipment_id == equipment_id),
        select(MaintenanceRecord.id).where(MaintenanceRecord.equipment_id == equipment_id),
    ]
    for query in references:
        if (await db.execute(query.limit(1))).first() is not None:
            raise HTTPException(
                status_code=409,
                detail="No se puede eliminar el tipo de equipo porque está usado en registros existentes",
            )
    await create_audit_log(
        db, user_id=current_user.id, action="DELETE",
        entity_type="Equipment", entity_id=equipment.id,
        previous_data={"name": equipment.name, "area_id": equipment.area_id},
    )
    await db.delete(equipment)
