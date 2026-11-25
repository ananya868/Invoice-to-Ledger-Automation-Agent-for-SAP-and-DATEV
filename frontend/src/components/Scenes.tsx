"use client";

/* eslint-disable @typescript-eslint/no-explicit-any -- node payload shape varies per pipeline stage */
import { useEffect, useState, type ReactNode } from "react";
import type { DoneEvent, InvoiceInfo, Outcome } from "@/lib/demo";

type SceneProps = { data: any; beat: number; info: InvoiceInfo };
type Tone = "ok" | "flag" | "danger" | "idle";

const TONES: Record<Tone, string> = {
  ok: "border-ok bg-ok-soft text-ok",
  flag: "border-flag bg-flag-soft text-flag",
  danger: "border-danger bg-danger-soft text-danger",
  idle: "border-border bg-surface-2 text-muted",
};

const PROBLEMS: Record<string, string> = {
  price_variance: "Price is higher or lower than agreed",
  quantity_variance: "Billed quantity differs from what arrived",
  no_matching_po_line: "Item is not on the purchase order",
  no_matching_po: "No matching purchase order",
  amount_outlier_vs_history: "Amount is unusual for this supplier",
  no_goods_receipt_yet: "Goods have not arrived yet",
};

const money = (value: unknown) => Number(value).toLocaleString("en-IE", { style: "currency", currency: "EUR" });
const count = (value: unknown) => String(Number(value));

function Show({ when, from = "up", className = "", children }: { when: boolean; from?: "up" | "left"; className?: string; children: ReactNode }) {
  const hidden = from === "left" ? "-translate-x-24 opacity-0" : "translate-y-3 opacity-0";
  return (
    <div aria-hidden={!when} className={`transition duration-500 ease-out ${when ? "opacity-100" : hidden} ${className}`}>
      {children}
    </div>
  );
}

function Verdict({ when, tone, children }: { when: boolean; tone: Tone; children: ReactNode }) {
  return (
    <Show when={when}>
      <div className={`rounded-lg border px-3 py-2 text-center text-sm font-semibold ${TONES[tone]}`}>{children}</div>
    </Show>
  );
}

function ExtractScene({ data, beat }: SceneProps) {
  if (!data.invoice_number) {
    return <Verdict when tone="danger">The AI model returned no data. Check the model setting, the API key and the rate limit.</Verdict>;
  }
  const item = data.lines?.[0];
  const fields = [
    ["Invoice number", data.invoice_number],
    ["Date", data.invoice_date],
    ["Supplier", data.vendor_name],
    ["Order number", data.po_number],
    ["Item", item ? `${count(item.quantity)} × ${item.description} at ${money(item.unit_price)}` : "None found"],
    ["Total to pay", money(data.total_gross_amount)],
  ];
  return (
    <>
      <div className="flex flex-col gap-1.5">
        {fields.map(([label, value], i) => (
          <Show key={label} when={beat >= i} from="left">
            <div className={`flex justify-between gap-3 rounded-md border px-3 py-1.5 text-sm ${beat === i ? "border-flag bg-flag-soft" : "border-border bg-surface"}`}>
              <span className="shrink-0 text-muted">{label}</span>
              <span className="truncate font-semibold">{value ?? "Not found"}</span>
            </div>
          </Show>
        ))}
      </div>
      <Verdict when={beat >= 6} tone="ok">The page is now data the system can check</Verdict>
    </>
  );
}

