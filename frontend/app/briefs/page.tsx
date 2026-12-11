"use client";

import { useCallback, useState } from "react";

import { type Brief, briefs } from "@/lib/arena";
import { errorText, useLoad } from "@/lib/use-load";

export default function BriefsPage() {
  const list = useLoad(useCallback(() => briefs.list(), []));
  const [topic, setTopic] = useState("");

  async function run(action: () => Promise<unknown>) {
    try {
      await action();
      await list.reload();
    } catch (err) {
      list.setError(errorText(err));
    }
  }

  return (
    <div className="stack" style={{ gap: "1.25rem" }}>
      <header className="page-head">
        <div>
          <h1>Fact briefs</h1>
          <p>AI participants may quote figures only from a brief you have approved.</p>
        </div>
      </header>
      {list.error && <div className="alert alert--error">{list.error}</div>}
      <form
        className="card row row--wrap"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            await briefs.draft(topic);
            setTopic("");
          });
        }}
      >
        <input required minLength={5} placeholder="Topic" aria-label="Topic" value={topic} onChange={(e) => setTopic(e.target.value)} />
        <button type="submit">Draft a brief</button>
      </form>
      {(list.data ?? []).map((brief) => (
        <Review key={brief.id + brief.status} brief={brief} onApprove={(facts) => run(() => briefs.approve(brief.id, facts))} />
      ))}
    </div>
  );
}

function Review({ brief, onApprove }: { brief: Brief; onApprove: (facts: string) => void }) {
  const [facts, setFacts] = useState(brief.facts);
  return (
    <section className="card stack">
      <h2 className="section-title">
        {brief.topic} <span className="badge">{brief.status}</span>
      </h2>
      <textarea rows={8} aria-label="Facts" value={facts} onChange={(e) => setFacts(e.target.value)} />
      <button type="button" className="secondary" onClick={() => onApprove(facts)}>
        Approve these facts
      </button>
    </section>
  );
}
