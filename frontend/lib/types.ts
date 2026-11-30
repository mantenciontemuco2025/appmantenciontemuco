export type UserRole = "ADMIN" | "SUPERVISOR" | "WORKER";
export type WaterRegisterAccess = "NONE" | "VIEW" | "EDIT";

export type MaintenanceType = "PREVENTIVE" | "CORRECTIVE" | "PREDICTIVE" | "PROYECTO" | "MONTAJE" | "URGENTE";
export type SyncStatus = "PENDING" | "SYNCED" | "FAILED" | "NOT_APPLICABLE";
export type LotoControl =
  | "LOTO_BLOQUEO"
  | "AST"
  | "TARJETA_ROJA"
  | "CHECKLIST_HERRAMIENTAS"
  | "NOT_APPLICABLE";

export interface User {
  id: number;
  full_name: string;
  email: string;
  role: UserRole;
  area_id: number | null;
  area_name: string | null;
  area_ids: number[];
  area_names: string[];
  plant_area_ids?: number[];
  plant_area_names?: string[];
  excluded_section_ids?: number[];
  legacy_section_ids?: number[];
  is_active: boolean;
  can_manage_water_register: boolean;
  water_register_access: WaterRegisterAccess;
  can_manage_equipment_inventory: boolean;
  signature: string | null;
}

export interface WorkerColumn {
  slot: number;
  column_key: string;
  column_letter: string;
  user_id: number | null;
  user_name: string | null;
}

export interface EquipmentNode {
  id: number;
  name: string;
  plant_area_id?: number | null;
  inventory_code?: string | null;
  category?: string | null;
  location?: string | null;
  operational_status?: string | null;
}

// Catalog tree: Area -> Equipment (directly, no sections level)
export interface AreaNode {
  id: number;
  name: string;
  plant_area_names?: string[];
  equipment: EquipmentNode[];
}

// GET /api/catalogs/tree returns a bare array of areas with nested equipment
export type CatalogTreeResponse = AreaNode[];

export interface PlantAreaNode {
  id: number;
  name: string;
  is_active: boolean;
  sections: AreaNode[];
}

export interface PlantAreaOption {
  id: number;
  name: string;
  is_active?: boolean;
}

export interface InventoryImportResult {
  received: number;
  areas_created: number;
  sections_created: number;
  links_created: number;
  equipment_created: number;
  equipment_updated: number;
  skipped: number;
  errors: string[];
}

export interface EquipmentLifeSummary {
  equipment_id: number;
  equipment_name: string;
  section_name: string | null;
  plant_area_name: string | null;
  work_order_count: number;
  legacy_record_count: number;
  life_sheet_file_id: string | null;
  life_sheet_url: string | null;
  life_sheet_sync_status: string;
  life_sheet_sync_error: string | null;
  life_sheet_synced_at: string | null;
}

export interface EquipmentLifeRecord {
  work_order_id: number;
  ot_number: string;
  original_ot_number: string | null;
  event_date: string | null;
  title: string;
  description: string | null;
  performed_by: string | null;
  authorized_by: string | null;
  observations: string | null;
  resources_required: string | null;
  worked_duration: string | null;
  google_ot_url: string | null;
  status: string;
  maintenance_type: string;
}

export interface EquipmentLifeDetail extends EquipmentLifeSummary {
  records: EquipmentLifeRecord[];
  legacy_records: EquipmentLegacyLifeRecord[];
}

export interface EquipmentLegacyLifeRecord {
  id: number;
  event_date: string | null;
  description: string;
  resources_required: string | null;
  performed_by: string | null;
  observations: string | null;
  source_filename: string;
  source_sheet: string;
  source_row: number;
}

export interface PublicEquipmentLifeRecord {
  work_order_id: number;
  ot_number: string;
  event_date: string | null;
  title: string;
  description: string | null;
  performed_by: string | null;
  authorized_by: string | null;
  observations: string | null;
  resources_required: string | null;
  worked_duration: string | null;
  google_ot_url: string | null;
  status: string;
  maintenance_type: string;
}

