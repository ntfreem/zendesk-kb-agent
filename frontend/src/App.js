import { useCallback, useEffect, useState } from "react";
import "@/App.css";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { Toaster } from "@/components/ui/sonner";
import { Header } from "@/components/Header";
import { AccessGate } from "@/components/AccessGate";
import Operator from "@/pages/Operator";
import KbExplorer from "@/pages/KbExplorer";
import Runs from "@/pages/Runs";
import { accessKey, api } from "@/lib/api";

function App() {
  const [unlocked, setUnlocked] = useState(Boolean(accessKey.get()));
  const [rejected, setRejected] = useState(false);
  const [health, setHealth] = useState(null);

  const lock = useCallback((wasRejected) => {
    accessKey.clear();
    setRejected(wasRejected);
    setUnlocked(false);
    setHealth(null);
  }, []);

  useEffect(() => {
    const onReject = () => lock(true);
    window.addEventListener("access-key-rejected", onReject);
    return () => window.removeEventListener("access-key-rejected", onReject);
  }, [lock]);

  useEffect(() => {
    if (!unlocked) return undefined;
    const load = () => api.health().then(setHealth).catch((e) => {
      if (e?.response?.status !== 401) setHealth({ database: { connected: false } });
    });
    load();
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, [unlocked]);

  return (
    <div className="App grain dark">
      {!unlocked ? (
        <AccessGate rejected={rejected} onUnlock={(h) => { setHealth(h); setRejected(false); setUnlocked(true); }} />
      ) : (
        <BrowserRouter>
          <Header health={health} onLock={() => lock(false)} />
          <main className="relative z-10 mx-auto w-full max-w-[1720px] px-4 py-5 sm:px-6">
            <Routes>
              <Route path="/" element={<Operator health={health} />} />
              <Route path="/kb" element={<KbExplorer health={health} />} />
              <Route path="/runs" element={<Runs />} />
            </Routes>
          </main>
        </BrowserRouter>
      )}
      <Toaster theme="dark" position="bottom-right" />
    </div>
  );
}

export default App;
