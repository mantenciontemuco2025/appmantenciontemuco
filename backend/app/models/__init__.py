from app.models.user import User
from app.models.area import Area
from app.models.plant_area import PlantArea, plant_area_sections
from app.models.equipment import Equipment
from app.models.maintenance import MaintenanceRecord, maintenance_participants
from app.models.work_order import WorkOrder
from app.models.work_order_participants import work_order_participants
from app.models.audit_log import AuditLog
from app.models.monthly_register import GoogleMonthlyRegister
from app.models.notification import Notification
from app.models.sync_job import ExternalSyncJob, SyncJobStatus
from app.models.push_subscription import PushSubscription
from app.models.supervisor_area import (
    supervisor_areas,
    supervisor_plant_areas,
    supervisor_area_section_exclusions,
)
from app.models.worker_column import WorkerColumn
from app.models.work_order_evidence import WorkOrderEvidence
from app.models.material_catalog import MaterialCatalog
from app.models.water_register import (
    WaterDqoSample,
    WaterRegisterBaseline,
    WaterRegisterRecord,
    WaterMeterReading,
)
from app.models.hazardous_waste import HazardousWasteRecord, HazardousWasteSettings
from app.models.preventive import PreventiveAlertSettings, PreventivePlan
from app.models.equipment_merge import EquipmentMergeHistory
from app.models.plant_area_merge import PlantAreaMergeHistory
from app.models.equipment_legacy_life import EquipmentLegacyLifeRecord
from app.models.section_merge import SectionMergeHistory

__all__ = [
    "User",
    "Area",
    "PlantArea",
    "plant_area_sections",
    "Equipment",
    "MaintenanceRecord",
    "maintenance_participants",
    "WorkOrder",
    "work_order_participants",
    "AuditLog",
    "GoogleMonthlyRegister",
    "Notification",
    "ExternalSyncJob",
    "SyncJobStatus",
    "PushSubscription",
    "supervisor_areas",
    "supervisor_plant_areas",
    "supervisor_area_section_exclusions",
    "WorkerColumn",
    "WorkOrderEvidence",
    "MaterialCatalog",
    "WaterRegisterBaseline",
    "WaterRegisterRecord",
    "WaterMeterReading",
    "WaterDqoSample",
    "HazardousWasteRecord",
    "HazardousWasteSettings",
    "PreventivePlan",
    "PreventiveAlertSettings",
    "EquipmentMergeHistory",
    "PlantAreaMergeHistory",
    "EquipmentLegacyLifeRecord",
    "SectionMergeHistory",
]