export interface PublicEquipmentLifeDetail {
  equipment_name: string;
  section_name: string | null;
  plant_area_name: string | null;
  life_sheet_url: string | null;
  records: PublicEquipmentLifeRecord[];
  legacy_records: EquipmentLegacyLifeRecord[];
}

export interface EquipmentLifeWorkOrderView {
  work_order_id: number;
  equipment_id: number;
  ot_number: string;
  google_ot_url: string | null;
  original_ot_number: string | null;
  is_historical: boolean;
  hallazgo_folio: string | null;
  hallazgo_kind: string | null;
  hallazgo_priority: string | null;
  hallazgo_status: string | null;
  hallazgo_review_notes: string | null;
  hallazgo_reviewed_at: string | null;
  hallazgo_reviewed_by_name: string | null;
  event_date: string | null;
  title: string;
  description: string | null;
  request_date: string | null;
  execution_date: string | null;
  scheduled_date: string | null;
  due_date: string | null;
  plant_area_name: string | null;
  section_name: string | null;
  equipment_name: string;
  area_name: string | null;
  requested_by: string | null;
  approved_by: string | null;
  performed_by: string | null;
  responsible_user: string | null;
  participants: string[];
  participant_names: string[];
  observations: string | null;
  completion_notes: string | null;
  resources_required: string | null;
  risks: string | null;
  material_codes: string | null;
  maintenance_type: string;
  estimated_time: string | null;
  loto_status: string | null;
  loto_controls: string[];
  status: string;
  is_planned: boolean;
  submitted_for_review: boolean;
  is_external_work: boolean;
  external_executor_name: string | null;
  external_company: string | null;
  external_quote_number: string | null;
  external_oc_number: string | null;
  external_invoice_number: string | null;
  external_account_number: string | null;
  work_time_mode: string | null;
  work_start_time: string | null;
  work_end_time: string | null;
  worked_duration_minutes: number | null;
  actual_duration_minutes: number | null;
  folio: string | null;
  voucher_number: string | null;
  voucher_date: string | null;
  requested_signature: string | null;
  approved_signature: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  started_at: string | null;
  started_by: string | null;
  completed_at: string | null;
  completed_by: string | null;
  approved_at: string | null;
  approved_by_user: string | null;
  requires_supervisor_validation: boolean;
  supervisor_review_status: string | null;
  supervisor_reviewed_at: string | null;
  supervisor_review_notes: string | null;
  supervisor_validator: string | null;
  cancellation_reason: string | null;
  returned_at: string | null;
  return_reason: string | null;
  evidence: EquipmentLifeEvidence[];
}

export interface EquipmentLifeEvidence {
  id: number;
  filename: string;
  mime_type: string;
  stage: "ISSUE" | "WORK";
  uploaded_by_name: string;
  uploaded_at: string;
}

export interface EquipmentLifeBackfillResult {
  equipment_total: number;
  equipment_with_work_orders: number;
  sheets_synced: number;
  work_orders_synced: number;
  work_orders_without_equipment: number;
  errors: string[];
  equipment_skipped: number;
  work_orders_skipped: number;
}

export interface EquipmentLifeBackfillAccepted {
  status: "started";
  message: string;
}

export interface EquipmentLifeBackfillStatus {
  status: "idle" | "running" | "completed" | "failed";
  started_at: string | null;
  finished_at: string | null;
  equipment_total: number;
  equipment_processed: number;
  equipment_with_work_orders: number;
  sheets_total: number;
  sheets_processed: number;
  work_orders_total: number;
  work_orders_synced: number;
  sheets_synced: number;
  current_equipment: string | null;
  errors_count: number;
  result: EquipmentLifeBackfillResult | null;
  error: string | null;
}

