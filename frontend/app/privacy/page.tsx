"use client";

import { useCallback } from "react";

import { privacy } from "@/lib/arena";
import { sessions } from "@/lib/api";
import { errorText, useLoad } from "@/lib/use-load";

export default function PrivacyPage() {
  const consent = useLoad(useCallback(() => privacy.consent(), []));
  const mine = useLoad(useCallback(() => sessions.list("participant"), []));
  const error = consent.error ?? mine.error;

  async function run(action: () => Promise<unknown>) {
    try {
      await action();
      await Promise.all([consent.reload(), mine.reload()]);
    } catch (err) {
      consent.setError(errorText(err));
    }
  }

  async function download() {
    const data = await privacy.export();
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "my-gd-data.json";
    link.click();
    URL.revokeObjectURL(url);
  }

  const state = consent.data;
  if (!state) return <p className="empty">{error ?? "Loading…"}</p>;

  return (
    <div className="stack" style={{ gap: "1.25rem" }}>
      <header className="page-head">
        <div>
          <h1>Your data</h1>
          <p>What is kept, who sees it, and how to remove it.</p>
        </div>
      </header>
      {error && <div className="alert alert--error">{error}</div>}

      <section className="card stack">
        <h2 className="section-title">Recording</h2>
        <p>
          Your microphone audio and its transcript are recorded to score your discussion. Audio is
          deleted after {state.retention_days} days. Camera video is never analysed.
        </p>
        <button
          type="button"
          className="secondary"
          onClick={() => run(() => (state.recording ? privacy.withdraw("recording") : privacy.grant("recording")))}
        >
          {state.recording ? "Withdraw consent" : "I agree to be recorded"}
        </button>
      </section>

      <section className="card stack">
        <h2 className="section-title">Placement cell</h2>
        <p>Share your skill scores with your college placement cell. Off unless you turn it on.</p>
        <button
          type="button"
          className="secondary"
          onClick={() =>
            run(() => (state.share_readiness ? privacy.withdraw("share_readiness") : privacy.grant("share_readiness")))
          }
        >
          {state.share_readiness ? "Stop sharing" : "Share my readiness"}
        </button>
      </section>

      <section className="card stack">
        <h2 className="section-title">Export and delete</h2>
        <button type="button" className="secondary" onClick={() => run(download)}>
          Download my data
        </button>
        <ul className="detail-list">
          {(mine.data ?? []).map((s) => (
            <li key={s.id}>
              <span>{s.topic}</span>
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  if (window.confirm("Delete your data from this session? This cannot be undone.")) {
                    void run(() => privacy.deleteSession(s.id));
                  }
                }}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
