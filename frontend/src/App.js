import { useEffect, useState } from "react";
import "@/App.css";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { Toaster } from "@/components/ui/sonner";
import { Header } from "@/components/Header";
import Operator from "@/pages/Operator";
import KbExplorer from "@/pages/KbExplorer";
import Runs from "@/pages/Runs";
import { api } from "@/lib/api";

function App() {
  const [health, setHealth] = useState(null);
  useEffect(() => {
    const load = () => api.health().then(setHealth).catch(() => setHealth({ database: { connected: false } }));
    load();
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="App grain dark">
      <BrowserRouter>
        <Header health={health} />
        <main className="relative z-10 mx-auto w-full max-w-[1720px] px-4 py-5 sm:px-6">
          <Routes>
            <Route path="/" element={<Operator health={health} />} />
            <Route path="/kb" element={<KbExplorer health={health} />} />
            <Route path="/runs" element={<Runs />} />
          </Routes>
        </main>
      </BrowserRouter>
      <Toaster theme="dark" position="bottom-right" />
    </div>
  );
}

export default App;