export interface KpiSummary {
  total_ots: number;
  completed_ots: number;
  pending_ots: number;
  in_progress_ots: number;
  cancelled_ots: number;
  planned_ots: number;
  executed_planned_ots: number;
  compliance_percent: number | null;
  compliance_target_percent: number;
  total_hours: number;
  total_person_hours: number;
  external_ots: number;
  external_hours: number;
  external_cost_total: number;
  external_cost_ots: number;
  external_cost_missing_ots: number;
  average_hours_per_ot: number;
  overdue_ots: number;
  stale_pending_ots: number;
}

export interface KpiMaintenanceRow {
  maintenance_type: string;
  total_ots: number;
  completed_ots: number;
  total_hours: number;
}

export interface KpiWorkerRow {
  user_id: number;
  worker_name: string;
  assigned_ots: number;
  completed_ots: number;
  total_hours: number;
  person_hours: number;
}

export interface KpiWorkerDetailRow {
  user_id: number;
  worker_name: string;
  area_name: string;
  maintenance_type: string;
  assigned_ots: number;
  completed_ots: number;
  person_hours: number;
}

export interface KpiExternalWorkRow {
  executor_name: string;
  company: string | null;
  area_name: string;
  maintenance_type: string;
  total_ots: number;
  completed_ots: number;
  total_hours: number;
}

export interface KpiExternalCostRow {
  company: string;
  total_ots: number;
  ots_with_cost: number;
  total_amount: number;
}

export interface KpiAreaTypeRow {
  area_name: string;
  maintenance_type: string;
  total_ots: number;
  completed_ots: number;
  total_hours: number;
}

export interface KpiAreaRow {
  area_name: string;
  total_ots: number;
  completed_ots: number;
  total_hours: number;
  preventive_ots: number;
  corrective_ots: number;
}

export interface KpiSectionRow {
  area_name: string;
  section_name: string;
  total_ots: number;
  completed_ots: number;
  total_hours: number;
  preventive_ots: number;
  corrective_ots: number;
}

export interface KpiMonthRow {
  month: string;
  total_ots: number;
  completed_ots: number;
  planned_ots: number;
  executed_planned_ots: number;
  compliance_percent: number | null;
  total_hours: number;
}

export interface KpiMaterialRow {
  code: string;
  description: string | null;
  family: string | null;
  times_used: number;
}

export interface KpiResponse {
  generated_at: string;
  date_from: string;
  date_to: string;
  summary: KpiSummary;
  by_maintenance_type: KpiMaintenanceRow[];
  by_worker: KpiWorkerRow[];
  by_worker_detail: KpiWorkerDetailRow[];
  by_external_work: KpiExternalWorkRow[];
  by_external_cost: KpiExternalCostRow[];
  by_area: KpiAreaRow[];
  by_area_type: KpiAreaTypeRow[];
  by_section: KpiSectionRow[];
  by_month: KpiMonthRow[];
  by_material: KpiMaterialRow[];
}

export interface Brief {
  id: number;
  name: string;
}

