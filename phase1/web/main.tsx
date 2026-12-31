import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  BookOpen,
  ChevronRight,
  Database,
  ExternalLink,
  History,
  Layers3,
} from "lucide-react";
import { useLoad } from "./api";
import { Dashboard } from "./components/Dashboard";
import { Detail } from "./components/Detail";
import { HistoryTable } from "./components/HistoryTable";
import "./style.css";

function App() {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const move = () => {
      setHash(location.hash);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", move);
    return () => window.removeEventListener("hashchange", move);
  }, []);
  const [page, id] = hash.slice(1).split("/");
  const health = useLoad<{
    backend: string;
    workers: number;
    hybrid_enabled: boolean;
  }>("/health");
  const name =
    page === "run"
      ? "Investigation"
      : page === "history"
        ? "Run history"
        : "Incidents";
  return (
    <>
      <aside>
        <a className="brand" href="#home">
          <span>
            <Activity size={24} />
          </span>
          Investigator
        </a>
        <nav>
          <small>Workspace</small>
          {[
            ["home", "Incidents", Layers3],
            ["history", "Run history", History],
          ].map(([path, label, Icon]) => (
            <a
              key={String(path)}
              href={"#" + path}
              className={(page || "home") === path ? "selected" : ""}
            >
              <Icon size={18} />
              {String(label)}
            </a>
          ))}
          <a href="/docs" target="_blank" rel="noreferrer">
            <BookOpen size={18} />
            API docs <ExternalLink size={13} />
          </a>
        </nav>
        <div className="infra">
          <Database size={17} />
          <div>
            {health.value?.backend.toUpperCase() || "Local API"}
            <p>
              {health.value
                ? health.value.workers +
                  (health.value.workers === 1
                    ? " local worker"
                    : " local workers")
                : health.error || "Connecting"}
            </p>
          </div>
        </div>
      </aside>
      <main>
        <header>
          <span>Workspace</span>
          <ChevronRight size={14} />
          {name}
          <span className="mode">
            <i />{" "}
            {health.value?.hybrid_enabled
              ? "Live AI available"
              : "Offline only"}
          </span>
        </header>
        <article>
          {page === "run" && id ? (
            <Detail key={id} id={id} />
          ) : page === "history" ? (
            <HistoryTable full />
          ) : (
            <Dashboard enabled={!!health.value?.hybrid_enabled} />
          )}
        </article>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
