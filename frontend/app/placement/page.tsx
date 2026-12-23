"use client";

import { useCallback } from "react";

import { placement, SKILL_NAMES } from "@/lib/arena";
import { useLoad } from "@/lib/use-load";

const percent = (v: number | null) => (v == null ? "not enough data" : `${Math.round(v * 100)}%`);

export default function PlacementPage() {
  const { data, error } = useLoad(useCallback(() => placement.view(), []));
  if (!data) return <p className="empty">{error ?? "Loading…"}</p>;

  return (
    <div className="stack" style={{ gap: "1.25rem" }}>
      <header className="page-head">
        <div>
          <h1>Batch readiness</h1>
          <p>Only students who chose to share appear. Listed by name, never ranked.</p>
        </div>
      </header>

      <section className="card">
        <h2 className="section-title">Rooms</h2>
        <ul className="detail-list">
          <li>
            <span>Discussions evaluated</span>
            <strong>{data.rooms.rooms}</strong>
          </li>
          <li>
            <span>Average share of the most talkative person</span>
            <strong>{percent(data.rooms.average_largest_floor_share)}</strong>
          </li>
          <li>
            <span>Ideas that others took up</span>
            <strong>{percent(data.rooms.average_ideas_taken_up)}</strong>
          </li>
        </ul>
      </section>

      <section className="card" style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>
              <th>Student</th>
              <th>Sessions</th>
              {Object.values(SKILL_NAMES).map((n) => (
                <th key={n}>{n}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.students.map((s, i) => (
              <tr key={i}>
                <td>{s.name}</td>
                <td>{s.sessions}</td>
                {Object.keys(SKILL_NAMES).map((k) => (
                  <td key={k}>{s.skills[k] ?? "-"}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
