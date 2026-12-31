import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AuthGate } from "./AuthGate";
import { BootstrapRoot } from "./BootstrapRoot";
import { DebugBuildBanner } from "./DebugBuildBanner";
import "katex/dist/katex.min.css";
import "./style.css";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing React root element");
}

const bootstrap = document.head.querySelector(
  'meta[name="pda-bootstrap"][content="true"]',
) !== null;

createRoot(container).render(
  <StrictMode>
    {bootstrap ? (
      <BootstrapRoot />
    ) : (
      <AuthGate>
        <DebugBuildBanner />
        <App />
      </AuthGate>
    )}
  </StrictMode>,
);
