"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { type Attempt, type Coaching, coaching, privacy, SKILL_NAMES } from "@/lib/arena";
import { errorText } from "@/lib/use-load";

type Skills = Record<string, { score: number | null; basis: string }>;

export function CoachingCard({ sessionId, body }: { sessionId: string; body: unknown }) {
  const router = useRouter();
  const { skills, coaching: plan } = body as { skills?: Skills; coaching?: Coaching };
  const [message, setMessage] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [compare, setCompare] = useState<{ first: Attempt; retry: Attempt } | null>(null);

  useEffect(() => {
    // Only a retried session has something to compare with.
    coaching.compare(sessionId).then(setCompare).catch(() => setCompare(null));
  }, [sessionId]);

  const retry = useCallback(
    async (seconds: number) => {
      try {
        const next = await coaching.retry(sessionId, seconds);
        router.push(`/practice/${next.id}`);
      } catch (err) {
        setMessage(errorText(err));
      }
    },
    [router, sessionId],
  );

  return (
    <div className="stack no-print" style={{ gap: "1.25rem" }}>
      {plan?.focus && (
        <section className="card stack">
          <h2 className="section-title">Work on next: {plan.focus_name}</h2>
          <p>{plan.drill?.instructions}</p>
          {plan.moments?.map((m) => (
            <div key={m.seconds} className="row row--between row--wrap">
              <span>
                {m.timestamp} {m.speaker}: “{m.quote || m.line}”
              </span>
              {plan.can_retry && (
                <button type="button" className="secondary" onClick={() => retry(m.seconds)}>
                  Retry this moment
                </button>
              )}
            </div>
          ))}
          <button type="button" onClick={() => router.push("/coach")}>
            Go to the drill
          </button>
        </section>
      )}

      {skills && (
        <section className="card">
          <h2 className="section-title">Skills in this discussion</h2>
          <ul className="detail-list">
            {Object.entries(skills).map(([key, skill]) => (
              <li key={key}>
                <span>
                  {SKILL_NAMES[key] ?? key}
                  <span className="meta"> {skill.basis}</span>
                </span>
                <strong>{skill.score == null ? "not enough evidence" : `${skill.score} / 10`}</strong>
              </li>
            ))}
          </ul>
        </section>
      )}

      {compare && (
        <section className="card">
          <h2 className="section-title">First attempt and retry</h2>
          <div className="row row--wrap" style={{ alignItems: "flex-start" }}>
            {([["First", compare.first], ["Retry", compare.retry]] as const).map(([name, attempt]) => (
              <div key={name} style={{ flex: "1 1 18rem" }}>
                <h3>{name}</h3>
                <p className="meta">
                  {attempt.turns === 0
                    ? "You did not come in."
                    : `You came in after ${attempt.first_spoke_after} seconds.`}
                </p>
                {attempt.lines.map((line) => (
                  <p key={line.at}>
                    <strong>{line.speaker}:</strong> {line.text}
                  </p>
                ))}
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="card stack">
        <h2 className="section-title">Disagree with a score?</h2>
        <textarea rows={2} aria-label="Why" placeholder="What seems wrong?" value={reason} onChange={(e) => setReason(e.target.value)} />
        <button
          type="button"
          className="secondary"
          disabled={reason.trim().length < 5}
          onClick={async () => {
            try {
              const result = await privacy.review(sessionId, reason);
              setMessage(`A second evaluation (version ${result.evaluation_version}) has started.`);
            } catch (err) {
              setMessage(errorText(err));
            }
          }}
        >
          Ask for a re-evaluation
        </button>
        {message && <p className="meta">{message}</p>}
      </section>
    </div>
  );
}
