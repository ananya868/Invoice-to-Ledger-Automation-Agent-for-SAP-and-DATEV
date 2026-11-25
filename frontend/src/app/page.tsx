"use client";

import { useState } from "react";
import { FlowRail } from "@/components/FlowRail";
import { IntroCard } from "@/components/IntroCard";
import { InvoicePaper } from "@/components/InvoicePaper";
import { ResultScene, SCENES, WaitingScene } from "@/components/Scenes";
import { SCENARIOS, STEPS, getOutcome } from "@/lib/demo";
import { usePlayer } from "@/lib/usePlayer";
import { useVideoDirector } from "@/lib/useVideoDirector";

const CONTROL = "rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-semibold disabled:opacity-35";

export default function Home() {
  const [scenario, setScenario] = useState(SCENARIOS[0].key);
  const player = usePlayer();
  const video = useVideoDirector(player.present, setScenario);
  const { info, events, done, running, failure, scenes, scene, step, beat, lastBeat, waiting, hasNext, playing, speed } = player;

  const outcome = getOutcome(events);
  const Body = scene ? SCENES[scene.key] : undefined;
  const meta = scene ? STEPS[scene.key] : undefined;
  const finished = !!done && !hasNext && beat === lastBeat;

  return (
    <main className="flex h-dvh flex-col gap-2 overflow-hidden px-4 py-3">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2">
        <h1 className="text-lg font-semibold">From invoice to booking, live</h1>
        <div className="flex flex-wrap items-center gap-1.5">
          {SCENARIOS.map((s) => (
            <button
              key={s.key}
              disabled={running}
              aria-pressed={scenario === s.key}
              onClick={() => setScenario(s.key)}
              className={`rounded-full border px-3 py-1 text-xs disabled:opacity-50 ${scenario === s.key ? "border-foreground bg-surface font-semibold" : "border-border"}`}
            >
              {s.label}
            </button>
          ))}
          <button
            disabled={running}
            onClick={() => player.run(scenario)}
            className="rounded-full bg-foreground px-4 py-1 text-xs font-semibold text-background disabled:opacity-50"
          >
            {running ? "Running…" : "▶ Run"}
          </button>
        </div>
      </header>

      <div className="h-[clamp(76px,20dvh,180px)] shrink-0">
        <FlowRail scenes={info ? scenes : []} step={step} outcome={outcome} onSelect={player.goTo} />
      </div>

      {failure && <div role="alert" className="shrink-0 rounded-md bg-danger-soft px-3 py-2 text-xs text-danger">{failure}</div>}
      {video.error && <div role="alert" className="shrink-0 rounded-md bg-danger-soft px-3 py-2 text-xs text-danger">Video mode: {video.error}</div>}

      {video.phase === "intro" ? (
        <IntroCard cues={video.intro.cues} />
      ) : info ? (
        <section className="mx-auto grid min-h-0 w-full max-w-6xl flex-1 grid-cols-[minmax(0,9fr)_minmax(0,11fr)] gap-4 overflow-hidden rounded-2xl border border-border bg-surface-2/60 p-4">
          <div className="flex min-h-0 min-w-0 flex-col justify-center gap-2">
            <InvoicePaper key={info.invoice_number} info={info} scene={scene} beat={beat} waiting={waiting} />
            <p className="text-center text-[11px] text-muted">{info.description}</p>
          </div>

          {scene && meta && (
            <div key={`${step}-${scene.key}`} aria-live="polite" className="scene-in flex min-h-0 min-w-0 flex-col gap-2 overflow-x-hidden overflow-y-auto">
              <div className="shrink-0">
                <div className="flex items-baseline justify-between gap-2">
                  <h2 className="text-xl font-semibold">{meta.title}</h2>
                  {scene.event && (
                    <span className="shrink-0 text-[11px] text-muted">
                      took {scene.event.node_seconds < 0.1 ? "under 0.1" : scene.event.node_seconds.toFixed(1)}s
                      {scene.event.llm_calls ? " · AI" : " · no AI"}
                    </span>
                  )}
                </div>
                <p className="text-xs text-muted">{meta.plain}</p>
              </div>
              <div className="my-auto flex flex-col gap-2 py-1">
                {waiting && <WaitingScene node={scene.key} info={info} />}
                {scene.event && Body && <Body data={scene.event.data} beat={beat} info={info} />}
                {scene.key === "result" && done && <ResultScene outcome={outcome} done={done} beat={beat} />}
              </div>
            </div>
          )}
        </section>
      ) : (
        <section className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 text-center text-muted">
          <p className="text-xl font-semibold text-foreground">{running ? "An invoice is arriving…" : video.enabled ? "Preparing the video…" : "Pick an invoice and press Run"}</p>
          <p className="text-sm">You will see it being read, checked against the order and delivery, and booked or sent to a person.</p>
        </section>
      )}

      <footer className={`flex shrink-0 ${video.enabled ? "invisible" : ""} flex-wrap items-center justify-center gap-1.5`}>
        <button className={CONTROL} disabled={!info || step === 0} onClick={() => player.goTo(step - 1)}>← Back</button>
        <button className={CONTROL} disabled={!info} onClick={() => (finished ? player.replay() : player.setPlaying(!playing))}>
          {finished ? "↺ Replay" : playing ? "Pause" : "Play"}
        </button>
        <button className={CONTROL} disabled={!info || !hasNext} onClick={() => player.goTo(step + 1)}>Next →</button>
        <button className={CONTROL} onClick={() => player.setSpeed(speed === 1 ? 2 : speed === 2 ? 0.5 : 1)}>Speed {speed}×</button>
        <span className="text-[11px] text-muted">Real pipeline run. Playback is slowed so you can follow it.</span>
      </footer>
    </main>
  );
}