function VendorScene({ data, beat, info }: SceneProps) {
  const tiers = [
    { key: "tax_id", label: "Same tax ID?", prefix: "Tax ID:" },
    { key: "iban", label: "Same bank account?", prefix: "IBAN:" },
    { key: "fuzzy_name", label: "Similar name?", prefix: "" },
  ];
  const found = data.resolved ? tiers.findIndex((t) => t.key === data.tier) : tiers.length;
  return (
    <>
      {tiers.map((tier, i) => {
        const checked = beat > i;
        const printed = tier.prefix ? info.document.lines.find((l) => l.text.startsWith(tier.prefix))?.text.slice(tier.prefix.length) : info.vendor_name;
        let tone: Tone = "idle";
        let result = beat === i ? "Searching…" : "";
        if (checked && i < found) [tone, result] = ["danger", "✕ No match"];
        if (checked && i === found) [tone, result] = ["ok", "✓ Match"];
        if (checked && i > found) result = "Not needed";
        return (
          <div key={tier.key} className={`flex items-center justify-between gap-3 rounded-lg border px-3 py-2 transition-colors duration-500 ${TONES[tone]}`}>
            <div className="min-w-0">
              <div className="text-sm font-semibold">{tier.label}</div>
              <div className="truncate font-mono text-xs">{printed}</div>
            </div>
            <span className="shrink-0 text-sm font-semibold">{result}</span>
          </div>
        );
      })}
      <Verdict when={beat >= 3} tone={data.resolved ? "ok" : "danger"}>
        {data.resolved ? `Known supplier: ${data.vendor_name}` : "Unknown supplier, a person must check"}
      </Verdict>
    </>
  );
}

function MatchScene({ data, beat }: SceneProps) {
  const lines: any[] = data.lines ?? [];
  const line = lines.find((l) => l.price_ok === false || l.qty_ok === false) ?? lines[0];
  const held = data.match_status === "hold";
  const matched = data.match_status === "matched";
  const limit = line?.po_price ? Math.max(Number(line.po_price) * data.price_tolerance_pct, data.price_tolerance_abs) : null;
  const difference = line?.po_price ? Math.abs(Number(line.invoiced_price) - Number(line.po_price)) : null;

  const qtyTone: Tone = beat < 3 || !line ? "idle" : !line.received_qty ? "flag" : line.qty_ok === false ? "danger" : "ok";
  const priceTone: Tone = beat < 4 || !line ? "idle" : line.price_ok === false ? "danger" : "ok";
  const documents = [
    { title: "Invoice", question: "What they bill", qty: line?.invoiced_qty, price: line?.invoiced_price, pricedDoc: true },
    { title: "Purchase order", question: "What we ordered", qty: line?.po_qty, price: line?.po_price, pricedDoc: true },
    { title: "Goods receipt", question: "What arrived", qty: line?.received_qty, price: null, pricedDoc: false },
  ];

  return (
    <>
      <div className="grid grid-cols-3 gap-2">
        {documents.map((doc, i) => (
          <Show key={doc.title} when={beat >= i}>
            <div className="rounded-lg border border-border bg-surface p-2 text-center">
              <div className="text-xs font-semibold">{doc.title}</div>
              <div className="text-[11px] text-muted">{doc.question}</div>
              <div className={`mt-1.5 rounded border py-1 text-sm font-semibold transition-colors duration-500 ${TONES[qtyTone]}`}>
                {doc.qty ? `${count(doc.qty)} pcs` : "Nothing yet"}
              </div>
              <div className={`mt-1 rounded border py-1 text-sm font-semibold transition-colors duration-500 ${TONES[doc.pricedDoc ? priceTone : "idle"]}`}>
                {doc.price ? money(doc.price) : "No price"}
              </div>
            </div>
          </Show>
        ))}
      </div>
      <Show when={beat >= 4} className="text-center text-xs text-muted">
        {difference !== null && limit !== null ? `Price differs by ${money(difference)}. Allowed: up to ${money(limit)}.` : "No order line to compare against."}
      </Show>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1">
        {data.checks.map((check: any, i: number) => {
          const waitingForGoods = held && i === 0;
          const color = waitingForGoods ? "text-flag" : check.passed ? "text-ok" : "text-danger";
          return (
            <Show key={check.label} when={beat >= 5 + i} className={`text-xs ${color}`}>
              {waitingForGoods ? "Ⅱ" : check.passed ? "✓" : "✕"} {check.label}
            </Show>
          );
        })}
      </div>
      <Verdict when={beat >= 10} tone={matched ? "ok" : held ? "flag" : "danger"}>
        {matched
          ? "All checks passed"
          : held
            ? "Goods have not arrived, so payment waits"
            : data.exception_codes.map((code: string) => PROBLEMS[code] ?? code.replaceAll("_", " ")).join(", ")}
      </Verdict>
    </>
  );
}

