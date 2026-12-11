"use client";

/**
 * The live discussion room (FR-08 – FR-12).
 *
 * Three independent things happen on this page, and they are deliberately not
 * coupled:
 *
 * 1. **Media** — WebRTC audio/video through LiveKit.
 * 2. **Control** — the WebSocket: timer, roster, readiness, session lifecycle.
 * 3. **Recording** — microphone windows uploaded for transcription.
 *
 * If the upload path breaks, the discussion continues and the failure is shown
 * without interrupting anyone. If the control socket drops, it reconnects. That
 * is claude.md invariant 1 as the user experiences it.
 */

import { useParams, useRouter } from "next/navigation";  // read the id; move to the report
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ArenaHeader,
  FloorBars,
  hueFor,
  IdeasStrip,
  MeetButton,
  Notices,
  RoundTable,
  type SeatInfo,
} from "@/app/immersive/parts";  // room building blocks
import { Icon, type IconName } from "@/app/icons";  // icon set
import { ObserverCard } from "@/app/observer-card";  // live Observer notes tab
import { ApiError, sessions } from "@/lib/api";  // session calls and error type
import { useAuth } from "@/lib/auth-context";  // current user
import { useDuck } from "@/lib/use-duck";
import { useMediaRoom } from "@/lib/use-media-room";  // LiveKit room + recording hook
import { useAgentVoicesMuted } from "@/lib/agent-audio";  // mute AI voices
import { useSessionSocket } from "@/lib/use-session-socket";  // control-plane WebSocket hook
import type { GDSession, MediaToken, TranscriptOut } from "@/lib/types";

/**
 * The live group discussion: round table, video strip, controls, live transcript, people and
 * Observer tabs.
 */
