import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type BootstrapStatus = {
  required: boolean;
  schema_version: number;
  config_file: string;
  defaults: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    file_storage: {
      adapter_type: "system_file_io";
      root_dir: string;
    };
  };
};

type SetupStatus = {
  completed: boolean;
  schema_version: number;
  config_file: string;
  config_error: string | null;
  provider_ready: boolean;
  server: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    postgres: {
      host: string;
      port: number;
      database: string;
      username: string;
      has_password: boolean;
      sslmode: string | null;
    };
    redis: {
      host: string;
      port: number;
      database: number;
      username: string | null;
      has_password: boolean;
      tls: boolean;
    } | null;
  };
};

type BootstrapSetupComponent = (props: {
  status: BootstrapStatus;
  onRestart: () => Promise<void>;
}) => React.ReactNode;

type SetupWizardComponent = (props: {
  status: SetupStatus;
  onRefresh: () => Promise<void>;
}) => React.ReactNode;

type BrowserTimezone =
  | { timeZone: string | undefined }
  | { error: Error };

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

const bootstrapSetupModule = await vite.ssrLoadModule("/src/BootstrapSetup.tsx");
const setupWizardModule = await vite.ssrLoadModule("/src/SetupWizard.tsx");
const serverConnectionSectionModule = await vite.ssrLoadModule(
  "/src/ServerConnectionSection.tsx",
);

const BootstrapSetup =
  bootstrapSetupModule.BootstrapSetup as BootstrapSetupComponent;
const SetupWizard = setupWizardModule.SetupWizard as SetupWizardComponent;
const { ServerConnectionSection, useServerConnectionForm } =
  serverConnectionSectionModule as {
    ServerConnectionSection: React.ComponentType<{
      server: SetupStatus["server"];
      title: string;
      form: unknown;
    }>;
    useServerConnectionForm: (server: SetupStatus["server"]) => unknown;
  };

function bootstrapStatus(timezone: string): BootstrapStatus {
  return {
    required: true,
    schema_version: 1,
    config_file: "config.yaml",
    defaults: {
      origin: "https://localhost:9444",
      timezone,
      auth_mode: "enforce",
      file_storage: {
        adapter_type: "system_file_io",
        root_dir: "/var/lib/pda/files",
      },
    },
  };
}

function setupStatus(timezone: string): SetupStatus {
  return {
    completed: false,
    schema_version: 1,
    config_file: "config.yaml",
    config_error: null,
    provider_ready: false,
    server: {
      origin: "https://testserver",
      timezone,
      auth_mode: "enforce",
      postgres: {
        host: "db.example.test",
        port: 5432,
        database: "app",
        username: "app",
        has_password: true,
        sslmode: null,
      },
      redis: null,
    },
  };
}

function renderWithBrowserTimezone(
  browserTimezone: BrowserTimezone,
  render: () => string,
): string {
  const original = Intl.DateTimeFormat.prototype.resolvedOptions;
  Intl.DateTimeFormat.prototype.resolvedOptions = function resolvedOptions() {
    if ("error" in browserTimezone) throw browserTimezone.error;
    return {
      timeZone: browserTimezone.timeZone,
    } as unknown as Intl.ResolvedDateTimeFormatOptions;
  };
  try {
    return render();
  } finally {
    Intl.DateTimeFormat.prototype.resolvedOptions = original;
  }
}

function timezoneInputValue(html: string): string | null {
  const input = /<input[^>]*id="connection-timezone"[^>]*>/.exec(html);
  if (!input) return null;
  const value = /value="([^"]*)"/.exec(input[0]);
  return value ? value[1] : null;
}

test("BootstrapSetup prefills the connection timezone from the browser", () => {
  const html = renderWithBrowserTimezone({ timeZone: "America/New_York" }, () =>
    renderToStaticMarkup(
      React.createElement(BootstrapSetup, {
        status: bootstrapStatus("Asia/Seoul"),
        onRestart: async () => {},
      }),
    ),
  );
  assert.equal(timezoneInputValue(html), "America/New_York");
});

for (const scenario of [
  { name: "empty", value: { timeZone: "" } },
  { name: "missing", value: { timeZone: undefined } },
  { name: "throwing", value: { error: new Error("unavailable") } },
] satisfies { name: string; value: BrowserTimezone }[]) {
  test(`BootstrapSetup falls back to the server timezone when the browser timezone is ${scenario.name}`, () => {
    const html = renderWithBrowserTimezone(scenario.value, () =>
      renderToStaticMarkup(
        React.createElement(BootstrapSetup, {
          status: bootstrapStatus("Europe/Berlin"),
          onRestart: async () => {},
        }),
      ),
    );
    assert.equal(timezoneInputValue(html), "Europe/Berlin");
  });
}

test("SetupWizard keeps the stored server timezone instead of the browser timezone", () => {
  const status = setupStatus("Europe/Berlin");
  const html = renderWithBrowserTimezone({ timeZone: "America/New_York" }, () =>
    renderToStaticMarkup(
      React.createElement(SetupWizard, {
        status,
        onRefresh: async () => {},
      }),
    ),
  );
  assert.match(html, /시간대: Europe\/Berlin/);
  assert.doesNotMatch(html, /America\/New_York/);

  function EditingConnectionSection() {
    const form = useServerConnectionForm(status.server) as Record<
      string,
      unknown
    >;
    return React.createElement(ServerConnectionSection, {
      server: status.server,
      title: "서버 연결 정보",
      form: { ...form, editing: true },
    });
  }

  const editingHtml = renderWithBrowserTimezone(
    { timeZone: "America/New_York" },
    () => renderToStaticMarkup(React.createElement(EditingConnectionSection)),
  );
  assert.equal(timezoneInputValue(editingHtml), "Europe/Berlin");
});
