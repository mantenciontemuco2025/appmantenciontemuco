"use client";

import { useMemo, useRef, useState } from "react";
import * as XLSX from "xlsx";
import { FileSpreadsheet, Loader2, Upload, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";

type FieldKey = "event_date" | "description" | "resources_required" | "performed_by" | "observations";
type LegacyRow = {
  event_date: string | null;
  description: string;
  resources_required: string | null;
  performed_by: string | null;
  observations: string | null;
  source_sheet: string;
  source_row: number;
  source_fingerprint: string;
};
type ParsedRow = Omit<LegacyRow, "source_fingerprint">;
export type LegacyImportResult = { imported: number; duplicates: number; sheet_sync_status: string; sheet_sync_error: string | null };

const FIELD_LABELS: Record<FieldKey, string> = {
  event_date: "Fecha",
  description: "Descripción del trabajo",
  resources_required: "Repuestos e insumos",
  performed_by: "Realizado por",
  observations: "Observaciones",
};
const HEADER_ALIASES: Record<FieldKey, string[]> = {
  event_date: ["fecha", "date", "fecha mantencion", "fecha mantenimiento", "fecha trabajo"],
  description: ["descripcion trabajo", "descripcion del trabajo", "descripcion", "trabajo", "mantencion", "mantenimiento", "labor realizada"],
  resources_required: ["repuestos e insumos", "repuestos", "insumos", "recursos requeridos", "materiales"],
  performed_by: ["realizado por", "ejecutado por", "responsable", "tecnico", "mecanico"],
  observations: ["observaciones", "observacion", "comentarios", "notas"],
};
const FIELDS = Object.keys(FIELD_LABELS) as FieldKey[];

function normalize(value: unknown) {
  return String(value ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

function headerMatch(value: unknown, field: FieldKey) {
  const header = normalize(value);
  return HEADER_ALIASES[field].some((alias) => {
    const normalizedAlias = normalize(alias);
    return header === normalizedAlias || (normalizedAlias.length >= 9 && header.includes(normalizedAlias));
  });
}

function detectHeader(rows: unknown[][]) {
  let best = { row: -1, mapping: {} as Partial<Record<FieldKey, number>>, score: 0 };
  rows.slice(0, 60).forEach((row, rowIndex) => {
    const mapping: Partial<Record<FieldKey, number>> = {};
    for (const field of FIELDS) {
      const index = row.findIndex((cell) => headerMatch(cell, field));
      if (index >= 0) mapping[field] = index;
    }
    const score = Object.keys(mapping).length + (mapping.description !== undefined ? 2 : 0);
    if (score > best.score) best = { row: rowIndex, mapping, score };
  });
  return best;
}

function cellText(value: unknown) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number" && !Number.isFinite(value)) return "";
  return String(value).replace(/\u00a0/g, " ").trim();
}

function parseDate(value: unknown, dateOrder: "DMY" | "MDY"): { value: string | null; ambiguous: boolean } {
  if (value instanceof Date && !Number.isNaN(value.getTime())) {
    const yyyy = value.getFullYear();
    return { value: `${yyyy}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`, ambiguous: false };
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    const parts = XLSX.SSF.parse_date_code(value);
    if (parts?.y && parts?.m && parts?.d) return { value: `${parts.y}-${String(parts.m).padStart(2, "0")}-${String(parts.d).padStart(2, "0")}`, ambiguous: false };
  }
  const text = cellText(value);
  if (!text) return { value: null, ambiguous: false };
  const iso = text.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/);
  if (iso) return { value: `${iso[1]}-${iso[2].padStart(2, "0")}-${iso[3].padStart(2, "0")}`, ambiguous: false };
  const months: Record<string, number> = {
    enero: 1, january: 1, jan: 1, febrero: 2, february: 2, feb: 2,
    marzo: 3, march: 3, mar: 3, abril: 4, april: 4, apr: 4,
    mayo: 5, may: 5, junio: 6, june: 6, jun: 6, julio: 7, july: 7, jul: 7,
    agosto: 8, august: 8, aug: 8, septiembre: 9, setiembre: 9, september: 9, sep: 9,
    octubre: 10, october: 10, oct: 10, noviembre: 11, november: 11, nov: 11,
    diciembre: 12, december: 12, dec: 12,
  };
  const namedDate = normalize(text).split(" ").filter(Boolean);
  const monthWord = namedDate.find((part) => months[part] !== undefined);
  if (monthWord) {
    const numbers = namedDate.map(Number).filter((part) => Number.isInteger(part));
    const year = numbers.find((part) => part >= 1000) ?? 0;
    const day = numbers.find((part) => part >= 1 && part <= 31 && part !== year) ?? 0;
    if (year && day) {
      const month = months[monthWord];
      const check = new Date(Date.UTC(year, month - 1, day));
      if (check.getUTCFullYear() === year && check.getUTCMonth() === month - 1 && check.getUTCDate() === day) {
        return { value: `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`, ambiguous: false };
      }
    }
  }
  const parts = text.match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$/);
  if (!parts) return { value: null, ambiguous: false };
  const first = Number(parts[1]);
  const second = Number(parts[2]);
  let year = Number(parts[3]);
  if (year < 100) year += year < 50 ? 2000 : 1900;
  const ambiguous = first <= 12 && second <= 12 && first !== second;
  const day = dateOrder === "DMY" ? first : second;
  const month = dateOrder === "DMY" ? second : first;
  if (day < 1 || day > 31 || month < 1 || month > 12) return { value: null, ambiguous };
  const check = new Date(Date.UTC(year, month - 1, day));
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return { value: null, ambiguous };
  return { value: `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`, ambiguous };
}

