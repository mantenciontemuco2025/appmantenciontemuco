"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Camera, Check, ImagePlus, Loader2, Plus, QrCode, Save, Send, Trash2, X } from "lucide-react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { PlantAreaNode, WorkOrderRecord } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { Card, CardContent } from "@/components/ui/card";
import { VoiceDictation } from "@/components/maintenance/voice-dictation";
import { MaterialCodePicker } from "@/components/orders/material-code-picker";
import { todayDateInputValue } from "@/lib/utils";
import { MAX_EVIDENCE_PHOTOS_PER_USER } from "@/lib/evidence";
import { prepareEvidencePhoto } from "@/lib/prepare-evidence-photo";
import { EquipmentQrScanner } from "@/components/orders/equipment-qr-scanner";

interface WorkerOption {
  id: number;
  full_name: string;
}

interface Form {
  scheduled_date: string;
  execution_date: string;
  request_date: string;   // Fecha de solicitud — la coloca el admin al solicitar
  plant_area: string;
  area_id: number | null;
  equipment_id: number | null;
  description: string;
  responsible_user_id: number | null;
  participant_ids: number[];
  is_external_work: boolean;
  external_executor_name: string;
  external_company: string;
  maintenance_type: string;
  loto_controls: string[];
  folio: string;
  voucher_number: string;
  voucher_date: string;
  material_codes: string;
  estimated_time: string;
  external_quote_number: string;
  external_oc_number: string;
  external_invoice_number: string;
  external_account_number: string;
  external_oc_amount: string;
  risks: string;
  observations: string;
}

interface PendingEvidence {
  id: string;
  file: File;
  previewUrl: string;
}

function emptyForm(): Form {
  return {
    scheduled_date: "",
    request_date: todayDateInputValue(),
    execution_date: "",
    plant_area: "",
    area_id: null,
    equipment_id: null,
    description: "",
    responsible_user_id: null,
    participant_ids: [],
    is_external_work: false,
    external_executor_name: "",
    external_company: "",
    maintenance_type: "PREVENTIVE",
    loto_controls: ["NOT_APPLICABLE"],
    folio: "",
    voucher_number: "",
    voucher_date: "",
    material_codes: "",
    estimated_time: "",
    external_quote_number: "",
    external_oc_number: "",
    external_invoice_number: "",
    external_account_number: "",
    external_oc_amount: "",
    risks: "",
    observations: "",
  };
}