export interface MaintenanceRecord {
  id: number;
  date: string;
  area: Brief;
  section_name: string;       // free text, not a FK
  equipment: Brief;
  description: string;
  maintenance_type: MaintenanceType;
  start_time: string;
  end_time: string;
  duration_minutes: number;
  created_by: { id: number; full_name: string };
  participants: { id: number; full_name: string }[];
  sheet_sync_status: SyncStatus;
  sheet_sync_error: string | null;
  sheet_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MaintenanceListItem {
  id: number;
  date: string;
  area: Brief;
  section_name: string;       // free text
  equipment: Brief;
  maintenance_type: MaintenanceType;
  duration_minutes: number;
  sheet_sync_status: SyncStatus;
  created_at: string;
}

export interface AuditLogEntry {
  id: number;
  user: { id: number; full_name: string };
  action: string;
  entity_type: string;
  entity_id: number | null;
  previous_data: Record<string, unknown> | null;
  new_data: Record<string, unknown> | null;
  created_at: string;
}

// Form draft: section is free text, not an ID selector
export interface MaintenanceDraft {
  date: string;
  area_id: number | null;
  section_name: string;        // free text typed by user
  equipment_id: number | null;
  description: string;
  maintenance_type: MaintenanceType;
  start_time: string;
  end_time: string;
  participant_ids: number[];
}

// ─────────────────────────────────────────────────────────────────────
// Work Order (OT)
// ─────────────────────────────────────────────────────────────────────

export type LotoStatus = "YES" | "NO" | "NOT_APPLICABLE";
export type WorkOrderStatus = "DRAFT" | "PENDING" | "IN_PROGRESS" | "COMPLETED" | "APPROVED" | "CANCELLED";
export type WorkTimeMode = "RANGE" | "MANUAL";
export type SupervisorReviewStatus = "NOT_REQUIRED" | "PENDING" | "CLAIMED" | "APPROVED" | "RETURNED";

export interface WorkOrderRecord {
  id: number;
  ot_number: string;
  is_historical: boolean;
  original_ot_number: string | null;
  is_hallazgo_report: boolean;
  hallazgo_folio: string | null;
  hallazgo_kind: "COMPLETED" | "REQUIRES_ATTENTION" | null;
  hallazgo_priority: "NORMAL" | "URGENT" | "EMERGENCY" | null;
  hallazgo_status: "PENDING_REVIEW" | "RETURNED" | "REJECTED" | "CONVERTED" | "DELETED" | null;
  hallazgo_review_notes: string | null;
  hallazgo_reviewed_at: string | null;
  hallazgo_reviewed_by_user_id: number | null;
  hallazgo_reviewed_by_name: string | null;
  title: string;
  description: string | null;
  area_id: number | null;
  plant_area: string | null;
  area_name: string | null;
  equipment_id: number | null;
  equipment_name: string | null;
  section_name: string | null;
  maintenance_type: MaintenanceType;
  loto_status: LotoStatus;
  loto_controls: LotoControl[];
  folio: string | null;
  estimated_time: string | null;
  request_date: string | null;
  execution_date: string | null;
  resources_required: string | null;
  voucher_number: string | null;
  voucher_date: string | null;
  material_codes: string | null;
  risks: string | null;
  observations: string | null;
  requested_by: string | null;
  approved_by: string | null;
  requested_signature: string | null;
  approved_signature: string | null;
  status: WorkOrderStatus;
  submitted_for_review: boolean;
  requires_supervisor_validation: boolean;
  supervisor_review_status: SupervisorReviewStatus;
  supervisor_validator_user_id: number | null;
  supervisor_validator_name: string | null;
  supervisor_reviewed_at: string | null;
  supervisor_review_notes: string | null;
  // ── Workflow fields ──
  responsible_user_id: number | null;
  responsible_user_name: string | null;
  participant_user_ids: number[];
  is_external_work: boolean;
  external_executor_name: string | null;
  external_company: string | null;
  external_quote_number: string | null;
  external_oc_number: string | null;
  external_invoice_number: string | null;
  external_account_number: string | null;
  external_oc_amount: string | null;
  coordinator_user_id: number | null;
  is_planned: boolean;
  scheduled_date: string | null;
  due_date: string | null;
  started_at: string | null;
  started_by_user_id: number | null;
  started_by_name: string | null;
  completed_at: string | null;
  completed_by_user_id: number | null;
  completed_by_name: string | null;
  work_time_mode: WorkTimeMode | null;
  work_start_time: string | null;
  work_end_time: string | null;
  worked_duration_minutes: number | null;
  actual_duration_minutes: number | null;
  completion_notes: string | null;
  approved_at: string | null;
  approved_by_user_id: number | null;
  approved_by_user_name: string | null;
  cancellation_reason: string | null;
  returned_at: string | null;
  returned_by_user_id: number | null;
  return_reason: string | null;
  // ── Google ──
  google_ot_file_id: string | null;
  google_ot_url: string | null;
  ot_sheet_sync_status: SyncStatus;
  ot_sheet_sync_error: string | null;
  ot_sheet_synced_at: string | null;
  monthly_sheet_sync_status: SyncStatus;
  monthly_sheet_sync_error: string | null;
  monthly_sheet_synced_at: string | null;
  created_by_user_id: number;
  created_by_name: string | null;
  participant_names: string[];
  created_at: string;
  updated_at: string;
}

export interface MaterialCatalogItem {
  id: number;
  code: string;
  description: string;
  family: string;
  active: boolean;
}

// GET /api/work-orders/counter — admin counting panel
export interface WorkOrderCounter {
  current_year: number;
  total_all: number;
  per_year: Record<number, number>;
  per_month: Record<number, number>; // 0 = enero ... 11 = diciembre (año actual)
  next_ot_number: string;
  status_counts: Record<string, number>;
  overdue_count: number;
}

export interface WorkOrderListItem {
  id: number;
  ot_number: string;
  google_ot_url?: string | null;
  is_historical?: boolean;
  original_ot_number?: string | null;
  classification_pending?: boolean;
  classification_status?: "WITHOUT_AREA" | "WITHOUT_SECTION" | "WITHOUT_EQUIPMENT" | "COMPLETE";
  is_hallazgo_report?: boolean;
  hallazgo_folio?: string | null;
  hallazgo_kind?: "COMPLETED" | "REQUIRES_ATTENTION" | null;
  hallazgo_priority?: "NORMAL" | "URGENT" | "EMERGENCY" | null;
  hallazgo_status?: "PENDING_REVIEW" | "RETURNED" | "REJECTED" | "CONVERTED" | "DELETED" | null;
  title: string;
  area_name: string | null;
  plant_area?: string | null;
  equipment_name: string | null;
  section_name: string | null;
  maintenance_type: MaintenanceType;
  loto_status: LotoStatus;
  status: WorkOrderStatus;
  submitted_for_review: boolean;
  requires_supervisor_validation: boolean;
  supervisor_review_status: SupervisorReviewStatus;
  supervisor_validator_user_id: number | null;
  execution_date: string | null;
  request_date: string | null;
  ot_sheet_sync_status: SyncStatus;
  monthly_sheet_sync_status: SyncStatus;
  created_at: string;
  responsible_user_id: number | null;
  responsible_user_name: string | null;
  is_external_work: boolean;
  external_executor_name: string | null;
  external_company: string | null;
  external_quote_number: string | null;
  external_oc_number: string | null;
  external_invoice_number: string | null;
  external_account_number: string | null;
  external_oc_amount: string | null;
  coordinator_user_id: number | null;
  is_planned: boolean;
  scheduled_date: string | null;
  due_date: string | null;
}

export interface WorkOrderDraft {
  title: string;
  description: string;
  area_id: number | null;
  equipment_id: number | null;
  section_name: string;
  maintenance_type: MaintenanceType;
  loto_status: LotoStatus;
  folio: string;
  estimated_time: string;
  request_date: string;
  execution_date: string;
  resources_required: string;
  voucher_number: string;
  voucher_date: string;
  material_codes: string;
  risks: string;
  observations: string;
  requested_by: string;
  approved_by: string;
  participant_names: string[];
}

// ─────────────────────────────────────────────────────────────────────
// Notifications
// ─────────────────────────────────────────────────────────────────────

export type NotificationType =
  | "OT_EMITIDA"
  | "OT_ASIGNADA"
  | "OT_COMPLETADA"
  | "OT_APROBADA"
  | "OT_DEVUELTA"
  | "OT_VALIDACION_SUPERVISOR"
  | "OT_VALIDADA_SUPERVISOR"
  | "OT_DEVUELTA_SUPERVISOR"
  | "OT_REASIGNADA"
  | "PREVENTIVO_PROXIMO"
  | "PREVENTIVO_VENCIDO";

export interface AppNotification {
  id: number;
  type: NotificationType;
  message: string;
  link: string | null;
  is_read: boolean;
  created_at: string;
}
