import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AuthGate } from "./AuthGate";
import { BootstrapRoot } from "./BootstrapRoot";
import { DebugBuildBanner } from "./DebugBuildBanner";
import { initializeLocaleFromServer } from "./i18n/index.ts";
import { ServerLocaleProvider } from "./ServerLocaleContext";
import "katex/dist/katex.min.css";
import "./style.css";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing React root element");
}
const rootElement: HTMLElement = container;

const bootstrap = document.head.querySelector(
  'meta[name="pda-bootstrap"][content="true"]',
) !== null;

async function boot(): Promise<void> {
  try {
    await initializeLocaleFromServer();
  } catch {
    // Locale boot always falls back; render must continue even on unexpected failures.
  }
  createRoot(rootElement).render(
    <StrictMode>
      <ServerLocaleProvider>
        {bootstrap ? (
          <BootstrapRoot />
        ) : (
          <AuthGate>
            <DebugBuildBanner />
            <App />
          </AuthGate>
        )}
      </ServerLocaleProvider>
    </StrictMode>,
  );
}

void boot();
