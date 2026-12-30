import React from "react";
import { human } from "../api";

export function Badge({ state }: { state: string }) {
  return <span className={"badge " + state}>{human(state)}</span>;
}

export function Notice({ text }: { text?: string }) {
  return (
    <div className="notice" role="status">
      {text || "Loading…"}
    </div>
  );
}
