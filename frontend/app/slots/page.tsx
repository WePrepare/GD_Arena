"use client";

import { useCallback, useState } from "react";

import { slots } from "@/lib/arena";
import { useAuth } from "@/lib/auth-context";
import { errorText, useLoad } from "@/lib/use-load";

export default function SlotsPage() {
  const { user } = useAuth();
  const list = useLoad(useCallback(() => slots.list(), []));
  const [form, setForm] = useState({ starts_at: "", seats: 5, topic: "" });
  const organiser = user != null && user.role !== "candidate";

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
          <h1>Booked discussions</h1>
          <p>The room opens five minutes before. Empty seats are filled by AI participants.</p>
        </div>
      </header>
      {list.error && <div className="alert alert--error">{list.error}</div>}

      {organiser && (
        <form
          className="card row row--wrap"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => slots.create({ ...form, starts_at: new Date(form.starts_at).toISOString() }));
          }}
        >
          <input
            type="datetime-local"
            required
            aria-label="Starts at"
            value={form.starts_at}
            onChange={(e) => setForm({ ...form, starts_at: e.target.value })}
          />
          <input
            type="number"
            min={2}
            max={8}
            aria-label="Seats in a room"
            value={form.seats}
            onChange={(e) => setForm({ ...form, seats: Number(e.target.value) })}
          />
          <input
            required
            minLength={5}
            placeholder="Topic"
            aria-label="Topic"
            value={form.topic}
            onChange={(e) => setForm({ ...form, topic: e.target.value })}
          />
          <button type="submit">Add slot</button>
        </form>
      )}

      <section className="card">
        {list.data?.length === 0 && <p className="empty">No open slots.</p>}
        <ul className="detail-list">
          {(list.data ?? []).map((slot) => (
            <li key={slot.id}>
              <span>
                {new Date(slot.starts_at).toLocaleString()} · {slot.booked} booked
              </span>
              <button type="button" className="secondary" disabled={slot.mine} onClick={() => run(() => slots.book(slot.id))}>
                {slot.mine ? "Booked" : "Book"}
              </button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
