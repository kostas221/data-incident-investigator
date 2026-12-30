import { useEffect, useState } from "react";
import type { Incident, Run } from "./types";

export const human = (s: string) => s.replaceAll("_", " ");

export const money = (n: number, signed = false) =>
  new Intl.NumberFormat("en-IE", {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: n % 100 ? 2 : 0,
    signDisplay: signed ? "exceptZero" : "auto",
  }).format(n / 100);

export const date = (s: string) =>
  new Date(s).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });

export const clock = (s: string) => new Date(s).toLocaleTimeString("en-GB");

export const title = (p: Incident) =>
  human(p.metric)
    .replace(" cents", "")
    .replace(/^./, (x) => x.toUpperCase());

export const project = (p: Incident) =>
  p.preset === "shop" ? "Shop" : "Invoices";

export const active = (r: Run) => ["queued", "running"].includes(r.state);

export const link = (id: string) => "#run/" + id;

export const url = (id: string) => "/v1/runs/" + id;

export const key = () => crypto.randomUUID();

export async function api<T>(
  path: string,
  body?: object,
  id = key(),
): Promise<T> {
  const res = await fetch(
    path,
    body
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": id,
          },
          body: JSON.stringify(body),
        }
      : { cache: "no-store" },
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Request failed (" + res.status + ")",
    );
  return data;
}

export function useLoad<T>(path: string, tick = 0) {
  const [state, set] = useState<{ path: string; value?: T; error?: string }>({
    path: "",
  });
  useEffect(() => {
    let ignore = false;
    if (path)
      api<T>(path)
        .then((value) => {
          if (!ignore) set({ path, value });
        })
        .catch((e) => {
          if (!ignore) set({ path, error: e.message });
        });
    return () => {
      ignore = true;
    };
  }, [path, tick]);
  return state.path === path ? state : { path };
}
