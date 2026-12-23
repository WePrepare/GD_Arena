"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError } from "./api";

export function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : "something went wrong";
}

/** Load once, and again on demand. `fetcher` must be stable (useCallback). */
export function useLoad<T>(fetcher: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      setData(await fetcher());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, [fetcher]);
  useEffect(() => {
    void reload();
  }, [reload]);
  return { data, error, setError, reload };
}
