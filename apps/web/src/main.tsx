import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AuthGate } from "./AuthGate";
import "katex/dist/katex.min.css";
import "./style.css";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing React root element");
}

createRoot(container).render(
  <StrictMode>
    <AuthGate><App /></AuthGate>
  </StrictMode>,
);