export default function RoomPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { user } = useAuth();

  const [session, setSession] = useState<GDSession | null>(null);
  const [credentials, setCredentials] = useState<MediaToken | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);
  const [tab, setTab] = useState<"transcript" | "people" | "observer">("transcript");
  const [notes, setNotes] = useNotes(id);
  const feedRef = useRef<HTMLDivElement | null>(null);

  const socket = useSessionSocket(id ?? null);
  const [voicesMuted, setVoicesMuted] = useAgentVoicesMuted();

  /** Load the session row (returns it so callers can use it immediately). */
  const load = useCallback(async () => {
    try {
      const loaded = await sessions.get(id);
      setSession(loaded);
      return loaded;
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "could not load the session");
      return null;
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  // The media room only opens once the session is past the lobby.
  useEffect(() => {
    if (!session) return;
    if (credentials) return;
    if (session.state !== "STARTING" && session.state !== "LIVE") return;
    sessions
      .mediaToken(id)
      .then(setCredentials)
      .catch((err) =>
        setError(err instanceof ApiError ? err.message : "could not join the media room"),
      );
  }, [session, credentials, id]);

  const phase = socket.timer?.phase ?? "waiting";
  const isLive = phase === "discussion";
  // Recording starts only once the discussion clock is running: preparation is
  // not part of the transcript.
  const startedAt = isLive ? 0 : null;

  // A host who never joined as a candidate watches the discussion: they are
  // not in the transcript, so they publish nothing and record nothing.
  const observing = credentials?.identity === "HOST";

  const media = useMediaRoom(id ?? null, credentials, {
    video: session?.video_required ?? true,
    // With AI seats the panel worker records the room, so the browser uploads nothing.
    startedAt: observing || session?.fill_with_ai ? null : startedAt,
    publish: !observing,
  });

  // Live transcript: fetched once the discussion is running, then refetched
  // whenever the server announces a newly transcribed window.
  useDuck(Boolean(session?.fill_with_ai) && !observing && isLive);

  // The panel is cast when the room opens, after the session was first loaded.
  const caption = media.caption;
  useEffect(() => {
    if (!caption || !session) return;
    const known = [...(session.ai_seats ?? []), ...session.participants.map((p) => ({ label: p.candidate_label }))];
    if (!known.some((s) => s.label === caption.label)) void load();
  }, [caption, session, load]);

  const [transcript, setTranscript] = useState<TranscriptOut | null>(null);
  const latestFrame = socket.events[0];
  useEffect(() => {
    if (!isLive) return;
    if (transcript && !session?.fill_with_ai && latestFrame?.type !== "TRANSCRIPT_APPENDED") return;
    sessions
      .transcript(id)
      .then(setTranscript)
      .catch(() => {}); // Display-only; the report shows the full transcript later.
  }, [isLive, latestFrame, caption, id]);

  // Keep the feed pinned to the newest line.
  const lineCount = transcript?.lines.length ?? 0;
  useEffect(() => {
    if (feedRef.current) feedRef.current.scrollTop = feedRef.current.scrollHeight;
  }, [lineCount, tab]);

  // When the session ends, everyone moves to the report together.
  useEffect(() => {
    const state = socket.sessionState ?? session?.state;
    if (state === "ENDED" || state === "EVALUATING" || state === "COMPLETED") {
      router.push(`/report/${id}`);
    }
  }, [socket.sessionState, session?.state, id, router]);

  const isHost = session != null && user != null && session.host_id === user.id;

  /** Host: end the discussion and open the report. */
  async function endSession() {
    setEnding(true);
    try {
      await sessions.end(id);
      router.push(`/report/${id}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "could not end the session");
      setEnding(false);
    }
  }

  if (!session) return <p className="empty">{error ?? "Joining…"}</p>;

  const timer = socket.timer;
  const topic = socket.topic?.released ? socket.topic.topic : session.topic;
  const roster = socket.lobby?.participants ?? session.participants;

  const hasVideo = !observing || media.remotes.length > 0;
  // One seat per participant; speaking comes from the control socket or LiveKit.
  const seats: SeatInfo[] = roster.map((participant) => {
    const speaking =
      socket.speaking.includes(participant.candidate_label) ||
      media.activeSpeakers.includes(participant.candidate_label);
    const isAI = participant.display_name.endsWith("(AI)");
    return {
      label: participant.candidate_label,
      name: participant.display_name.replace(/\s*\(AI\)$/, ""),
      you: participant.candidate_label === socket.you,
      badge: isAI ? "AI" : undefined,
      speaking,
      muted: participant.candidate_label === socket.you ? !media.micEnabled : undefined,
      strikes: socket.penalties[participant.candidate_label]?.interruptions,
      away: participant.state === "DISCONNECTED",
      sub: participant.state === "DISCONNECTED" ? "away" : "listening",
    };
  });
  for (const ai of session.ai_seats ?? []) {
    if (media.leftSeats.includes(ai.label)) continue;
    seats.push({
      label: ai.label,
      name: ai.name,
      you: false,
      badge: "AI",
      speaking: caption?.label === ai.label && media.activeSpeakers.length > 0,
      sub: "listening",
    });
  }
  const names = new Map(seats.map((s) => [s.label, s.name]));
  const nameOf = (label: string) => names.get(label) ?? label;

  const lines = transcript?.lines ?? [];
  const latest = lines[lines.length - 1];
  const myPenalty = socket.you ? socket.penalties[socket.you]?.penalty : undefined;

  return (
    <div className="arena">
      <ArenaHeader
        topic={topic}
        phaseLabel={phase === "preparation" ? "Preparation" : isLive ? "Live" : phase}
        live={isLive}
        seconds={timer?.seconds_remaining ?? 0}
        duration={timer?.duration_seconds ?? 0}
        warn={timer?.warning}
        right={
          <>
            {!observing && isLive && (myPenalty ?? 0) > 0 && (
              <span className="arena-phase" title="Interruption penalty so far">
                <i style={{ background: "var(--hot)" }} />
                Interruptions: −{myPenalty}
              </span>
            )}
            {isHost && (
              <button type="button" className="arena-btn arena-btn--danger" onClick={endSession} disabled={ending}>
                {ending ? "Ending…" : "End discussion"}
              </button>
            )}
          </>
        }
      />

      <div className="room-grid">
        <div className="room-main">
          <RoundTable
            seats={seats}
            selfVideo={!observing ? { on: media.cameraEnabled, videoRef: media.localVideoRef } : undefined}
            centre={
              caption ? (
                <>
                  <span className="caption-who">{nameOf(caption.label)}</span>
                  <span className="caption-now" aria-live="polite">{caption.text}</span>
                </>
              ) : latest ? (
                <>
                  <span className="caption-who">{nameOf(latest.candidate_label)}</span>
                  <span className="caption-now">{latest.text}</span>
                </>
              ) : (
                <span>
                  {observing
                    ? "You are hosting: watching, not recorded or evaluated."
                    : isLive
                      ? "Nobody has spoken yet."
                      : "The discussion opens when preparation ends."}
                </span>
              )
            }
          />
          {media.inner && (
            <p className="alert alert--ok" role="status">
              Fishbowl:{" "}
              {socket.you && media.inner.includes(socket.you)
                ? "you are in the middle now. Speak."
                : `listen for now. In the middle: ${media.inner.map(nameOf).join(", ")}.`}
            </p>
          )}
          <Notices notices={socket.notices} nameOf={nameOf} />
          <IdeasStrip ideas={socket.ideas} />
          {(isLive || Object.keys(socket.floor).length > 0) && (
            <FloorBars floor={media.floor ?? socket.floor} order={seats.map((s) => s.label)} nameOf={nameOf} />
          )}
          {session.fill_with_ai && !observing && isLive && <TypeOrRaise send={media.send} />}

          {error && <div className="alert alert--error">{error}</div>}
          {/* A watching host publishes nothing, so a missing media server (e.g. no
              LiveKit when running without Docker) is not their problem to see. */}
          {media.error && !observing && <div className="alert alert--error">Media: {media.error}</div>}
          {media.uploadError && !observing && (
            <div className="alert alert--error">
              Transcription upload failed ({media.uploadError}). The discussion is unaffected — the
              audio is retried server-side.
            </div>
          )}

          <div id="remote-media" className="video-remote" hidden />

          <div className="meet-bar">
            {!observing && hasVideo && (
              <>
                <ControlButton
                  icon={media.micEnabled ? "mic" : "mic-off"}
                  label={media.micEnabled ? "Mute" : "Unmute"}
                  pressed={!media.micEnabled}
                  disabled={!media.connected}
                  onClick={media.toggleMic}
                />
                <ControlButton
                  icon={media.cameraEnabled ? "video" : "video-off"}
                  label={media.cameraEnabled ? "Stop video" : "Start video"}
                  pressed={!media.cameraEnabled}
                  disabled={!media.connected}
                  onClick={media.toggleCamera}
                />
              </>
            )}
            <ControlButton
              icon="users"
              label="Participants"
              pressed={tab === "people"}
              onClick={() => setTab("people")}
            />
            <ControlButton
              icon="chat"
              label="Transcript"
              pressed={tab === "transcript"}
              onClick={() => setTab("transcript")}
            />
            <ControlButton
              icon={voicesMuted ? "volume-off" : "volume"}
              label="AI voices"
              pressed={voicesMuted}
              title="Spoken lines from AI participants"
              onClick={() => setVoicesMuted(!voicesMuted)}
            />
          </div>
          {!observing && hasVideo && (
            <p className="arena-hint" style={{ margin: 0, textAlign: "center" }}>
              {media.connected
                ? `Connected. ${media.uploadedChunks} audio window${media.uploadedChunks === 1 ? "" : "s"} sent for transcription.`
                : media.connecting
                  ? "Connecting…"
                  : "Media offline."}
            </p>
          )}
        </div>

        <aside className="side-panel">
          <div className="tabs" role="tablist">
            {(
              [
                ["transcript", "Live transcript"],
                ["people", "Participants"],
                ["observer", "Observer"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={tab === key}
                className={`tab ${tab === key ? "tab--on" : ""}`}
                onClick={() => setTab(key)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="side-body" ref={feedRef}>
            {tab === "transcript" &&
              (lines.length === 0 ? (
                <p className="empty">
                  {isLive ? "Lines appear here as people speak." : "The transcript starts when the discussion does."}
                </p>
              ) : (
                <ul className="feed">
                  {lines.map((line, index) => {
                    const speaker = seats.find((x) => x.label === line.candidate_label);
                    return (
                      <li key={index}>
                        <span
                          className="feed-avatar"
                          style={{ "--h": hueFor(line.candidate_label) } as React.CSSProperties}
                        >
                          {nameOf(line.candidate_label).slice(0, 1).toUpperCase()}
                        </span>
                        <div>
                          <div className="feed-meta">
                            <strong>
                              {nameOf(line.candidate_label)}
                              {speaker?.you ? " (you)" : ""}
                            </strong>
                            <time>{line.timestamp}</time>
                          </div>
                          <p>{line.text}</p>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              ))}

            {tab === "people" && (
              <ul className="people">
                {seats.map((seat) => (
                  <li key={seat.label} className={seat.away ? "person--away" : ""}>
                    <span
                      className="feed-avatar"
                      style={{ "--h": hueFor(seat.label) } as React.CSSProperties}
                    >
                      {seat.name.slice(0, 1).toUpperCase()}
                    </span>
                    <span className="person-name">
                      {seat.name}
                      {seat.you && " (you)"}
                      {seat.badge && <span className="badge">{seat.badge}</span>}
                    </span>
                    <span className={`chip ${seat.speaking ? "chip--ok" : seat.away ? "chip--away" : "chip--info"}`}>
                      {seat.speaking ? "Speaking" : seat.away ? "Away" : "Listening"}
                    </span>
                  </li>
                ))}
              </ul>
            )}

            {tab === "observer" && <ObserverCard sessionId={id} />}
          </div>

          <label className="notes">
            <span className="meta">Your notes (only on this device)</span>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Jot down points to build on…"
              rows={3}
            />
          </label>
        </aside>
      </div>
    </div>
  );
}

/** A round icon button with a label, used for the call controls. */
function ControlButton({
  icon,
  label,
  pressed,
  disabled,
  title,
  onClick,
}: {
  icon: IconName;
  label: string;
  pressed?: boolean;
  disabled?: boolean;
  title?: string;
  onClick: () => void;
}) {
  const warn = icon === "mic" || icon === "mic-off" || icon === "video" || icon === "video-off";
  return <MeetButton warn={warn} icon={icon} label={label} on={pressed} disabled={disabled} title={title} onClick={onClick} />;
}

/** Private notes for this discussion, kept in the browser and never sent anywhere. */
function TypeOrRaise({
  send,
}: {
  send: (message: { type: "HAND" } | { type: "TYPED"; text: string }) => Promise<void>;
}) {
  const [text, setText] = useState("");
  return (
    <form
      className="row row--wrap"
      onSubmit={(event) => {
        event.preventDefault();
        if (!text.trim()) return;
        void send({ type: "TYPED", text });
        setText("");
      }}
    >
      <button type="button" className="secondary" onClick={() => void send({ type: "HAND" })}>
        Raise hand
      </button>
      <input
        aria-label="Type your point"
        placeholder="Or type your point…"
        maxLength={600}
        style={{ flex: 1, minWidth: "12rem" }}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <button type="submit" className="secondary">
        Send
      </button>
    </form>
  );
}

function useNotes(sessionId: string): [string, (value: string) => void] {
  const key = `gd-notes-${sessionId}`;
  const [value, setValue] = useState("");
  useEffect(() => {
    try {
      setValue(window.localStorage.getItem(key) ?? "");
    } catch {
      // Storage can be unavailable; notes then last only while the page is open.
    }
  }, [key]);
  /** Save the new note text in state and localStorage. */
  const update = (next: string) => {
    setValue(next);
    try {
      window.localStorage.setItem(key, next);
    } catch {
      // Ignored for the same reason.
    }
  };
  return [value, update];
}
