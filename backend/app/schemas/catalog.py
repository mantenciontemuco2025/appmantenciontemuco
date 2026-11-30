from datetime import date, datetime
from decimal import Decimal
from pydantic import BaseModel, Field, field_validator


# Area
class AreaCreate(BaseModel):
    name: str


class AreaUpdate(BaseModel):
    name: str | None = None


class AreaResponse(BaseModel):
    id: int
    name: str
    merged_into_area_id: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AreaBrief(BaseModel):
    id: int
    name: str

    model_config = {"from_attributes": True}


# Plant area (general area that groups sections)
class PlantAreaCreate(BaseModel):
    name: str


class PlantAreaUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class PlantAreaSectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("El nombre de la sección no puede estar vacío")
        return value


class PlantAreaResponse(BaseModel):
    id: int
    name: str
    is_active: bool = True
    merged_into_plant_area_id: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PlantAreaMergeRequest(BaseModel):
    source_plant_area_ids: list[int] = Field(min_length=1, max_length=100)

    @field_validator("source_plant_area_ids")
    @classmethod
    def validate_source_ids(cls, value: list[int]) -> list[int]:
        normalized = list(dict.fromkeys(value))
        if any(item <= 0 for item in normalized):
            raise ValueError("Las áreas seleccionadas no son válidas.")
        return normalized


class PlantAreaMergeResponse(BaseModel):
    canonical_plant_area_id: int
    merged_plant_area_ids: list[int]
    equipment_moved: int
    sections_moved: int
    supervisor_assignments_moved: int


class PlantAreaMergeHistoryResponse(BaseModel):
    id: int
    canonical_plant_area_id: int
    canonical_plant_area_name: str
    source_plant_area_ids: list[int]
    source_plant_area_names: list[str]
    equipment_moved: int
    sections_moved: int
    supervisor_assignments_moved: int
    status: str
    created_at: datetime
    reverted_at: datetime | None = None


class PlantAreaMergeRevertResponse(BaseModel):
    merge_id: int
    status: str


class SectionMergeRequest(BaseModel):
    source_section_ids: list[int] = Field(min_length=1, max_length=100)

    @field_validator("source_section_ids")
    @classmethod
    def validate_source_ids(cls, value: list[int]) -> list[int]:
        normalized = list(dict.fromkeys(value))
        if any(item <= 0 for item in normalized):
            raise ValueError("Las secciones seleccionadas no son válidas.")
        return normalized


class SectionMergeOption(BaseModel):
    id: int
    name: str
    plant_area_id: int | None = None
    plant_area_name: str | None = None
    equipment_count: int = 0


class SectionMergeResponse(BaseModel):
    canonical_section_id: int
    merged_section_ids: list[int]
    equipment_moved: int
    work_orders_moved: int
    maintenance_records_moved: int
    supervisor_assignments_moved: int


class SectionMergeHistoryResponse(BaseModel):
    id: int
    canonical_section_id: int
    canonical_section_name: str
    source_section_ids: list[int]
    source_section_names: list[str]
    equipment_moved: int
    work_orders_moved: int
    maintenance_records_moved: int
    supervisor_assignments_moved: int
    status: str
    created_at: datetime
    reverted_at: datetime | None = None


class SectionMergeRevertResponse(BaseModel):
    merge_id: int
    status: str


class PlantAreaWorkOrderBrief(BaseModel):
    id: int
    ot_number: str
    title: str
    plant_area: str | None = None
    status: str
    execution_date: date | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


# Equipment (tipo de equipo). Belongs to an Area.
class EquipmentCreate(BaseModel):
    name: str
    area_id: int
    plant_area_id: int | None = None
    inventory_code: str | None = Field(default=None, max_length=50)
    category: str | None = Field(default=None, max_length=180)
    location: str | None = Field(default=None, max_length=250)
    operational_status: str | None = Field(default=None, max_length=80)


class EquipmentUpdate(BaseModel):
    name: str | None = None
    area_id: int | None = None
    plant_area_id: int | None = None
    inventory_code: str | None = Field(default=None, max_length=50)
    category: str | None = Field(default=None, max_length=180)
    location: str | None = Field(default=None, max_length=250)
    operational_status: str | None = Field(default=None, max_length=80)


