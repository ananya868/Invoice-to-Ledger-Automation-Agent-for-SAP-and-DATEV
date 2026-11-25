import type { DocLine, InvoiceInfo, Scene } from "@/lib/demo";

function focusedLine(lines: DocLine[], scene: Scene | undefined, beat: number): DocLine | undefined {
  if (!scene?.event) return undefined;
  const starting = (prefix: string) => lines.find((l) => l.text.startsWith(prefix));
  const after = (prefix: string) => {
    const index = lines.findIndex((l) => l.text.startsWith(prefix));
    return index < 0 ? undefined : lines[index + 1];
  };
  const item = after("Line Description");

  switch (scene.key) {
    case "extract":
      // Same order as the fields revealed in ExtractScene.
      return [starting("Invoice Number:"), starting("Invoice Date:"), after("Vendor:"), starting("PO Reference:"), item, starting("Gross Total:")][beat];
    case "resolve_vendor":
      return starting(scene.event.data.tier === "iban" ? "IBAN:" : "Tax ID:");
    case "validate":
    case "gl_code":
    case "explain":
      return item;
    case "approval":
    case "post":
      return starting("Gross Total:");
  }
  return undefined;
}

export function InvoicePaper({ info, scene, beat, waiting }: { info: InvoiceInfo; scene?: Scene; beat: number; waiting: boolean }) {
  const { image, width, height, lines } = info.document;
  // The lower half of the page is blank, so crop to the text to keep it readable without scrolling.
  const cropWidth = Math.min(width, Math.max(0, ...lines.map((l) => l.x1)) + 25);
  const cropHeight = Math.min(height, Math.max(0, ...lines.map((l) => l.bottom)) + 25);
  const focus = focusedLine(lines, scene, beat);

  return (
    <div className="paper-in relative w-full overflow-hidden rounded bg-white shadow-lg" style={{ aspectRatio: `${cropWidth} / ${cropHeight}` }}>
      {/* eslint-disable-next-line @next/next/no-img-element -- data URI, nothing for next/image to optimize */}
      <img src={image} alt={`Invoice ${info.invoice_number}`} className="absolute top-0 left-0 max-w-none" style={{ width: `${(width / cropWidth) * 100}%` }} />
      {focus && (
        <div
          className="highlight absolute"
          style={{
            left: `${((focus.x0 - 4) / cropWidth) * 100}%`,
            top: `${((focus.top - 3) / cropHeight) * 100}%`,
            width: `${((focus.x1 - focus.x0 + 8) / cropWidth) * 100}%`,
            height: `${((focus.bottom - focus.top + 6) / cropHeight) * 100}%`,
          }}
        />
      )}
      {waiting && scene?.key === "extract" && <div className="scan absolute inset-x-0" />}
    </div>
  );
}
