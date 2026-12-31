import { useEffect, useState } from "react";
import { debugBannerHash, readRuntimeInfo } from "./runtimeInfo";
import type { RuntimeInfo } from "./runtimeInfo";

export function DebugBuildBannerView({ info }: { readonly info: RuntimeInfo | null }) {
  const hash = debugBannerHash(info);
  if (hash === null) return null;
  return (
    <div className="debug-build-banner" role="status">
      {hash}
    </div>
  );
}

export function DebugBuildBanner() {
  const [info, setInfo] = useState<RuntimeInfo | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void readRuntimeInfo(fetch, controller.signal).then((next) => {
      if (!controller.signal.aborted) setInfo(next);
    });
    return () => controller.abort();
  }, []);

  return <DebugBuildBannerView info={info} />;
}
