"use client";

import { useState } from "react";
import { Loader2, Save, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { EquipmentLegacyLifeRecord } from "@/lib/types";

type EditResult = {
  record_id: number;
  sheet_sync_status: string;
  sheet_sync_error: string | null;
};

export function LegacyHistoryEditor({
  equipmentId,
  equipmentName,
  record,
  onClose,
  onSaved,
}: {
  equipmentId: number;
  equipmentName: string;
  record: EquipmentLegacyLifeRecord;
  onClose: () => void;
  onSaved: (result: EditResult) => void;
}) {
  const [eventDate, setEventDate] = useState(record.event_date || "");
  const [description, setDescription] = useState(record.description);
  const [resources, setResources] = useState(record.resources_required || "");
  const [performedBy, setPerformedBy] = useState(record.performed_by || "");
  const [observations, setObservations] = useState(record.observations || "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!description.trim()) {
      setError("La descripción del trabajo es obligatoria.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const result = await api.put<EditResult>(
        `/api/equipment-life/${equipmentId}/legacy-records/${record.id}`,
        {
          event_date: eventDate || null,
          description: description.trim(),
          resources_required: resources.trim() || null,
          performed_by: performedBy.trim() || null,
          observations: observations.trim() || null,
        },
      );
      onSaved(result);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "No se pudo guardar el cambio.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[115] flex items-center justify-center bg-black/50 p-3 sm:p-6" role="dialog" aria-modal="true" aria-labelledby="legacy-history-edit-title" onMouseDown={(event) => { if (event.target === event.currentTarget && !saving) onClose(); }}>
      <form onSubmit={(event) => void save(event)} className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-xl border bg-card p-4 shadow-2xl sm:p-6">
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <h2 id="legacy-history-edit-title" className="text-lg font-semibold">Editar registro antiguo</h2>
            <p className="mt-1 text-sm text-muted-foreground">{equipmentName} · importado desde {record.source_filename}, pestaña “{record.source_sheet}”, fila {record.source_row}</p>
          </div>
          <button type="button" onClick={onClose} disabled={saving} className="rounded-md p-1 text-muted-foreground hover:bg-muted" aria-label="Cerrar edición"><X className="h-5 w-5" /></button>
        </div>

        {error && <p className="mb-3 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700" role="alert">{error}</p>}

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-sm font-medium">Fecha<input type="date" className="mt-1 h-10 w-full rounded-md border bg-background px-3 font-normal" value={eventDate} onChange={(event) => setEventDate(event.target.value)} /></label>
          <label className="text-sm font-medium">Realizado por<input className="mt-1 h-10 w-full rounded-md border bg-background px-3 font-normal" maxLength={500} value={performedBy} onChange={(event) => setPerformedBy(event.target.value)} /></label>
          <label className="text-sm font-medium sm:col-span-2">Descripción del trabajo<textarea required maxLength={20000} className="mt-1 min-h-24 w-full rounded-md border bg-background px-3 py-2 font-normal" value={description} onChange={(event) => setDescription(event.target.value)} /></label>
          <label className="text-sm font-medium sm:col-span-2">Repuestos e insumos<textarea maxLength={10000} className="mt-1 min-h-20 w-full rounded-md border bg-background px-3 py-2 font-normal" value={resources} onChange={(event) => setResources(event.target.value)} /></label>
          <label className="text-sm font-medium sm:col-span-2">Observaciones<textarea maxLength={20000} className="mt-1 min-h-20 w-full rounded-md border bg-background px-3 py-2 font-normal" value={observations} onChange={(event) => setObservations(event.target.value)} /></label>
        </div>

        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={saving}>Cancelar</Button>
          <Button type="submit" disabled={saving || !description.trim()}>{saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}Guardar cambios</Button>
        </div>
      </form>
    </div>
  );
}
