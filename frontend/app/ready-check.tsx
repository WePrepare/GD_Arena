"use client";

// Before a room: consent, microphone, headphones, background noise, connection and camera.

import { useCallback, useEffect, useRef, useState } from "react";

import { API_URL } from "@/lib/api";
import { privacy } from "@/lib/arena";
import { errorText, useLoad } from "@/lib/use-load";

const NOISY = 0.04;
const HEARD = 0.08;

export function ReadyCheck({ video, sessionId }: { video: boolean; sessionId: string }) {
  const consent = useLoad(useCallback(() => privacy.consent(), []));
  const [level, setLevel] = useState(0);
  const [floor, setFloor] = useState<number | null>(null);
  const [heard, setHeard] = useState(false);
  const [headphones, setHeadphones] = useState(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [ping, setPing] = useState<number | null>(null);
  const [running, setRunning] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (!running) return;
    let stream: MediaStream | null = null;
    let context: AudioContext | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;
    let stopped = false;
    const run = async () => {
      const began = performance.now();
      fetch(`${API_URL}/health`)
        .then(() => setPing(Math.round(performance.now() - began)))
        .catch(() => setPing(-1));
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true, video });
      } catch (err) {
        setMicError(err instanceof Error ? err.message : "no microphone");
        return;
      }
      if (stopped) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      if (videoRef.current) videoRef.current.srcObject = stream;
      context = new AudioContext();
      const analyser = context.createAnalyser();
      context.createMediaStreamSource(stream).connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      const quiet: number[] = [];
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, s) => sum + s * s, 0) / samples.length);
        setLevel(rms);
        // The first two seconds measure the room, so the student is asked to stay quiet.
        if (quiet.length < 20) {
          quiet.push(rms);
          if (quiet.length === 20) setFloor([...quiet].sort((a, b) => a - b)[10]);
        } else if (rms > HEARD) {
          setHeard(true);
        }
      }, 100);
    };
    void run();
    return () => {
      stopped = true;
      if (timer) clearInterval(timer);
      void context?.close();
      stream?.getTracks().forEach((t) => t.stop());
    };
  }, [running, video]);

  const state = consent.data;

  return (
    <section className="card stack">
      <h2 className="section-title">Ready check</h2>
      {state && !state.recording && (
        <div className="stack">
          <p>
            This discussion is recorded and scored. Audio is deleted after {state.retention_days} days.
            Camera video is not analysed. You can export or delete your data at any time.
          </p>
          <button
            type="button"
            onClick={async () => {
              try {
                await privacy.grant("recording", sessionId);
                await consent.reload();
              } catch (err) {
                consent.setError(errorText(err));
              }
            }}
          >
            I agree to be recorded
          </button>
        </div>
      )}
      {consent.error && <div className="alert alert--error">{consent.error}</div>}
      <button type="button" className="secondary" onClick={() => setRunning(!running)}>
        {running ? "Stop the check" : "Check my microphone and connection"}
      </button>
      {running && (
        <ul className="detail-list" aria-live="polite">
          <li>
            <span>Microphone: stay quiet for two seconds, then say something</span>
            <meter min={0} max={0.3} value={level} />
          </li>
          <li>
            <span>Heard you</span>
            <strong>{micError ?? (heard ? "yes" : "not yet")}</strong>
          </li>
          <li>
            <span>Background noise</span>
            <strong>{floor == null ? "measuring" : floor > NOISY ? "noisy: find a quieter place" : "fine"}</strong>
          </li>
          <li>
            <span>Connection</span>
            <strong>{ping == null ? "checking" : ping < 0 ? "cannot reach the server" : `${ping} ms`}</strong>
          </li>
          <li>
            <label>
              <input type="checkbox" style={{ width: "auto" }} checked={headphones} onChange={(e) => setHeadphones(e.target.checked)} /> I am
              wearing headphones
            </label>
            <strong>{headphones ? "good" : "AI voices may echo without them"}</strong>
          </li>
        </ul>
      )}
      {running && video && <video ref={videoRef} autoPlay muted playsInline style={{ maxWidth: "14rem" }} />}
    </section>
  );
}
