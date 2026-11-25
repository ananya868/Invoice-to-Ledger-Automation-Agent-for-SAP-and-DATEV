"use client";

import { useEffect, useState } from "react";

/** Opening screen of the demo video. Each item appears when the voiceover reaches it. */
export function IntroCard({ cues }: { cues: number[] }) {
  const [shown, setShown] = useState(1);

  useEffect(() => {
    const timers = cues.map((ms, i) => window.setTimeout(() => setShown(i + 2), ms));
    return () => timers.forEach(clearTimeout);
  }, [cues]);

  const visible = (i: number) => (shown > i ? "scene-in" : "invisible");
  const steps = ["AI reads and understands the invoice", "The company's own rules check the money", "Every step is recorded"];

  return (
    <section className="flex min-h-0 flex-1 flex-col items-center justify-center gap-6 text-center">
      <h2 className="text-3xl font-semibold">Supplier invoices, checked and booked automatically</h2>
      <div className="grid w-full max-w-3xl grid-cols-2 gap-4">
        <div className={`rounded-2xl border border-border bg-surface p-5 ${visible(0)}`}>
          <div className="text-sm text-muted">Checked by hand</div>
          <div className="text-4xl font-bold text-muted">~10 min</div>
          <div className="text-xs text-muted">per invoice (industry estimate)</div>
        </div>
        <div className={`rounded-2xl border-2 border-ok bg-surface p-5 ${visible(1)}`}>
          <div className="text-sm text-muted">This system</div>
          <div className="text-4xl font-bold text-ok">under 5 s</div>
          <div className="text-xs text-muted">per invoice (measured)</div>
        </div>
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        {steps.map((text, i) => (
          <span key={text} className={`rounded-full border border-border bg-surface px-4 py-2 text-sm font-medium ${visible(i + 2)}`}>
            {text}
          </span>
        ))}
      </div>
    </section>
  );
}
