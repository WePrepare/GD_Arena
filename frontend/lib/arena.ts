// Calls for coaching, privacy, booking, the placement view and fact briefs.

import { request } from "./api";
import type { EntryMoment, GDSession } from "./types";

export interface Drill {
  id: string;
  skill: string;
  instructions: string;
  pass_mark: number;
  status: string;
  result: number | null;
}

export interface Coaching {
  focus?: string;
  focus_name?: string;
  moments?: EntryMoment[];
  drill?: { id: string | null; instructions: string; pass_mark: number; minutes: number };
  can_retry?: boolean;
}

export interface SkillProfile {
  skills: Record<string, { score: number | null; sessions: number }>;
  plan: { focus: string | null; why: string; pressure: string; minutes: number; panel_size: number };
  drills: Drill[];
}

export interface Attempt {
  turns: number;
  first_spoke_after: number | null;
  lines: { at: number; speaker: string; you: boolean; text: string }[];
}

export const SKILL_NAMES: Record<string, string> = {
  entering: "Getting in",
  adding: "Adding new points",
  building: "Building on others",
  giving_way: "Giving way",
  steering: "Steering",
  closing: "Closing",
};

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body, auth: true });
const get = <T>(path: string) => request<T>(path, { auth: true });

export const coaching = {
  profile: (level: string) => get<SkillProfile>(`/api/v1/coaching/profile?level=${level}`),
  start: (level: string, drillId?: string) =>
    post<GDSession>("/api/v1/coaching/start", { level, drill_id: drillId }),
  retry: (sessionId: string, seconds: number) =>
    post<GDSession>(`/api/v1/coaching/sessions/${sessionId}/retry`, { seconds }),
  compare: (sessionId: string) =>
    get<{ from_seconds: number; first: Attempt; retry: Attempt }>(
      `/api/v1/coaching/sessions/${sessionId}/compare`,
    ),
};

export interface ConsentState {
  version: string;
  required: boolean;
  retention_days: number;
  recording: boolean;
  share_readiness: boolean;
}

export const privacy = {
  consent: () => get<ConsentState>("/api/v1/privacy/consent"),
  grant: (kind: "recording" | "share_readiness", sessionId?: string) =>
    post<void>("/api/v1/privacy/consent", { kind, session_id: sessionId }),
  withdraw: (kind: "recording" | "share_readiness") =>
    request<void>(`/api/v1/privacy/consent/${kind}`, { method: "DELETE", auth: true }),
  export: () => get<Record<string, unknown>>("/api/v1/privacy/export"),
  deleteSession: (id: string) =>
    request<{ deleted: string }>(`/api/v1/privacy/sessions/${id}`, { method: "DELETE", auth: true }),
  review: (id: string, reason: string) =>
    post<{ evaluation_version: number }>(`/api/v1/privacy/sessions/${id}/re-evaluation`, { reason }),
};

export interface Slot {
  id: string;
  starts_at: string;
  seats: number;
  booked: number;
  mine: boolean;
}

export const slots = {
  list: () => get<Slot[]>("/api/v1/slots"),
  create: (body: { starts_at: string; seats: number; topic: string }) =>
    post<{ id: string }>("/api/v1/slots", body),
  book: (id: string) => post<void>(`/api/v1/slots/${id}/book`),
};

export interface PlacementView {
  students: { name: string; sessions: number; skills: Record<string, number | null> }[];
  rooms: {
    rooms: number;
    average_largest_floor_share: number | null;
    average_ideas_taken_up: number | null;
  };
}

export const placement = { view: () => get<PlacementView>("/api/v1/placement") };

export interface Brief {
  id: string;
  topic: string;
  facts: string;
  status: string;
}

export const briefs = {
  list: () => get<Brief[]>("/api/v1/briefs"),
  draft: (topic: string) => post<Brief>("/api/v1/briefs", { topic }),
  approve: (id: string, facts: string) =>
    request<Brief>(`/api/v1/briefs/${id}`, { method: "PUT", body: { facts }, auth: true }),
};