function AccountScene({ data, beat }: SceneProps) {
  const history: any[] = data.history_examples ?? [];
  return (
    <>
      <div className="grid grid-cols-[1fr_40px_auto] items-center gap-2">
        <div className="flex min-w-0 flex-col gap-1.5">
          <div className="text-xs text-muted">{history.length ? "How this supplier was booked before" : "Source"}</div>
          {history.map((past, i) => (
            <Show key={i} when={beat >= i} from="left">
              <div className="rounded-md border border-border bg-surface px-2 py-1.5 text-xs">
                <div className="truncate">{past.description}</div>
                <div className="font-mono text-muted">account {past.gl_account}</div>
              </div>
            </Show>
          ))}
          {!history.length && <div className="rounded-md border border-border p-2 text-xs">Account on the purchase order</div>}
        </div>
        <svg viewBox="0 0 40 100" className="h-24 w-10" aria-hidden="true">
          {[12, 50, 88].map((y) => (
            <path key={y} d={`M0,${y} C25,${y} 20,50 40,50`} fill="none" stroke="var(--ok)" strokeWidth={2} className={beat >= 2 ? "edge-flow" : "opacity-0"} />
          ))}
        </svg>
        <Show when={beat >= 3}>
          <div className={`rounded-xl border-2 px-4 py-3 text-center ${TONES.ok}`}>
            <div className="text-xs">Account</div>
            <div className="text-3xl font-bold">{data.gl_account ?? "None"}</div>
            {data.cost_center && <div className="font-mono text-xs">{data.cost_center}</div>}
          </div>
        </Show>
      </div>
      <Verdict when={beat >= 4} tone="ok">{data.method_label}</Verdict>
    </>
  );
}

function ApprovalScene({ data, beat }: SceneProps) {
  const amount = Number(data.amount);
  const threshold = Number(data.threshold);
  const over = data.approval_status === "pending_approval";
  return (
    <>
      <div className="text-center text-4xl font-bold">{money(amount)}</div>
      <div className="relative mt-5 h-9 rounded-lg bg-surface-2">
        <div
          className={`h-full rounded-lg transition-[width] duration-[1400ms] ${beat >= 2 && over ? "bg-flag" : "bg-ok"}`}
          style={{ width: beat >= 1 ? `${Math.min(100, (amount / (threshold * 2)) * 100)}%` : "0%" }}
        />
        <div className="absolute -inset-y-2 left-1/2 w-1 bg-foreground" />
        <div className="absolute -top-7 left-1/2 -translate-x-1/2 text-xs whitespace-nowrap">limit {money(threshold)}</div>
      </div>
      <Verdict when={beat >= 3} tone={over ? "flag" : "ok"}>
        {over ? "Over the limit, so a manager must sign" : "Under the limit, so it is approved automatically"}
      </Verdict>
    </>
  );
}

function PostScene({ data, beat }: SceneProps) {
  return (
    <>
      <div className="relative flex h-32 items-center justify-between">
        <div className="rounded-xl border border-border bg-surface p-4 text-sm font-semibold">Agent</div>
        <div className="absolute inset-x-20 top-1/2 border-t-2 border-dashed border-border" />
        <div
          className={`absolute top-1/2 -translate-x-1/2 -translate-y-1/2 rounded border px-2 py-1 text-xs font-semibold transition-[left] duration-1000 ${TONES.ok}`}
          style={{ left: beat === 1 || beat === 2 ? "72%" : "28%" }}
        >
          {beat >= 3 ? "✓ receipt" : money(data.amount)}
        </div>
        <div className={`relative rounded-xl border-2 p-4 text-sm font-semibold ${TONES[beat >= 2 ? "ok" : "idle"]}`}>Mock {data.target_system}</div>
      </div>
      <Verdict when={beat >= 4} tone="ok">Booking reference {data.posting_reference}</Verdict>
    </>
  );
}

