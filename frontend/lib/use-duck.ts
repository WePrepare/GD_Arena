"use client";

// Lower AI voices the instant this student starts speaking, without waiting for the server.

import { useEffect } from "react";

const SPEAKING = 0.05;
const DUCKED = 0.15;

export function useDuck(active: boolean) {
  useEffect(() => {
    if (!active) return;
    let stream: MediaStream | null = null;
    let context: AudioContext | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;
    let stopped = false;
    const run = async () => {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true } });
      if (stopped) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      context.createMediaStreamSource(stream).connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, s) => sum + s * s, 0) / samples.length);
        document.querySelectorAll<HTMLAudioElement>("audio[data-agent]").forEach((element) => {
          element.volume = rms > SPEAKING ? DUCKED : 1;
        });
      }, 50);
    };
    run().catch(() => {}); // No microphone: nothing to duck for.
    return () => {
      stopped = true;
      if (timer) clearInterval(timer);
      void context?.close();
      stream?.getTracks().forEach((t) => t.stop());
    };
  }, [active]);
}
