"use client";

import { useEffect, useState } from "react";
import { loadShare, NotFound, parseAddress, type Share } from "@/lib/api";
import { ShareView } from "./ShareView";
import { Frame } from "./Frame";

type Phase =
  | { state: "loading" }
  | { state: "loaded"; share: Share }
  | { state: "missing" }
  | { state: "failed"; message: string };

// One page for every share: the server answers /share/<kind>/<id> with it, and it reads
// which share from the address.
export default function Page() {
  const [phase, setPhase] = useState<Phase>({ state: "loading" });

  useEffect(() => {
    const address = parseAddress(window.location.pathname);
    if (!address) {
      setPhase({ state: "missing" });
      return;
    }
    const abort = new AbortController();
    loadShare(address, abort.signal)
      .then((share) => {
        setPhase({ state: "loaded", share });
        document.title = share.artist ? `${share.title} — ${share.artist}` : share.title;
      })
      .catch((error: unknown) => {
        if (abort.signal.aborted) return;
        if (error instanceof NotFound) setPhase({ state: "missing" });
        else setPhase({ state: "failed", message: error instanceof Error ? error.message : String(error) });
      });
    return () => abort.abort();
  }, []);

  switch (phase.state) {
    case "loaded":
      return <ShareView share={phase.share} />;
    case "loading":
      return (
        <Frame label="">
          <div className="loading" aria-label="Loading">
            <span className="shape circle" />
            <span className="shape square" />
            <span className="shape triangle" />
          </div>
        </Frame>
      );
    case "missing":
      return (
        <Frame label="Not found">
          <div className="message">
            <h1>Nothing here.</h1>
            <p>This link does not lead to anything shared, or it is no longer there.</p>
          </div>
        </Frame>
      );
    case "failed":
      return (
        <Frame label="Error">
          <div className="message">
            <h1>Could not load this.</h1>
            <p>{phase.message}</p>
          </div>
        </Frame>
      );
  }
}