function Typed({ text }: { text: string }) {
  const [length, setLength] = useState(0);
  useEffect(() => {
    if (length >= text.length) return;
    // At least 2 characters per tick, more for long notes, so any note finishes typing within about 3 seconds.
    const timer = setTimeout(() => setLength(length + Math.max(2, Math.ceil(text.length / 100))), 30);
    return () => clearTimeout(timer);
  }, [length, text]);
  return <>{text.slice(0, length)}</>;
}

function ExplainScene({ data, beat }: SceneProps) {
  if (!data.exception_summary_de) {
    return <Verdict when tone="flag">The model returned no note this time. The invoice still goes to review.</Verdict>;
  }
  return (
    <>
      <div className="text-xs text-muted">Note to the reviewer, written by the model in German</div>
      <div lang="de" className="rounded-xl rounded-tl-none border border-border bg-surface p-3 text-sm leading-relaxed">
        <Typed text={data.exception_summary_de} />
      </div>
      <Show when={beat >= 5}>
        <div lang="de" className={`rounded-lg border p-3 text-xs ${TONES.flag}`}>
          <b>Nächster Schritt: </b>
          {data.exception_recommended_action_de}
        </div>
      </Show>
    </>
  );
}

export const SCENES: Record<string, (props: SceneProps) => ReactNode> = {
  extract: ExtractScene,
  resolve_vendor: VendorScene,
  validate: MatchScene,
  gl_code: AccountScene,
  approval: ApprovalScene,
  post: PostScene,
  explain: ExplainScene,
};

export function WaitingScene({ node, info }: { node: string; info: InvoiceInfo }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);

  return (
    <>
      {node === "extract" && (
        <div className="h-44 overflow-hidden rounded-lg bg-foreground p-3 font-mono text-[10px] leading-4 text-background">
          {info.document.lines.map((line, i) => (
            <div key={i} className="read-line truncate" style={{ animationDelay: `${i * 0.35}s` }}>
              {line.text}
            </div>
          ))}
        </div>
      )}
      <div className="flex items-center justify-center gap-3 text-sm text-muted">
        <span className="spinner" />
        {["extract", "gl_code", "explain"].includes(node) ? "The AI model is working on it" : "Checking"} · {seconds}s
      </div>
    </>
  );
}

export function ResultScene({ outcome, done, beat }: { outcome: Outcome | null; done: DoneEvent; beat: number }) {
  const manualSeconds = done.manual_minutes_high * 60;
  return (
    <>
      {outcome && (
        <div className={`rounded-xl border-2 p-3 text-center ${TONES[outcome.tone]}`}>
          <div className="text-xl font-bold">{outcome.title}</div>
          <div className="text-xs">{outcome.detail}</div>
        </div>
      )}
      <Show when={beat >= 1} className="flex flex-col gap-1 text-xs">
        <div className="flex justify-between">
          <span>By hand (industry estimate)</span>
          <b>{done.manual_minutes_low}–{done.manual_minutes_high} min</b>
        </div>
        <div className="h-3 rounded bg-muted" />
        <div className="mt-1 flex justify-between">
          <span>This run (measured, before any human review)</span>
          <b className="text-ok">{done.automated_seconds.toFixed(1)} s</b>
        </div>
        <div className="h-3 rounded bg-ok" style={{ width: `${Math.max(1, (done.automated_seconds / manualSeconds) * 100)}%` }} />
      </Show>
      <Show when={beat >= 2} className="grid grid-cols-2 gap-2 text-center">
        <div className="rounded-lg border border-border p-2">
          <div className="text-xl font-bold text-muted">€{done.manual_cost_eur_low}–{done.manual_cost_eur_high}</div>
          <div className="text-[11px] text-muted">by hand, industry estimate</div>
        </div>
        <div className="rounded-lg border border-border p-2">
          <div className="text-xl font-bold text-ok">${done.automated_cost_usd.toFixed(done.automated_cost_usd ? 5 : 2)}</div>
          <div className="text-[11px] text-muted">model API fees only, {done.automated_tokens.toLocaleString("en")} tokens</div>
        </div>
      </Show>
    </>
  );
}
