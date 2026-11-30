"use client";

const RISK_OPTIONS = [
  "Caídas de mismo y/o distinto nivel",
  "Sobre esfuerzo músculo esquelético",
  "Golpes por, con o contra objetos",
  "Contacto con objeto corto punzante",
  "Contacto con objeto caliente y/o llama",
  "Atrapamiento y/o aplastamiento",
  "Proyección de partículas",
  "Contacto con sustancia química",
  "Contacto eléctrico / electrocución",
  "Arco eléctrico",
  "Incendio y/o explosión",
  "Atropello, colisión y/o choque",
  "Exposición a vibraciones",
  "Exposición a ruido",
  "Exposición a polvo",
  "Exposición a radiación UV",
  "Exposición a gases/humos/vapores",
  "Intoxicación",
] as const;

function normalize(value: string) {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();
}

function parseRisks(value: string) {
  const selected = new Set<string>();
  const otherLines: string[] = [];
  let otherEnabled = false;
  const optionByName = new Map(RISK_OPTIONS.map((option) => [normalize(option), option]));

  for (const rawLine of value.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const canonical = optionByName.get(normalize(line));
    if (canonical) {
      selected.add(canonical);
      continue;
    }
    const otherMatch = line.match(/^otros?\s*:\s*(.*)$/i);
    if (otherMatch) {
      otherEnabled = true;
      if (otherMatch[1].trim()) otherLines.push(otherMatch[1].trim());
      continue;
    }
    // Keep prior free-text risk notes visible and editable as “Otros”.
    otherEnabled = true;
    otherLines.push(line);
  }
  return { selected, otherEnabled, otherText: otherLines.join("\n") };
}

function serializeRisks(selected: Set<string>, otherEnabled: boolean, otherText: string) {
  const rows: string[] = RISK_OPTIONS.filter((option) => selected.has(option));
  if (otherEnabled) rows.push(`Otros: ${otherText.trim()}`);
  return rows.join("\n");
}

export function RiskSelector({
  value,
  onChange,
  label = "Riesgos e identificación de peligros",
}: {
  value: string;
  onChange: (value: string) => void;
  label?: string;
}) {
  const { selected, otherEnabled, otherText } = parseRisks(value);

  function toggle(option: string, checked: boolean) {
    const next = new Set(selected);
    if (checked) next.add(option);
    else next.delete(option);
    onChange(serializeRisks(next, otherEnabled, otherText));
  }

  function toggleOther(checked: boolean) {
    onChange(serializeRisks(selected, checked, checked ? otherText : ""));
  }

  return (
    <fieldset className="rounded-lg border p-3 sm:p-4">
      <legend className="px-1 text-sm font-medium">{label}</legend>
      <p className="mb-3 text-xs text-muted-foreground">Marca uno o varios riesgos. Si falta alguno, selecciona «Otros» y descríbelo.</p>
      <div className="grid max-h-64 gap-1.5 overflow-y-auto sm:grid-cols-2 xl:grid-cols-3">
        {RISK_OPTIONS.map((option) => (
          <label key={option} className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-muted/60">
            <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0" checked={selected.has(option)} onChange={(event) => toggle(option, event.target.checked)} />
            <span>{option}</span>
          </label>
        ))}
        <label className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-sm font-medium hover:bg-muted/60">
          <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0" checked={otherEnabled} onChange={(event) => toggleOther(event.target.checked)} />
          <span>Otros</span>
        </label>
      </div>
      {otherEnabled && (
        <textarea
          className="mt-2 min-h-20 w-full rounded-md border bg-background px-3 py-2 text-sm"
          value={otherText}
          onChange={(event) => onChange(serializeRisks(selected, true, event.target.value))}
          placeholder="Describe el riesgo que no aparece en la lista..."
          aria-label="Descripción de otros riesgos"
        />
      )}
    </fieldset>
  );
}