class EquipmentResponse(BaseModel):
    id: int
    name: str
    area_id: int
    plant_area_id: int | None = None
    inventory_code: str | None = None
    category: str | None = None
    location: str | None = None
    operational_status: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class EquipmentCustomAttribute(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    value: str = Field(default="", max_length=5000)

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("El título del atributo no puede quedar vacío")
        return value


class EquipmentInventoryUpdate(BaseModel):
    category: str | None = Field(default=None, max_length=180)
    model: str | None = Field(default=None, max_length=200)
    dimensions: str | None = Field(default=None, max_length=200)
    weight: Decimal | None = Field(default=None, ge=0, le=99999999999)
    unit: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=10000)
    location: str | None = Field(default=None, max_length=250)
    purchase_receipt_date: date | None = None
    purchased_from: str | None = Field(default=None, max_length=250)
    warranty_end: date | None = None
    web1: str | None = Field(default=None, max_length=500)
    initial_value: Decimal | None = Field(default=None, ge=0, le=999999999999)
    impeller_diameter: str | None = Field(default=None, max_length=100)
    flow_rate: str | None = Field(default=None, max_length=100)
    total_manometric_head: str | None = Field(default=None, max_length=100)
    rotation_speed: str | None = Field(default=None, max_length=100)
    npsh: str | None = Field(default=None, max_length=100)
    operational_status: str | None = Field(default=None, max_length=80)
    general_spare_parts: str | None = Field(default=None, max_length=10000)
    observations: str | None = Field(default=None, max_length=10000)
    power_hp: str | None = Field(default=None, max_length=80)
    power_kw: str | None = Field(default=None, max_length=80)
    voltage: str | None = Field(default=None, max_length=80)
    current: str | None = Field(default=None, max_length=80)
    revolutions: str | None = Field(default=None, max_length=80)
    efficiency: str | None = Field(default=None, max_length=80)
    capacity: str | None = Field(default=None, max_length=120)
    custom_attributes: list[EquipmentCustomAttribute] = Field(default_factory=list, max_length=50)

    @field_validator("custom_attributes")
    @classmethod
    def unique_custom_attribute_labels(cls, attributes: list[EquipmentCustomAttribute]):
        labels = [item.label.casefold() for item in attributes]
        if len(labels) != len(set(labels)):
            raise ValueError("Los títulos de los atributos personalizados no se pueden repetir")
        return attributes


class EquipmentMergeRequest(BaseModel):
    source_equipment_ids: list[int] = Field(min_length=1, max_length=100)

    @field_validator("source_equipment_ids")
    @classmethod
    def validate_source_ids(cls, value: list[int]) -> list[int]:
        normalized = list(dict.fromkeys(value))
        if any(item <= 0 for item in normalized):
            raise ValueError("Los equipos seleccionados no son válidos.")
        return normalized


class EquipmentMergeResponse(BaseModel):
    canonical_equipment_id: int
    merged_equipment_ids: list[int]
    work_orders_moved: int
    maintenance_records_moved: int
    preventive_plans_moved: int
    life_sheet_sync_status: str


class EquipmentMergeHistoryResponse(BaseModel):
    id: int
    canonical_equipment_id: int
    canonical_equipment_name: str
    source_equipment_ids: list[int]
    source_equipment_names: list[str]
    work_orders_moved: int
    maintenance_records_moved: int
    preventive_plans_moved: int
    status: str
    life_sheet_sync_status: str
    created_at: datetime
    reverted_at: datetime | None = None


class EquipmentMergeRevertResponse(BaseModel):
    merge_id: int
    status: str
    life_sheet_sync_status: str


class InventoryCatalogNamesUpdate(BaseModel):
    equipment_name: str | None = Field(default=None, min_length=1, max_length=250)
    section_name: str | None = Field(default=None, min_length=1, max_length=200)
    plant_area_name: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("equipment_name", "section_name", "plant_area_name")
    @classmethod
    def clean_catalog_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.split())
        if not value:
            raise ValueError("El nombre no puede quedar vacío")
        return value


class InventoryCatalogNamesResponse(BaseModel):
    id: int
    name: str
    area_id: int | None = None
    plant_area_id: int | None = None
    area_name: str | None = None
    plant_area_name: str | None = None


