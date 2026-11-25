import type { Outcome, Scene } from "@/lib/demo";

type Stop = { x: number; y: number; label: string; icon: string; color?: string };

const STOPS: Record<string, Stop> = {
  invoice: { x: 55, y: 45, label: "Invoice", icon: "↓" },
  extract: { x: 175, y: 45, label: "Read", icon: "1" },
  resolve_vendor: { x: 305, y: 45, label: "Supplier", icon: "2" },
  validate: { x: 435, y: 45, label: "Compare", icon: "3" },
  gl_code: { x: 565, y: 45, label: "Account", icon: "4" },
  approval: { x: 695, y: 45, label: "Approve", icon: "5" },
  post: { x: 820, y: 45, label: "Book", icon: "6" },
  posted: { x: 940, y: 45, label: "Done", icon: "✓", color: "var(--ok)" },
  hold: { x: 365, y: 135, label: "On hold", icon: "Ⅱ", color: "var(--flag)" },
  explain: { x: 505, y: 135, label: "Explain", icon: "?", color: "var(--danger)" },
  review: { x: 655, y: 135, label: "Human review", icon: "!", color: "var(--danger)" },
  signoff: { x: 820, y: 135, label: "Manager sign-off", icon: "✎", color: "var(--flag)" },
};

const EDGES = [
  ["invoice", "extract"],
  ["extract", "resolve_vendor"],
  ["resolve_vendor", "validate"],
  ["validate", "gl_code"],
  ["gl_code", "approval"],
  ["approval", "post"],
  ["post", "posted"],
  ["validate", "hold"],
  ["validate", "explain"],
  ["explain", "review"],
  ["approval", "signoff"],
];

export function FlowRail({
  scenes,
  step,
  outcome,
  onSelect,
}: {
  scenes: Scene[];
  step: number;
  outcome: Outcome | null;
  onSelect: (step: number) => void;
}) {
  const keys = scenes.map((s) => (s.key === "result" ? (outcome?.terminal ?? "review") : s.key));
  const path = ["invoice", ...keys.slice(0, step + 1)];
  const current = path[path.length - 1];
  const token = STOPS[current] ?? STOPS.invoice;

  return (
    <svg viewBox="0 0 1000 180" className="h-full w-full" role="img" aria-label="Invoice pipeline with branches to human queues">
      {EDGES.map(([from, to]) => {
        const a = STOPS[from];
        const b = STOPS[to];
        const index = path.indexOf(to);
        const taken = index > 0 && path[index - 1] === from;
        const d = a.y === b.y ? `M${a.x + 20},${a.y} H${b.x - 20}` : `M${a.x},${a.y + 20} C${a.x},${a.y + 65} ${b.x},${b.y - 65} ${b.x},${b.y - 20}`;
        return (
          <path
            key={`${from}-${to}`}
            d={d}
            fill="none"
            stroke={taken ? (b.color ?? "var(--ok)") : "var(--border)"}
            strokeWidth={taken ? 3.5 : 2}
            className={taken && to === current ? "edge-flow" : undefined}
          />
        );
      })}

      {Object.entries(STOPS).map(([key, stop]) => {
        const visited = path.includes(key);
        const active = key === current;
        const target = keys.indexOf(key);
        const color = stop.color ?? (active ? "var(--foreground)" : "var(--ok)");
        return (
          <g key={key} onClick={target >= 0 ? () => onSelect(target) : undefined} className={target >= 0 ? "cursor-pointer" : undefined}>
            {active && <circle cx={stop.x} cy={stop.y} r={20} fill={color} className="halo" />}
            <circle cx={stop.x} cy={stop.y} r={19} fill={visited ? color : "var(--surface-2)"} />
            <text x={stop.x} y={stop.y + 6} textAnchor="middle" fontSize={16} fontWeight={700} fill={visited ? "white" : "var(--muted)"}>
              {stop.icon}
            </text>
            <text x={stop.x} y={stop.y + 38} textAnchor="middle" fontSize={16} fontWeight={active ? 700 : 400} fill={visited ? "var(--foreground)" : "var(--muted)"}>
              {stop.label}
            </text>
          </g>
        );
      })}

      {scenes.length > 0 && (
        <g className="token" style={{ transform: `translate(${token.x + 12}px, ${token.y - 40}px)` }}>
          <path d="M0,0 H16 L24,8 V30 H0 Z" fill="white" stroke="var(--foreground)" strokeWidth={2} />
          <path d="M5,12 H18 M5,18 H18 M5,24 H13" stroke="var(--muted)" strokeWidth={2} />
        </g>
      )}
    </svg>
  );
}
