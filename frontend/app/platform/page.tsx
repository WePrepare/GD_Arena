"use client";

/**
 * `/platform#access_token=…&refresh_token=…` — the way in from the AI Interviewer
 * platform (M14 Day 4).
 *
 * The shell has signed the student in to GD (`POST /api/v1/auth/platform`, with an
 * identity only it can sign) and frames this page with GD's tokens. They come after
 * the `#`, which a browser never sends to a server, and are taken off the address
 * at once. The student never sees GD's sign-in, and a second student in the same
 * browser replaces the first rather than inheriting their account.
 *
 * `/platform?candidate=…&name=…` still works on a laptop, where GD believes it.
 */

import { useRouter, useSearchParams } from "next/navigation";  // read the query string and redirect
import { Suspense, useEffect, useRef, useState } from "react";  // suspense, effects and refs

import { platformSignIn, tokensFromHash, tokenStore } from "@/lib/api";  // platform sign-in and token storage
import { useAuth } from "@/lib/auth-context";  // reload the user after sign-in
import { markEmbedded } from "@/lib/embedded";  // mark this tab as embedded in the platform shell

/** Where to go after sign-in when no `next` path is given. */
const DEFAULT_NEXT = "/practice/new";

/** Only a path inside GD; anything else would make this an open redirect. */
function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : DEFAULT_NEXT;
}

/** Exchange the platform's identity for GD tokens, then redirect. */
function PlatformSignIn() {
  const params = useSearchParams();
  const router = useRouter();
  const { refreshUser } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // StrictMode runs effects twice in development
    started.current = true;
    const given = tokensFromHash(window.location.hash);
    if (given) window.history.replaceState(null, "", window.location.pathname + window.location.search);
    const candidate = (params.get("candidate") ?? "").trim();
    if (!given && !candidate) {
      setError("The platform did not say who you are. Open group discussion from its menu.");
      return;
    }
    markEmbedded();
    tokenStore.clear();
    (given ? Promise.resolve(given) : platformSignIn(candidate, params.get("name") ?? ""))
      .then(async (pair) => {
        tokenStore.save(pair);
        await refreshUser();
        router.replace(safeNext(params.get("next")));
      })
      .catch((exc: Error) => {
        setError(
          exc.message.includes("not enabled")
            ? "Group discussion is running on its own here, not as part of the platform."
            : "Group discussion could not sign you in. Reload to try again.",
        );
      });
  }, [params, refreshUser, router]);

  return (
    <div className="card" style={{ maxWidth: "32rem", margin: "4rem auto" }}>
      {error ? (
        <>
          <h1>Group discussion did not open</h1>
          <p className="meta">{error}</p>
        </>
      ) : (
        <p className="meta">Opening group discussion…</p>
      )}
    </div>
  );
}

/** Route wrapper (Suspense is required for useSearchParams). */
export default function PlatformPage() {
  return (
    <Suspense fallback={null}>
      <PlatformSignIn />
    </Suspense>
  );
}
