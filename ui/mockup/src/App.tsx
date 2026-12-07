import { useEffect } from "react";
import { parseHash, routeHash, useStore } from "@/data/store";
import { Sidebar } from "@/components/app/sidebar";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { NewRunPage } from "@/features/new-run/new-run-page";
import { RunPage } from "@/features/run/run-page";

export default function App() {
  const { route, theme, go, setTheme } = useStore();

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);

  // The route lives in the URL hash, so a screen can be linked to (and screenshotted).
  useEffect(() => {
    if (window.location.hash.split("?")[0] !== routeHash(route)) window.history.replaceState(null, "", routeHash(route));
  }, [route]);
  useEffect(() => {
    const onHash = () => {
      const { route, theme } = parseHash(window.location.hash);
      go(route);
      if (theme) setTheme(theme);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [go, setTheme]);

  return (
    <TooltipProvider delayDuration={250}>
      <div className="flex h-screen w-screen overflow-hidden">
        <Sidebar />
        <main className="flex min-w-0 flex-1">{route.page === "new" ? <NewRunPage /> : <RunPage key={route.runId} runId={route.runId} unitName={route.unit} />}</main>
      </div>
      <Toaster position="bottom-left" />
    </TooltipProvider>
  );
}
