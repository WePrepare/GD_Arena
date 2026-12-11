"use client";

import { useRouter } from "next/navigation";
import { useCallback, useState } from "react";

import { coaching, SKILL_NAMES } from "@/lib/arena";
import { errorText, useLoad } from "@/lib/use-load";

const LEVELS = ["beginner", "intermediate", "advanced"];

export default function CoachPage() {
  const router = useRouter();
  const [level, setLevel] = useState("intermediate");
  const [busy, setBusy] = useState(false);
  const { data, error, setError } = useLoad(useCallback(() => coaching.profile(level), [level]));

  async function start(drillId?: string) {
    setBusy(true);
    try {
      const session = await coaching.start(level, drillId);
      router.push(`/practice/${session.id}`);
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  }

  if (!data) return <p className="empty">{error ?? "Loading…"}</p>;
  const { plan, skills, drills } = data;
  const open = drills.filter((d) => d.status === "open");

  return (
    <div className="stack" style={{ gap: "1.25rem" }}>
      <header className="page-head">
        <div>
          <h1>Coach</h1>
          <p>One thing to work on at a time.</p>
        </div>
      </header>
      {error && <div className="alert alert--error">{error}</div>}

      <section className="card stack">
        <h2 className="section-title">Next session</h2>
        <p>{plan.why}</p>
        <p className="meta">
          {plan.minutes} minutes, {plan.panel_size} AI participants, {plan.pressure}
        </p>
        <label>
          Hardest level you want{" "}
          <select value={level} onChange={(e) => setLevel(e.target.value)}>
            {LEVELS.map((l) => (
              <option key={l}>{l}</option>
            ))}
          </select>
        </label>
        <button type="button" disabled={busy} onClick={() => start()}>
          Start
        </button>
      </section>

      {open.map((drill) => (
        <section className="card stack" key={drill.id}>
          <h2 className="section-title">Drill: {SKILL_NAMES[drill.skill] ?? drill.skill}</h2>
          <p>{drill.instructions}</p>
          <p className="meta">Pass mark {drill.pass_mark} out of 10</p>
          <button type="button" className="secondary" disabled={busy} onClick={() => start(drill.id)}>
            Do this drill
          </button>
        </section>
      ))}

      <section className="card">
        <h2 className="section-title">Skills</h2>
        <ul className="detail-list">
          {Object.entries(SKILL_NAMES).map(([key, name]) => (
            <li key={key}>
              <span>{name}</span>
              <strong>{skills[key]?.score != null ? `${skills[key].score} / 10` : "not measured yet"}</strong>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