class EquipmentInventoryResponse(BaseModel):
    id: int
    name: str
    inventory_code: str | None = None
    area_id: int | None = None
    plant_area_id: int | None = None
    area_name: str | None = None
    plant_area_name: str | None = None
    category: str | None = None
    model: str | None = None
    dimensions: str | None = None
    weight: Decimal | None = None
    unit: str | None = None
    description: str | None = None
    location: str | None = None
    purchase_receipt_date: date | None = None
    purchased_from: str | None = None
    warranty_end: date | None = None
    web1: str | None = None
    initial_value: Decimal | None = None
    impeller_diameter: str | None = None
    flow_rate: str | None = None
    total_manometric_head: str | None = None
    rotation_speed: str | None = None
    npsh: str | None = None
    operational_status: str | None = None
    last_maintenance_date: date | None = None
    general_spare_parts: str | None = None
    observations: str | None = None
    power_hp: str | None = None
    power_kw: str | None = None
    voltage: str | None = None
    current: str | None = None
    revolutions: str | None = None
    efficiency: str | None = None
    capacity: str | None = None
    custom_attributes: list[EquipmentCustomAttribute] = Field(default_factory=list)


class EquipmentBrief(BaseModel):
    id: int
    name: str
    plant_area_id: int | None = None
    inventory_code: str | None = None
    category: str | None = None
    location: str | None = None
    operational_status: str | None = None

    model_config = {"from_attributes": True}


# Nested response for the form selectors: Area -> Equipment (direct)
class AreaWithEquipment(BaseModel):
    id: int
    name: str
    plant_area_names: list[str] = Field(default_factory=list)
    equipment: list[EquipmentBrief]

    model_config = {"from_attributes": True}


class PlantAreaBrief(BaseModel):
    id: int
    name: str

    model_config = {"from_attributes": True}


class HierarchyEquipment(BaseModel):
    id: int
    name: str
    plant_area_id: int | None = None
    inventory_code: str | None = None
    category: str | None = None
    location: str | None = None
    operational_status: str | None = None

    model_config = {"from_attributes": True}


class SectionWithEquipment(BaseModel):
    id: int
    name: str
    equipment: list[HierarchyEquipment]

    model_config = {"from_attributes": True}


class PlantAreaWithSections(BaseModel):
    id: int
    name: str
    is_active: bool = True
    sections: list[SectionWithEquipment]

    model_config = {"from_attributes": True}


class InventoryImportItem(BaseModel):
    # These fields intentionally allow empty values so the importer can skip
    # incomplete workbook rows and report them without rejecting the whole file.
    inventory_code: str = Field(default="", max_length=50)
    plant_area: str = Field(default="", max_length=200)
    section: str = Field(default="", max_length=200)
    equipment: str = Field(default="", max_length=200)
    category: str | None = Field(default=None, max_length=180)
    model: str | None = Field(default=None, max_length=200)
    dimensions: str | None = Field(default=None, max_length=200)
    weight: Decimal | None = Field(default=None, ge=0, le=99999999999)
    unit: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=10000)
    location: str | None = Field(default=None, max_length=250)
    purchase_receipt_date: date | None = None
    purchased_from: str | None = Field(default=None, max_length=250)
    warranty_end: date | None = None
    web1: str | None = Field(default=None, max_length=500)
    initial_value: Decimal | None = Field(default=None, ge=0, le=999999999999)
    impeller_diameter: str | None = Field(default=None, max_length=100)
    flow_rate: str | None = Field(default=None, max_length=100)
    total_manometric_head: str | None = Field(default=None, max_length=100)
    rotation_speed: str | None = Field(default=None, max_length=100)
    npsh: str | None = Field(default=None, max_length=100)
    operational_status: str | None = Field(default=None, max_length=80)
    general_spare_parts: str | None = Field(default=None, max_length=10000)
    observations: str | None = Field(default=None, max_length=10000)
    power_hp: str | None = Field(default=None, max_length=80)
    power_kw: str | None = Field(default=None, max_length=80)
    voltage: str | None = Field(default=None, max_length=80)
    current: str | None = Field(default=None, max_length=80)
    revolutions: str | None = Field(default=None, max_length=80)
    efficiency: str | None = Field(default=None, max_length=80)
    capacity: str | None = Field(default=None, max_length=120)


class InventoryImportPayload(BaseModel):
    items: list[InventoryImportItem] = Field(min_length=1, max_length=5000)


class InventoryImportResult(BaseModel):
    received: int
    areas_created: int
    sections_created: int
    links_created: int
    equipment_created: int
    equipment_updated: int
    skipped: int
    errors: list[str]