function indexToColumn(index: number) {
  let number = index + 1;
  let result = "";
  while (number > 0) {
    const remainder = (number - 1) % 26;
    result = String.fromCharCode(65 + remainder) + result;
    number = Math.floor((number - 1) / 26);
  }
  return result;
}

export function LegacyHistoryImport({
  equipmentId,
  equipmentName,
  onClose,
  onImported,
}: {
  equipmentId: number;
  equipmentName: string;
  onClose: () => void;
  onImported: (result: LegacyImportResult) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [workbookBytes, setWorkbookBytes] = useState<ArrayBuffer | null>(null);
  const [sheets, setSheets] = useState<string[]>([]);
  const [sheetName, setSheetName] = useState("");
  const [rawRows, setRawRows] = useState<unknown[][]>([]);
  const [headerRow, setHeaderRow] = useState(0);
  const [firstDataRow, setFirstDataRow] = useState(1);
  const [mapping, setMapping] = useState<Partial<Record<FieldKey, number>>>({});
  const [dateOrder, setDateOrder] = useState<"DMY" | "MDY">("DMY");
  const [combineContinuation, setCombineContinuation] = useState(true);
  const [carryDateDown, setCarryDateDown] = useState(true);
  const [error, setError] = useState("");
  const [parsing, setParsing] = useState(false);
  const [saving, setSaving] = useState(false);

  const columnCount = Math.max(1, ...rawRows.map((row) => row.length));
  const preview = useMemo(() => {
    const result: ParsedRow[] = [];
    let ambiguousDates = 0;
    let unrecognizedDates = 0;
    const read = (row: unknown[], key: FieldKey) => {
      const column = mapping[key];
      return column === undefined ? "" : cellText(row[column]);
    };
    let previousDate: string | null = null;
    for (let rowIndex = Math.max(0, firstDataRow); rowIndex < rawRows.length; rowIndex += 1) {
      const row = rawRows[rowIndex] || [];
      const description = read(row, "description");
      const resources = read(row, "resources_required");
      const performer = read(row, "performed_by");
      const observations = read(row, "observations");
      const dateCell = mapping.event_date === undefined ? null : row[mapping.event_date];
      const parsedDate = parseDate(dateCell, dateOrder);
      if (parsedDate.ambiguous) ambiguousDates += 1;
      if (dateCell !== null && cellText(dateCell) && !parsedDate.value) unrecognizedDates += 1;
      if (!description && !resources && !performer && !observations && !cellText(dateCell)) {
        previousDate = null;
        continue;
      }
      if (parsedDate.value) previousDate = parsedDate.value;
      const effectiveDate = parsedDate.value || (carryDateDown ? previousDate : null);
      if (!description && !resources && !performer && !observations) continue;
      if (!description && combineContinuation && result.length > 0 && (resources || performer || observations || parsedDate.value)) {
        const previous = result[result.length - 1];
        if (resources) previous.resources_required = [previous.resources_required, resources].filter(Boolean).join("\n");
        if (performer) previous.performed_by = [previous.performed_by, performer].filter(Boolean).join("\n");
        if (observations) previous.observations = [previous.observations, observations].filter(Boolean).join("\n");
        continue;
      }
      if (!description) continue;
      if (!parsedDate.value && !resources && !performer && !observations && combineContinuation && result.length > 0) {
        result[result.length - 1].description = `${result[result.length - 1].description}\n${description}`;
        continue;
      }
      result.push({
        event_date: effectiveDate,
        description,
        resources_required: resources || null,
        performed_by: performer || null,
        observations: observations || null,
        source_sheet: sheetName,
        source_row: rowIndex + 1,
      });
    }
    return { rows: result, ambiguousDates, unrecognizedDates };
  }, [rawRows, mapping, firstDataRow, dateOrder, combineContinuation, carryDateDown, sheetName]);

  async function selectFile(selectedFile?: File) {
    if (!selectedFile) return;
    setError("");
    setParsing(true);
    setFile(selectedFile);
    try {
      if (!/\.(xlsx|xls|xlsm)$/i.test(selectedFile.name)) throw new Error("Selecciona un archivo Excel .xlsx, .xls o .xlsm.");
      const bytes = await selectedFile.arrayBuffer();
      const workbook = XLSX.read(bytes, { type: "array", cellDates: true, dense: true });
      if (!workbook.SheetNames.length) throw new Error("El archivo no contiene pestañas.");
      setWorkbookBytes(bytes);
      setSheets(workbook.SheetNames);
      const firstSheet = workbook.SheetNames[0];
      const rows = XLSX.utils.sheet_to_json<unknown[]>(workbook.Sheets[firstSheet], { header: 1, raw: true, defval: "", blankrows: true });
      setSheetName(firstSheet);
      setRawRows(rows);
      const detection = detectHeader(rows);
      const resolvedHeader = detection.row >= 0 ? detection.row : 0;
      setHeaderRow(resolvedHeader);
      setFirstDataRow(resolvedHeader + 1);
      setMapping(detection.mapping);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "No se pudo leer el archivo Excel.");
      setWorkbookBytes(null);
      setSheets([]);
      setRawRows([]);
    } finally {
      setParsing(false);
    }
  }

  async function changeSheet(nextSheet: string) {
    if (!workbookBytes) return;
    try {
      const workbook = XLSX.read(workbookBytes, { type: "array", cellDates: true, dense: true });
      const rows = XLSX.utils.sheet_to_json<unknown[]>(workbook.Sheets[nextSheet], { header: 1, raw: true, defval: "", blankrows: true });
      const detection = detectHeader(rows);
      const resolvedHeader = detection.row >= 0 ? detection.row : 0;
      setSheetName(nextSheet);
      setRawRows(rows);
      setHeaderRow(resolvedHeader);
      setFirstDataRow(resolvedHeader + 1);
      setMapping(detection.mapping);
    } catch {
      setError("No se pudo leer esa pestaña del archivo.");
    }
  }

  async function saveImport() {
    if (!file || !workbookBytes || !preview.rows.length) return;
    if (!mapping.description) {
      setError("Asigna la columna de descripción del trabajo antes de importar.");
      return;
    }
    if (preview.rows.length > 1000) {
      setError("Este archivo tiene más de 1000 registros detectados. Ajusta la fila inicial o separa este equipo en dos cargas.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const workbookHash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", workbookBytes)))
        .map((value) => value.toString(16).padStart(2, "0")).join("");
      const fingerprintedRows = await Promise.all(preview.rows.map(async (row) => ({
        ...row,
        source_fingerprint: Array.from(new Uint8Array(await crypto.subtle.digest(
          "SHA-256",
          new TextEncoder().encode(`${workbookHash}:${row.source_sheet}:${row.source_row}`),
        ))).map((value) => value.toString(16).padStart(2, "0")).join(""),
      })));
      const payload = {
        source_filename: file.name,
        rows: fingerprintedRows,
      };
      const result = await api.post<LegacyImportResult>(`/api/equipment-life/${equipmentId}/legacy-import`, payload, 120000);
      onImported(result);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "No se pudo importar el historial antiguo.");
    } finally {
      setSaving(false);
    }
  }

  const headers = rawRows[headerRow] || [];
  const columnOptions = Array.from({ length: columnCount }, (_, index) => ({
    index,
    label: `${indexToColumn(index)} · ${cellText(headers[index]) || "Sin encabezado"}`,
  }));

  return <div className="fixed inset-0 z-[110] flex items-center justify-center bg-black/50 p-3 sm:p-6" role="dialog" aria-modal="true" aria-labelledby="legacy-import-title" onMouseDown={(event) => { if (event.target === event.currentTarget && !saving) onClose(); }}>
    <section className="flex max-h-[94vh] w-full max-w-6xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl">
      <header className="flex items-start justify-between gap-3 border-b p-4 sm:p-5">
        <div><h2 id="legacy-import-title" className="text-lg font-semibold">Importar historial antiguo</h2><p className="mt-1 text-sm text-muted-foreground">Equipo: <strong>{equipmentName}</strong>. Se actualizará solo esta hoja de vida.</p></div>
        <button type="button" onClick={onClose} disabled={saving} className="rounded-md p-1 text-muted-foreground hover:bg-muted disabled:opacity-50" aria-label="Cerrar"><X className="h-5 w-5" /></button>
      </header>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-5">
        <div className="flex flex-wrap items-center gap-3"><input ref={inputRef} type="file" accept=".xlsx,.xls,.xlsm" className="hidden" onChange={(event) => void selectFile(event.target.files?.[0])} /><Button variant="outline" onClick={() => inputRef.current?.click()} disabled={parsing || saving}><Upload className="mr-2 h-4 w-4" />{file ? "Cambiar Excel" : "Elegir Excel"}</Button>{file && <span className="flex items-center gap-2 text-sm text-muted-foreground"><FileSpreadsheet className="h-4 w-4" />{file.name}</span>}{parsing && <span className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Leyendo y detectando encabezados…</span>}</div>
        {rawRows.length > 0 && <>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="text-sm font-medium">Pestaña<select value={sheetName} onChange={(event) => void changeSheet(event.target.value)} className="mt-1 h-10 w-full rounded-md border bg-background px-3 font-normal">{sheets.map((sheet) => <option key={sheet} value={sheet}>{sheet}</option>)}</select></label>
            <label className="text-sm font-medium">Fila de encabezados<input type="number" min={1} max={Math.max(1, rawRows.length)} value={headerRow + 1} onChange={(event) => { const next = Math.max(1, Number(event.target.value) || 1) - 1; setHeaderRow(next); setMapping(detectHeader([rawRows[next] || []]).mapping); }} className="mt-1 h-10 w-full rounded-md border bg-background px-3 font-normal" /></label>
            <label className="text-sm font-medium">Primera fila de datos<input type="number" min={1} max={Math.max(1, rawRows.length)} value={firstDataRow + 1} onChange={(event) => setFirstDataRow(Math.max(0, Number(event.target.value) || 1) - 1)} className="mt-1 h-10 w-full rounded-md border bg-background px-3 font-normal" /></label>
          </div>
          <div className="rounded-lg border p-3"><h3 className="mb-3 text-sm font-semibold">Columnas detectadas (puedes corregirlas)</h3><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">{FIELDS.map((field) => <label key={field} className="text-sm font-medium">{FIELD_LABELS[field]}<select value={mapping[field] ?? ""} onChange={(event) => setMapping((current) => ({ ...current, [field]: event.target.value === "" ? undefined : Number(event.target.value) }))} className="mt-1 h-10 w-full rounded-md border bg-background px-2 text-sm font-normal"><option value="">No está en este archivo</option>{columnOptions.map((column) => <option key={column.index} value={column.index}>{column.label}</option>)}</select></label>)}</div></div>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm"><label className="flex items-center gap-2"><input type="radio" checked={dateOrder === "DMY"} onChange={() => setDateOrder("DMY")} />Fechas día/mes/año (formato habitual)</label><label className="flex items-center gap-2"><input type="radio" checked={dateOrder === "MDY"} onChange={() => setDateOrder("MDY")} />Fechas mes/día/año</label><label className="flex items-center gap-2"><input type="checkbox" checked={carryDateDown} onChange={(event) => setCarryDateDown(event.target.checked)} />Repetir fecha cuando el Excel tiene celdas combinadas</label><label className="flex items-center gap-2"><input type="checkbox" checked={combineContinuation} onChange={(event) => setCombineContinuation(event.target.checked)} />Combinar filas de continuación sin descripción independiente</label></div>
          <div className="rounded-lg border"><div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/30 p-3 text-sm"><strong>Vista previa: {preview.rows.length} registros detectados</strong><span className="text-muted-foreground">Las filas sin descripción se omiten; los campos vacíos no se inventan.</span></div>{preview.ambiguousDates > 0 && <p className="border-b bg-amber-50 px-3 py-2 text-sm text-amber-900">Hay {preview.ambiguousDates} fechas que podrían interpretarse de ambas formas. Revisa que el orden seleccionado sea el correcto.</p>}{preview.unrecognizedDates > 0 && <p className="border-b bg-amber-50 px-3 py-2 text-sm text-amber-900">No se pudieron leer {preview.unrecognizedDates} valores de fecha; esos registros quedarán sin fecha.</p>}<div className="max-h-72 overflow-auto"><table className="w-full min-w-[850px] text-left text-sm"><thead className="sticky top-0 bg-background"><tr className="border-b text-xs uppercase text-muted-foreground">{FIELDS.map((field) => <th key={field} className="px-3 py-2">{FIELD_LABELS[field]}</th>)}</tr></thead><tbody>{preview.rows.slice(0, 30).map((row) => <tr key={`${row.source_sheet}-${row.source_row}`} className="border-b last:border-0 align-top"><td className="whitespace-nowrap px-3 py-2">{row.event_date || "Sin fecha"}</td><td className="max-w-[320px] whitespace-pre-wrap px-3 py-2">{row.description}</td><td className="max-w-[200px] whitespace-pre-wrap px-3 py-2">{row.resources_required || "—"}</td><td className="max-w-[180px] whitespace-pre-wrap px-3 py-2">{row.performed_by || "—"}</td><td className="max-w-[220px] whitespace-pre-wrap px-3 py-2">{row.observations || "—"}</td></tr>)}</tbody></table>{preview.rows.length > 30 && <p className="p-3 text-xs text-muted-foreground">Mostrando las primeras 30 filas. Se importarán {preview.rows.length} registros.</p>}</div></div>
        </>}
        {error && <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
      </div>
      <footer className="border-t p-4 sm:p-5"><p className="mb-3 rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">El historial importado se guarda en la app y se incorpora a la hoja de Drive de este equipo. La tabla de Drive se reconstruye desde la app; si editaste esa tabla manualmente, confirma que esos cambios también estén representados en los datos antes de continuar.</p><div className="flex flex-wrap items-center justify-between gap-3"><p className="max-w-xl text-xs text-muted-foreground">El historial queda separado de las OT. Repetir la carga del mismo archivo no duplicará las mismas filas.</p><div className="flex gap-2"><Button variant="outline" onClick={onClose} disabled={saving}>Cancelar</Button><Button onClick={() => void saveImport()} disabled={!file || !preview.rows.length || saving || parsing}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}{saving ? "Guardando y sincronizando…" : `Importar ${preview.rows.length} registros`}</Button></div></div></footer>
    </section>
  </div>;
}
