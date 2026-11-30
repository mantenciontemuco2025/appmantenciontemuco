"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2, QrCode, RefreshCw, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";

function getLifeSheetToken(value: string) {
  try {
    const url = new URL(value.trim());
    const match = url.pathname.match(/\/public\/hojas-vida\/([^/]+)\/?$/);
    return match ? decodeURIComponent(match[1]) : null;
  } catch {
    return null;
  }
}

export function EquipmentQrScanner({
  onClose,
  onEquipmentResolved,
}: {
  onClose: () => void;
  onEquipmentResolved: (equipmentId: number) => void;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const controlsRef = useRef<{ stop: () => void } | null>(null);
  const handledRef = useRef(false);
  const onCloseRef = useRef(onClose);
  const onEquipmentResolvedRef = useRef(onEquipmentResolved);
  const [attempt, setAttempt] = useState(0);
  const [starting, setStarting] = useState(true);
  const [resolving, setResolving] = useState(false);
  const [error, setError] = useState("");
  const [manualValue, setManualValue] = useState("");

  onCloseRef.current = onClose;
  onEquipmentResolvedRef.current = onEquipmentResolved;

  async function resolveQr(value: string) {
    const token = getLifeSheetToken(value);
    if (!token) {
      setError("Este código no corresponde a un QR de hoja de vida de la app.");
      return;
    }
    setError("");
    setResolving(true);
    try {
      const result = await api.get<{ equipment_id: number }>(
        `/api/equipment-life/resolve-qr/${encodeURIComponent(token)}`,
      );
      onEquipmentResolvedRef.current(result.equipment_id);
      onCloseRef.current();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "No se pudo identificar el equipo de este QR.");
    } finally {
      setResolving(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    handledRef.current = false;
    setStarting(true);
    setError("");

    async function startCamera() {
      try {
        if (!navigator.mediaDevices?.getUserMedia) {
          throw new Error("Este navegador no permite usar la cámara aquí. Puedes pegar el enlace del QR abajo.");
        }
        const { BrowserQRCodeReader } = await import("@zxing/browser");
        const video = videoRef.current;
        if (!video || cancelled) return;
        const reader = new BrowserQRCodeReader();
        const controls = await reader.decodeFromConstraints(
          { audio: false, video: { facingMode: { ideal: "environment" } } },
          video,
          (result) => {
          if (!result || handledRef.current) return;
          handledRef.current = true;
          controlsRef.current?.stop();
          void resolveQr(result.getText());
          },
        );
        if (cancelled) controls.stop();
        else controlsRef.current = controls;
      } catch (reason) {
        if (!cancelled) {
          const message = reason instanceof Error ? reason.message : "No se pudo iniciar la cámara.";
          const normalized = message.toLowerCase();
          setError(normalized.includes("permission") || normalized.includes("notallowed")
            ? "No hay permiso para usar la cámara. Autoriza el acceso en el navegador e inténtalo otra vez."
            : normalized.includes("notfound") || normalized.includes("no video input")
              ? "No se encontró una cámara disponible en este dispositivo."
              : normalized.includes("notreadable")
                ? "La cámara está ocupada por otra aplicación. Ciérrala e inténtalo otra vez."
                : message);
        }
      } finally {
        if (!cancelled) setStarting(false);
      }
    }

    void startCamera();
    return () => {
      cancelled = true;
      controlsRef.current?.stop();
      controlsRef.current = null;
    };
    // Camera lifecycle is intentionally controlled by the retry counter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt]);

  function retry() {
    controlsRef.current?.stop();
    controlsRef.current = null;
    setError("");
    setAttempt((current) => current + 1);
  }

  return (
    <div className="fixed inset-0 z-[120] flex items-center justify-center bg-black/60 p-3" role="dialog" aria-modal="true" aria-labelledby="equipment-qr-scanner-title" onMouseDown={(event) => { if (event.target === event.currentTarget) onCloseRef.current(); }}>
      <div className="w-full max-w-xl rounded-xl border bg-card p-4 shadow-2xl sm:p-5">
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h2 id="equipment-qr-scanner-title" className="flex items-center gap-2 text-lg font-semibold"><QrCode className="h-5 w-5 text-primary" />Escanear equipo</h2>
            <p className="mt-1 text-sm text-muted-foreground">Apunta la cámara al QR de hoja de vida del equipo.</p>
          </div>
          <button type="button" onClick={() => onCloseRef.current()} className="rounded-md p-1 text-muted-foreground hover:bg-muted" aria-label="Cerrar escáner"><X className="h-5 w-5" /></button>
        </div>

        <div className="relative overflow-hidden rounded-lg bg-black">
          <video ref={videoRef} className="aspect-video w-full object-cover" autoPlay muted playsInline aria-label="Vista de cámara para escanear el QR" />
          {starting && <div className="absolute inset-0 flex items-center justify-center gap-2 bg-black/70 text-sm text-white"><Loader2 className="h-5 w-5 animate-spin" />Iniciando cámara…</div>}
          {resolving && <div className="absolute inset-0 flex items-center justify-center gap-2 bg-black/70 text-sm text-white"><Loader2 className="h-5 w-5 animate-spin" />Buscando equipo…</div>}
        </div>

        {error && <p className="mt-3 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700" role="alert">{error}</p>}
        <div className="mt-3 flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={retry} disabled={starting || resolving}><RefreshCw className="mr-1.5 h-4 w-4" />Reintentar cámara</Button>
        </div>

        <details className="mt-4 rounded-md border px-3 py-2">
          <summary className="cursor-pointer text-sm font-medium">¿No puedes usar la cámara? Pegar enlace del QR</summary>
          <div className="mt-2 flex flex-col gap-2 sm:flex-row">
            <input className="min-w-0 flex-1 rounded-md border bg-background px-3 py-2 text-sm" value={manualValue} onChange={(event) => setManualValue(event.target.value)} placeholder="https://…/public/hojas-vida/…" aria-label="Enlace del QR de hoja de vida" />
            <Button type="button" size="sm" onClick={() => { handledRef.current = true; controlsRef.current?.stop(); void resolveQr(manualValue); }} disabled={!manualValue.trim() || resolving}>Usar enlace</Button>
          </div>
        </details>
        <p className="mt-3 text-xs text-muted-foreground">Al reconocerlo, se completarán los datos de ubicación. Revisa el formulario antes de guardar.</p>
      </div>
    </div>
  );
}