export function OrderWizard() {
  const router = useRouter();
  const { user } = useAuth();
  const [loadingCatalog, setLoadingCatalog] = useState(true);
  const [submitting, setSubmitting] = useState<"draft" | "emit" | null>(null);
  const [error, setError] = useState("");
  const [qrScannerOpen, setQrScannerOpen] = useState(false);
  const [draftReady, setDraftReady] = useState(false);
  const [draftRestored, setDraftRestored] = useState(false);
  const [savedAt, setSavedAt] = useState<Date | null>(null);
  const [showNewEquipment, setShowNewEquipment] = useState(false);
  const [newEquipmentName, setNewEquipmentName] = useState("");
  const [creatingEquipment, setCreatingEquipment] = useState(false);
  const [equipmentError, setEquipmentError] = useState("");

  const [plantAreas, setPlantAreas] = useState<PlantAreaNode[]>([]);
  const [workers, setWorkers] = useState<WorkerOption[]>([]);

  const [form, setForm] = useState<Form>(() => emptyForm());
  const [pendingEvidence, setPendingEvidence] = useState<PendingEvidence[]>([]);
  const pendingEvidenceRef = useRef<PendingEvidence[]>([]);
  const [evidenceMessage, setEvidenceMessage] = useState("");
  const [preparingEvidence, setPreparingEvidence] = useState(false);
  const [createdOrderId, setCreatedOrderId] = useState<number | null>(null);

  const draftKey = user ? `mantencion:order-draft:${user.id}` : null;

  useEffect(() => {
    if (!draftKey) return;
    setDraftReady(false);
    try {
      const raw = window.localStorage.getItem(draftKey);
      if (raw) {
        const parsed = JSON.parse(raw) as Partial<Form>;
        setForm((current) => ({ ...current, ...parsed }));
        setDraftRestored(true);
      } else {
        setDraftRestored(false);
      }
    } catch {
      setDraftRestored(false);
    } finally {
      setDraftReady(true);
    }
  }, [draftKey]);

  useEffect(() => {
    if (!draftKey || !draftReady) return;
    const timer = window.setTimeout(() => {
      try {
        window.localStorage.setItem(draftKey, JSON.stringify(form));
        setSavedAt(new Date());
      } catch {
        // El formulario sigue funcionando aunque el navegador no permita almacenamiento.
      }
    }, 500);
    return () => window.clearTimeout(timer);
  }, [draftKey, draftReady, form]);

  useEffect(() => {
    return () => {
      pendingEvidenceRef.current.forEach((item) => URL.revokeObjectURL(item.previewUrl));
    };
  }, []);

  function discardLocalDraft() {
    if (draftKey) window.localStorage.removeItem(draftKey);
    setForm(emptyForm());
    setDraftRestored(false);
    setSavedAt(null);
  }

  useEffect(() => {
    async function load() {
      try {
        const [hierarchy, users] = await Promise.all([
          api.getCached<PlantAreaNode[]>("/api/catalogs/hierarchy", 5 * 60 * 1000),
          api.getCached<WorkerOption[]>("/api/users/workers", 60 * 1000),
        ]);
        const supervisorAreaIds =
          user?.role === "SUPERVISOR"
            ? (user.area_ids?.length ? user.area_ids : user.area_id ? [user.area_id] : [])
            : [];
        const supervisorPlantAreaIds = user?.role === "SUPERVISOR" ? (user.plant_area_ids || []) : [];
        const visiblePlantAreas =
          user?.role === "SUPERVISOR"
            ? hierarchy
                .filter((plantArea) => supervisorPlantAreaIds.includes(plantArea.id))
                .map((plantArea) => ({
                  ...plantArea,
                  sections: plantArea.sections.filter((section) => supervisorAreaIds.includes(section.id)),
                }))
                .filter((plantArea) => plantArea.sections.length > 0)
            : hierarchy;
        setPlantAreas(visiblePlantAreas);
        const currentPlantAreaExists = visiblePlantAreas.some((area) => area.name === form.plant_area);
        if (!currentPlantAreaExists && visiblePlantAreas.length) {
          const defaultPlantArea = visiblePlantAreas[0];
          setForm((current) => ({
            ...current,
            plant_area: defaultPlantArea.name,
            area_id: defaultPlantArea.sections[0]?.id ?? null,
            equipment_id: null,
          }));
        } else if (user?.role === "SUPERVISOR" && supervisorAreaIds.length) {
          const currentPlantArea = visiblePlantAreas.find((area) => area.name === form.plant_area);
          setForm((current) => ({
            ...current,
            area_id: currentPlantArea?.sections.some((section) => section.id === current.area_id)
              ? current.area_id
              : currentPlantArea?.sections[0]?.id ?? null,
            equipment_id: null,
          }));
        }
        setWorkers(users);
      } catch {
        setWorkers([]);
      } finally {
        setLoadingCatalog(false);
      }
    }
    load();
  }, [user]);

  const selectedPlantArea = plantAreas.find((area) => area.name === form.plant_area) || null;
  const availableSections = selectedPlantArea?.sections || [];
  const selectedSection = availableSections.find((a) => a.id === form.area_id) || null;
  const filteredEquipment = selectedSection?.equipment || [];
  const plantAreaOptions = plantAreas.map((area) => ({ value: area.name, label: area.name }));
  const equipmentSearchOptions = plantAreas.flatMap((plantArea) =>
    plantArea.sections.flatMap((section) =>
      section.equipment.map((equipment) => ({
        value: String(equipment.id),
        label: `${equipment.name}${equipment.inventory_code ? ` — ID ${equipment.inventory_code}` : ""} · ${plantArea.name} → ${section.name}`,
      })),
    ),
  );
  const supervisorAreaIds =
    user?.role === "SUPERVISOR"
      ? (user.area_ids?.length ? user.area_ids : user.area_id ? [user.area_id] : [])
      : [];
  const supervisorWithoutArea = user?.role === "SUPERVISOR" && (
    supervisorAreaIds.length === 0 || !plantAreas.some((plantArea) => plantArea.sections.length > 0)
  );
  const isSupervisor = user?.role === "SUPERVISOR";
  const isExternalWork = form.is_external_work;
  const canCreateEquipment = user?.role === "ADMIN" || isSupervisor;

  function applyScannedEquipment(scannedEquipmentId: number) {
    const match = plantAreas.flatMap((plantArea) =>
      plantArea.sections.flatMap((section) =>
        section.equipment
          .filter((equipment) => equipment.id === scannedEquipmentId)
          .map((equipment) => ({ plantArea, section, equipment })),
      ),
    )[0];
    if (!match) {
      setError("No se encontró ese equipo en el catálogo disponible para crear esta OT.");
      return;
    }
    setForm((current) => ({
      ...current,
      plant_area: match.plantArea.name,
      area_id: match.section.id,
      equipment_id: match.equipment.id,
    }));
    setShowNewEquipment(false);
    setEquipmentError("");
    setError("");
  }

  function set<K extends keyof Form>(key: K, value: Form[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  function removePendingEvidence(id: string) {
    const item = pendingEvidenceRef.current.find((current) => current.id === id);
    if (item) URL.revokeObjectURL(item.previewUrl);
    const next = pendingEvidenceRef.current.filter((current) => current.id !== id);
    pendingEvidenceRef.current = next;
    setPendingEvidence(next);
  }

  async function handlePendingEvidenceFiles(files: FileList | null, input: HTMLInputElement) {
    if (!files?.length) return;

    const selectedFiles = Array.from(files);
    const available = Math.max(0, MAX_EVIDENCE_PHOTOS_PER_USER - pendingEvidenceRef.current.length);
    const selected = selectedFiles.slice(0, available);
    const messages: string[] = [];

    if (selected.length < selectedFiles.length) {
      messages.push(`Puedes adjuntar hasta ${MAX_EVIDENCE_PHOTOS_PER_USER} fotos de emisión por OT.`);
    }

    setPreparingEvidence(true);
    setEvidenceMessage("Preparando fotos para subir…");
    try {
      for (const file of selected) {
        try {
          const prepared = await prepareEvidencePhoto(file);
          const addition = {
            id: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
            file: prepared,
            previewUrl: URL.createObjectURL(prepared),
          };
          const next = [...pendingEvidenceRef.current, addition];
          pendingEvidenceRef.current = next;
          setPendingEvidence(next);
        } catch (error) {
          messages.push(error instanceof Error ? `${file.name}: ${error.message}` : `${file.name}: no se pudo preparar.`);
        }
      }
      setEvidenceMessage(messages.join(" ") || `${selected.length} foto(s) listas. Se comprimen antes de subir.`);
    } finally {
      setPreparingEvidence(false);
      input.value = "";
    }
  }

  async function uploadPendingEvidence(woId: number) {
    const photos = [...pendingEvidenceRef.current];
    let failed = 0;

    for (const photo of photos) {
      if (!pendingEvidenceRef.current.some((current) => current.id === photo.id)) continue;
      const evidenceForm = new FormData();
      evidenceForm.append("file", photo.file);
      evidenceForm.append("stage", "ISSUE");
      try {
        await api.upload(
          `/api/work-orders/${woId}/evidence`,
          evidenceForm,
          120000,
        );
        removePendingEvidence(photo.id);
      } catch {
        failed += 1;
      }
    }
    return failed;
  }

  function toggleParticipant(id: number) {
    setForm((f) => ({
      ...f,
      participant_ids: f.participant_ids.includes(id)
        ? f.participant_ids.filter((pid) => pid !== id)
        : [...f.participant_ids, id],
    }));
  }

  function toggleExternalLoto(control: string) {
    setForm((current) => {
      if (control === "NOT_APPLICABLE") {
        return { ...current, loto_controls: ["NOT_APPLICABLE"] };
      }
      const next = current.loto_controls.filter((item) => item !== "NOT_APPLICABLE");
      const updated = next.includes(control)
        ? next.filter((item) => item !== control)
        : [...next, control];
      return { ...current, loto_controls: updated.length ? updated : ["NOT_APPLICABLE"] };
    });
  }

  async function createEquipment() {
    const name = newEquipmentName.trim();
    if (!name || !form.area_id || creatingEquipment) return;
    setCreatingEquipment(true);
    setEquipmentError("");
    try {
      if (!selectedPlantArea) throw new Error("Selecciona un área general vinculada.");
      const created = await api.post<{ id: number; name: string; area_id: number }>(
        "/api/catalogs/equipment",
        { name, area_id: form.area_id, plant_area_id: selectedPlantArea.id }
      );
      api.invalidateCache("/api/catalogs/hierarchy");
      const refreshed = await api.get<PlantAreaNode[]>("/api/catalogs/hierarchy");
      setPlantAreas(refreshed);
      set("equipment_id", created.id);
      setNewEquipmentName("");
      setShowNewEquipment(false);
    } catch (err) {
      setEquipmentError(err instanceof Error ? err.message : "No se pudo guardar el equipo.");
    } finally {
      setCreatingEquipment(false);
    }
  }

  const formValid =
    !!form.request_date &&
    !!form.plant_area &&
    !!form.area_id &&
    !!form.equipment_id &&
    !!form.description.trim() &&
    (isExternalWork
      ? !!form.external_executor_name.trim()
      : isSupervisor || form.responsible_user_id !== null);

  function buildPayload(emit: boolean) {
    return {
      title: (form.description || "").slice(0, 300),
      description: form.description || "",
      plant_area: form.plant_area,
      area_id: form.area_id,
      equipment_id: form.equipment_id,
      maintenance_type: isExternalWork ? form.maintenance_type : "PREVENTIVE",
      loto_status: "NOT_APPLICABLE",
      loto_controls: isExternalWork ? form.loto_controls : ["NOT_APPLICABLE"],
      request_date: form.request_date || null,
      execution_date: isExternalWork ? (form.execution_date || null) : null,
      folio: isExternalWork ? (form.folio.trim() || null) : null,
      voucher_number: isExternalWork ? (form.voucher_number.trim() || null) : null,
      voucher_date: isExternalWork ? (form.voucher_date || null) : null,
      material_codes: isExternalWork ? (form.material_codes.trim() || null) : null,
      estimated_time: isExternalWork ? (form.estimated_time.trim() || null) : null,
      risks: isExternalWork ? (form.risks.trim() || null) : null,
      observations: isExternalWork ? (form.observations.trim() || null) : null,
      is_planned: true,
      scheduled_date: form.scheduled_date || form.request_date || null,
      responsible_user_id: isSupervisor || isExternalWork ? null : form.responsible_user_id,
      participant_user_ids: isSupervisor || isExternalWork ? [] : form.participant_ids,
      is_external_work: isExternalWork,
      external_executor_name: isExternalWork ? form.external_executor_name.trim() : null,
      external_company: isExternalWork ? (form.external_company.trim() || null) : null,
      external_quote_number: isExternalWork ? (form.external_quote_number.trim() || null) : null,
      external_oc_number: isExternalWork ? (form.external_oc_number.trim() || null) : null,
      external_invoice_number: isExternalWork ? (form.external_invoice_number.trim() || null) : null,
      external_account_number: isExternalWork ? (form.external_account_number.trim() || null) : null,
      external_oc_amount: isExternalWork ? (form.external_oc_amount.trim() || null) : null,
      emit,
    };
  }

  async function submit(mode: "draft" | "emit") {
    if (!formValid) return;
    setSubmitting(mode);
    setError("");
    try {
      const created = await api.post<WorkOrderRecord>("/api/work-orders", buildPayload(mode === "emit"));
      if (draftKey) window.localStorage.removeItem(draftKey);
      if (pendingEvidenceRef.current.length) {
        const failed = await uploadPendingEvidence(created.id);
        if (failed) {
          setCreatedOrderId(created.id);
          setError(`La OT ${created.ot_number} fue creada, pero ${failed} foto(s) no se pudieron subir. Puedes reintentarlo ahora o desde la OT.`);
          return;
        }
      }
      router.push("/ordenes");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error al registrar la orden de trabajo");
    } finally {
      setSubmitting(null);
    }
  }

  async function retryPendingEvidence() {
    if (!createdOrderId || !pendingEvidenceRef.current.length) return;
    setSubmitting("emit");
    setError("");
    const failed = await uploadPendingEvidence(createdOrderId);
    setSubmitting(null);
    if (failed) {
      setError(`La OT ya está creada, pero ${failed} foto(s) siguen pendientes. Puedes reintentarlo nuevamente.`);
      return;
    }
    router.push("/ordenes");
  }

  if (loadingCatalog) {
    return (
      <div className="flex items-center justify-center py-20">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    );
  }

  return (
    <Card>
      <CardContent className="p-4 space-y-4">
        {/* Fecha de solicitud */}
        <div>
          <label className="text-sm font-medium block mb-1.5">Fecha de solicitud *</label>
          <p className="text-xs text-muted-foreground mb-2">
            Fecha en que se solicita la OT y se incluye en el documento.
          </p>
          <Input
            type="date"
            value={form.request_date || ""}
            onChange={(e) => set("request_date", e.target.value)}
          />
        </div>

        <div className="rounded-lg border border-indigo-200 bg-indigo-50/60 p-3">
          <span className="block text-sm font-semibold text-indigo-950">OT planificada</span>
          <span className="mt-0.5 block text-xs text-indigo-900/80">
            Todas las OTs se consideran planificadas y aparecerán en los KPI de cumplimiento.
          </span>
          <div className="mt-3 border-t border-indigo-200 pt-3">
            <label className="mb-1.5 block text-sm font-medium text-indigo-950">Fecha programada</label>
            <Input
              type="date"
              value={form.scheduled_date}
              onChange={(event) => set("scheduled_date", event.target.value)}
              className="bg-white"
            />
            <p className="mt-1 text-xs text-indigo-900/80">
              Si la dejas vacía, se usará la fecha de solicitud.
            </p>
          </div>
        </div>

        {/* Área general, sección y equipo: el catálogo de sección determina equipos. */}
        <div>
          <h3 className="text-sm font-semibold mb-2">Ubicación del trabajo *</h3>
          <div className="grid grid-cols-1 gap-3">
            <SearchableSelect
              label="Buscar equipo por nombre o código"
              options={equipmentSearchOptions}
              value={form.equipment_id ? String(form.equipment_id) : ""}
              placeholder="Escribe el equipo o su código..."
              searchPlaceholder="Buscar equipo, código, área o sección..."
              emptyMessage="No hay equipos autorizados que coincidan con la búsqueda."
              disabled={supervisorWithoutArea}
              onValueChange={(value) => {
                const equipmentId = Number(value);
                const match = plantAreas.flatMap((plantArea) =>
                  plantArea.sections.flatMap((section) =>
                    section.equipment
                      .filter((equipment) => equipment.id === equipmentId)
                      .map((equipment) => ({ plantArea, section, equipment })),
                  ),
                )[0];
                if (!match) return;
                setForm((current) => ({
                  ...current,
                  plant_area: match.plantArea.name,
                  area_id: match.section.id,
                  equipment_id: match.equipment.id,
                }));
                setShowNewEquipment(false);
                setEquipmentError("");
              }}
            />
            {user?.role === "ADMIN" && (
              <div className="-mt-1">
                <Button type="button" variant="outline" size="sm" onClick={() => setQrScannerOpen(true)}>
                  <QrCode className="mr-1.5 h-4 w-4" />Escanear QR del equipo
                </Button>
                <p className="mt-1 text-xs text-muted-foreground">El QR completa área, sección y equipo. Revisa el resto de la OT antes de emitirla.</p>
              </div>
            )}
            <Select
              label="Área"
              options={plantAreaOptions}
              value={form.plant_area}
              onChange={(e) => {
                const selected = plantAreas.find((area) => area.name === e.target.value);
                setForm((current) => ({
                  ...current,
                  plant_area: e.target.value,
                  area_id: selected?.sections[0]?.id ?? null,
                  equipment_id: null,
                }));
              }}
            />
            <SearchableSelect
              label="Sección"
              options={availableSections.map((a) => ({ value: String(a.id), label: a.name }))}
              value={form.area_id ? String(form.area_id) : ""}
              placeholder="Buscar sección..."
              disabled={supervisorWithoutArea}
              onValueChange={(value) => {
                const id = value ? Number(value) : null;
                setForm((f) => ({ ...f, area_id: id, equipment_id: null }));
                setShowNewEquipment(false);
                setEquipmentError("");
              }}
            />
            <SearchableSelect
              label="Equipo"
              options={filteredEquipment.map((eq) => ({
                value: String(eq.id),
                label: eq.inventory_code ? `${eq.name} — ID ${eq.inventory_code}` : eq.name,
              }))}
              value={form.equipment_id ? String(form.equipment_id) : ""}
              placeholder={form.area_id ? "Buscar equipo..." : "Primero selecciona una sección"}
              emptyMessage="No hay equipos que coincidan con la búsqueda."
              disabled={!form.area_id}
              onValueChange={(value) => set("equipment_id", value ? Number(value) : null)}
            />
            {form.area_id && canCreateEquipment && (
              <div className="-mt-1">
                {!showNewEquipment ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      setEquipmentError("");
                      setShowNewEquipment(true);
                    }}
                  >
                    <Plus className="mr-1.5 h-4 w-4" /> No aparece el equipo: agregarlo
                  </Button>
                ) : (
                  <div className="space-y-2 rounded-lg border bg-muted/30 p-3">
                    <label className="block text-sm font-medium" htmlFor="new-equipment-name">
                      Nuevo equipo para {selectedSection?.name}
                    </label>
                    <div className="flex flex-col gap-2 sm:flex-row">
                      <Input
                        id="new-equipment-name"
                        autoFocus
                        maxLength={200}
                        value={newEquipmentName}
                        onChange={(event) => setNewEquipmentName(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") {
                            event.preventDefault();
                            void createEquipment();
                          }
                        }}
                        placeholder="Nombre del equipo"
                        disabled={creatingEquipment}
                      />
                      <div className="flex gap-2">
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => void createEquipment()}
                          disabled={!newEquipmentName.trim() || creatingEquipment}
                        >
                          {creatingEquipment ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />}
                          Guardar
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() => {
                            setShowNewEquipment(false);
                            setNewEquipmentName("");
                            setEquipmentError("");
                          }}
                          disabled={creatingEquipment}
                        >
                          <X className="mr-1 h-4 w-4" /> Cancelar
                        </Button>
                      </div>
                    </div>
                    {equipmentError && <p role="alert" className="text-sm text-destructive">{equipmentError}</p>}
                    <p className="text-xs text-muted-foreground">Se guardará en el catálogo de la sección y quedará seleccionado en esta OT.</p>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Descripción del trabajo */}
        <div>
          <label className="text-sm font-medium block mb-1.5">Descripción del trabajo *</label>
          <textarea
            className="min-h-[100px] w-full rounded-md border border-input bg-background px-3 py-2 text-base focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            placeholder="Ej: Cambiar sello de la bomba y lubricar rodamientos..."
            value={form.description || ""}
            onChange={(e) => set("description", e.target.value)}
          />
        </div>
        {supervisorWithoutArea && (
          <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            Tu usuario supervisor aún no tiene secciones asignadas. Solicita al administrador configurarlas antes de emitir una OT.
          </p>
        )}
        <VoiceDictation
          onTranscript={(text) =>
            setForm((current) => ({
              ...current,
              description: current.description
                ? `${current.description} ${text}`
                : text,
            }))
          }
        />
        <div className="flex items-center justify-between gap-3 rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
          <span>
            {draftRestored
              ? "Borrador local restaurado."
              : savedAt
                ? `Guardado automáticamente a las ${savedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.`
                : "Tus avances se guardan automáticamente en este navegador."}
          </span>
          {draftRestored && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-xs"
              onClick={discardLocalDraft}
            >
              <Trash2 className="mr-1 h-3.5 w-3.5" />
              Descartar
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          Podrá revisar y editar el texto antes de guardar.
        </p>

        {/* Solicitado por (firma) — automático: quien emite la OT */}
        <div>
          <label className="text-sm font-medium block mb-1.5">Solicitado por</label>
          <div className="flex items-center gap-2 rounded-lg border bg-muted/40 px-3 py-2">
            <span className="text-sm">{user?.full_name || "—"}</span>
            <span className="ml-auto text-xs text-muted-foreground">Automático</span>
          </div>
          <p className="text-xs text-muted-foreground mt-1">
            {isSupervisor
              ? "Se registra con tu nombre; el administrador agregará la firma al aceptar la OT."
              : "Se registra automáticamente con tu nombre y tu firma al emitir la OT."}
          </p>
        </div>

        {/* La asignación la realiza el administrador después de revisar la OT. */}
        {!isSupervisor && (
        <div className="rounded-lg border p-3">
          <label className="flex cursor-pointer items-start gap-3">
            <input
              type="checkbox"
              checked={form.is_external_work}
              onChange={(event) => set("is_external_work", event.target.checked)}
              className="mt-1 h-4 w-4 rounded border-input"
            />
            <span>
              <span className="block text-sm font-medium">Trabajo realizado por externo</span>
              <span className="mt-0.5 block text-xs text-muted-foreground">
                La persona externa no necesita una cuenta en la aplicación.
              </span>
            </span>
          </label>
          {form.is_external_work && (
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-sm font-medium" htmlFor="external-executor-name">
                  Nombre de quien hará el trabajo *
                </label>
                <Input
                  id="external-executor-name"
                  maxLength={200}
                  autoComplete="name"
                  value={form.external_executor_name}
                  onChange={(event) => set("external_executor_name", event.target.value)}
                  placeholder="Nombre y apellido"
                />
              </div>
              <div>
                <label className="mb-1 block text-sm font-medium" htmlFor="external-company">
                  Empresa (opcional)
                </label>
                <Input
                  id="external-company"
                  maxLength={200}
                  autoComplete="organization"
                  value={form.external_company}
                  onChange={(event) => set("external_company", event.target.value)}
                  placeholder="Empresa contratista"
                />
              </div>
              <p className="text-xs text-muted-foreground sm:col-span-2">
                El administrador quedará a cargo de iniciar, verificar y cerrar la OT. Las horas se atribuirán al trabajo externo, no a sus horas personales.
              </p>
            </div>
          )}
        </div>
        )}

        {isExternalWork && user?.role === "ADMIN" && (
          <div className="space-y-4 rounded-lg border border-cyan-200 bg-cyan-50/40 p-4">
            <div>
              <h3 className="text-sm font-semibold text-cyan-950">Datos de la OT externa</h3>
              <p className="mt-1 text-xs text-cyan-900/80">
                Estos datos se guardarán en la plantilla especial para trabajos externos.
              </p>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <Select
                label="Tipo de mantenimiento"
                options={[
                  { value: "PREVENTIVE", label: "Preventivo" },
                  { value: "CORRECTIVE", label: "Correctivo" },
                  { value: "PREDICTIVE", label: "Predictivo" },
                  { value: "PROYECTO", label: "Proyecto" },
                  { value: "URGENTE", label: "Urgente" },
                ]}
                value={form.maintenance_type}
                onChange={(event) => set("maintenance_type", event.target.value)}
              />
              <div>
                <label className="mb-1.5 block text-sm font-medium">Folio</label>
                <Input value={form.folio} maxLength={50} onChange={(event) => set("folio", event.target.value)} placeholder="Folio" />
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-medium">Fecha de ejecución</label>
                <Input type="date" value={form.execution_date} onChange={(event) => set("execution_date", event.target.value)} />
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-medium">Tiempo estimado</label>
                <Input value={form.estimated_time} maxLength={20} onChange={(event) => set("estimated_time", event.target.value)} placeholder="Ej: 2 horas 30 minutos" />
              </div>
            </div>

            <div>
              <span className="mb-2 block text-sm font-medium">LOTO / Bloqueo / AST</span>
              <div className="grid gap-2 sm:grid-cols-2">
                {[
                  ["LOTO_BLOQUEO", "LOTO / Bloqueo"],
                  ["AST", "AST"],
                  ["TARJETA_ROJA", "Tarjeta roja"],
                  ["CHECKLIST_HERRAMIENTAS", "Checklist herramientas"],
                  ["NOT_APPLICABLE", "No aplica"],
                ].map(([value, label]) => (
                  <label key={value} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={form.loto_controls.includes(value)}
                      onChange={() => toggleExternalLoto(value)}
                      className="h-4 w-4 rounded border-input"
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {[
                ["external_quote_number", "N° cotización", "Número de cotización"],
                ["external_oc_number", "N° OC", "Orden de compra"],
                ["external_invoice_number", "N° factura", "Número de factura"],
                ["external_account_number", "N° cuenta", "Cuenta"],
                ["external_oc_amount", "Monto OC", "Monto"],
                ["voucher_number", "N° de vale", "Vale"],
                ["material_codes", "Códigos de materiales", "Código 1-Código 2"],
              ].map(([key, label, placeholder]) => (
                <div key={key}>
                  {key === "material_codes" ? (
                    <MaterialCodePicker
                      value={form.material_codes}
                      onChange={(value) => set("material_codes", value)}
                    />
                  ) : (
                    <>
                      <label className="mb-1.5 block text-sm font-medium">{label}</label>
                      <Input
                        value={form[key as keyof Form] as string}
                        maxLength={80}
                        onChange={(event) => set(key as keyof Form, event.target.value as never)}
                        placeholder={placeholder}
                      />
                    </>
                  )}
                </div>
            ))}
            <div>
              <label className="mb-1.5 block text-sm font-medium">Fecha de vale</label>
              <Input type="date" value={form.voucher_date} onChange={(event) => set("voucher_date", event.target.value)} />
            </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-sm font-medium">Riesgos e identificación de peligros</label>
                <textarea
                  className="min-h-[90px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  value={form.risks}
                  onChange={(event) => set("risks", event.target.value)}
                  placeholder="Riesgos identificados..."
                />
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-medium">Observaciones</label>
                <textarea
                  className="min-h-[90px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  value={form.observations}
                  onChange={(event) => set("observations", event.target.value)}
                  placeholder="Observaciones administrativas..."
                />
              </div>
            </div>
          </div>
        )}

        {isSupervisor || isExternalWork ? (
          <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900">
            <p className="font-medium">
              {isExternalWork ? "El administrador coordinará el trabajo externo" : "La asignación la realizará el administrador"}
            </p>
            <p className="mt-1 text-xs text-blue-800">
              {isExternalWork
                ? isSupervisor
                  ? "Envía la solicitud y, al aceptarla, el administrador verá la OT en sus órdenes para supervisar y cerrar el trabajo."
                  : "La OT quedará en tus órdenes. Iníciala, registra las horas reales del contratista y ciérrala después de verificar el trabajo."
                : "Envía la solicitud con la información del trabajo. El administrador la revisará, elegirá al responsable y agregará los participantes antes de emitirla."}
            </p>
          </div>
        ) : (
        <>
        {/* Responsable principal */}
        <div>
          <p className="text-sm font-medium mb-1.5">Responsable principal *</p>
          <p className="text-xs text-muted-foreground mb-2">
            El trabajador que completará el resto de la OT y la ejecutará.
          </p>
          {workers.length === 0 && (
            <p className="text-sm text-destructive">No se pudieron cargar los trabajadores.</p>
          )}
          <Select
            label=""
            options={workers.map((w) => ({ value: String(w.id), label: w.full_name }))}
            value={form.responsible_user_id ? String(form.responsible_user_id) : ""}
            onChange={(e) => {
              const id = e.target.value ? Number(e.target.value) : null;
              setForm((current) => ({
                ...current,
                responsible_user_id: id,
                participant_ids:
                  id !== null && !current.participant_ids.includes(id)
                    ? [...current.participant_ids, id]
                    : current.participant_ids,
              }));
            }}
          />
        </div>

        {/* Participantes (quienes entran a la OT) */}
        <div>
          <p className="text-sm font-medium mb-1.5">Participantes</p>
          <p className="text-xs text-muted-foreground mb-2">
            Quienes entran en esta OT / participan del trabajo. El responsable principal se agrega automáticamente.
          </p>
          {workers.length === 0 && (
            <p className="text-sm text-destructive">No se pudieron cargar los trabajadores.</p>
          )}
          <div className="space-y-1.5">
            {workers.map((w) => {
              const isResponsible = form.responsible_user_id === w.id;
              const checked = isResponsible || form.participant_ids.includes(w.id);
              return (
                <label
                  key={w.id}
                  className="flex items-center gap-3 rounded-md border p-2.5 cursor-pointer select-none"
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={isResponsible}
                    onChange={() => toggleParticipant(w.id)}
                    className="h-4 w-4"
                  />
                  <span className="text-sm font-medium">{w.full_name}</span>
                </label>
              );
            })}
          </div>
        </div>
        </>
        )}

        {/* Evidencia seleccionada antes de crear la OT. Los archivos se suben
            solamente después de confirmar la creación. */}
        <div className="rounded-lg border border-sky-200 bg-sky-50/50 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-sky-950">Fotos de evidencia de la emisión</h3>
              <p className="mt-1 text-xs text-sky-900/80">
                Puedes adjuntar hasta {MAX_EVIDENCE_PHOTOS_PER_USER} fotos. Se subirán a Google Drive solo cuando confirmes la creación de la OT.
                Si cancelas este formulario, no se guardará ninguna foto.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <label className="inline-flex cursor-pointer">
                <input
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  capture="environment"
                  className="sr-only"
                  disabled={preparingEvidence || submitting !== null || pendingEvidence.length >= MAX_EVIDENCE_PHOTOS_PER_USER || createdOrderId !== null}
                  onChange={(event) => void handlePendingEvidenceFiles(event.currentTarget.files, event.currentTarget)}
                />
                <span className="inline-flex h-9 items-center rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-60">
                  {preparingEvidence ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Camera className="mr-2 h-4 w-4" />} {preparingEvidence ? "Preparando…" : "Tomar foto"}
                </span>
              </label>
              <label className="inline-flex cursor-pointer">
                <input
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  multiple
                  className="sr-only"
                  disabled={preparingEvidence || submitting !== null || pendingEvidence.length >= MAX_EVIDENCE_PHOTOS_PER_USER || createdOrderId !== null}
                  onChange={(event) => void handlePendingEvidenceFiles(event.currentTarget.files, event.currentTarget)}
                />
                <span className="inline-flex h-9 items-center rounded-md border border-input bg-background px-3 text-sm font-medium hover:bg-accent">
                  {preparingEvidence ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <ImagePlus className="mr-2 h-4 w-4" />} {preparingEvidence ? "Preparando…" : `Elegir foto (${MAX_EVIDENCE_PHOTOS_PER_USER - pendingEvidence.length})`}
                </span>
              </label>
            </div>
          </div>

          {evidenceMessage && (
            <p className="mt-3 text-xs text-amber-800" role="status">{evidenceMessage}</p>
          )}
          {pendingEvidence.length > 0 && (
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              {pendingEvidence.map((item) => (
                <figure key={item.id} className="relative overflow-hidden rounded-lg border bg-background">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={item.previewUrl} alt={item.file.name} className="aspect-video h-full w-full object-cover" />
                  <figcaption className="flex items-center justify-between gap-2 p-2 text-xs">
                    <span className="truncate" title={item.file.name}>{item.file.name}</span>
                    <button
                      type="button"
                      className="inline-flex shrink-0 items-center rounded-md px-2 py-1 text-destructive hover:bg-destructive/10"
                      onClick={() => removePendingEvidence(item.id)}
                      disabled={submitting !== null || createdOrderId !== null}
                    >
                      <Trash2 className="mr-1 h-3.5 w-3.5" /> Quitar
                    </button>
                  </figcaption>
                </figure>
              ))}
            </div>
          )}
        </div>

        {error && (
          <p className="text-sm text-destructive bg-destructive/5 rounded-md p-2">{error}</p>
        )}

        {/* Actions */}
        {createdOrderId ? (
          <div className="flex flex-wrap gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
            <Button
              type="button"
              onClick={() => void retryPendingEvidence()}
              disabled={submitting !== null || pendingEvidence.length === 0}
            >
              {submitting === "emit" && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              Reintentar fotos
            </Button>
            <Button type="button" variant="outline" onClick={() => router.push(`/ordenes/${createdOrderId}`)}>
              Abrir OT creada
            </Button>
          </div>
        ) : (
        <div className="flex gap-2 pt-2">
          <Button
            variant="outline"
            size="lg"
            className="flex-1"
            onClick={() => submit("draft")}
            disabled={preparingEvidence || submitting !== null || !formValid}
          >
            {submitting === "draft" ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Save className="mr-2 h-4 w-4" />
            )}
            Guardar Borrador
          </Button>
          <Button
            size="lg"
            className="flex-1"
            onClick={() => submit("emit")}
            disabled={preparingEvidence || submitting !== null || !formValid}
          >
            {submitting === "emit" ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Send className="mr-2 h-4 w-4" />
            )}
            {isSupervisor ? "Enviar al administrador" : "Emitir OT"}
          </Button>
        </div>
        )}
        {qrScannerOpen && <EquipmentQrScanner onClose={() => setQrScannerOpen(false)} onEquipmentResolved={applyScannedEquipment} />}
      </CardContent>
    </Card>
  );
}
