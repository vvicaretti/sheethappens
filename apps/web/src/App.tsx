import { BrowserRouter, Link, Navigate, Outlet, Route, Routes, useLocation, useParams } from "react-router-dom";
import { useEffect, useState } from "react";
import { ProjectDetail } from "./pages/ProjectDetail";
import { Landing } from "./pages/Landing";
import { NewSheet } from "./pages/NewSheet";
import { RunView } from "./pages/RunView";
import { applySystemTheme, applyTheme, currentTheme, otherTheme, storedTheme, type ThemeChoice } from "./pages/theme";

function SiteHeader() {
  const location = useLocation();
  const [theme, setTheme] = useState<ThemeChoice>(() => currentTheme());

  useEffect(() => {
    const preference = window.matchMedia("(prefers-color-scheme: dark)");
    const syncWithSystem = () => {
      if (storedTheme() === null) setTheme(applySystemTheme());
    };
    preference.addEventListener("change", syncWithSystem);
    return () => preference.removeEventListener("change", syncWithSystem);
  }, []);

  const toggle = () => {
    const next = otherTheme(currentTheme());
    applyTheme(next);
    setTheme(next);
  };

  return (
    <header className="site-header">
      <div className="header-inner">
        <Link to="/" className="brand-link" aria-label="sheethappens home">
          <img className="logo-light" src="/brand/logo.svg" alt="sheethappens" width={172} height={32} />
          <img className="logo-dark" src="/brand/logo-dark.svg" alt="sheethappens" width={172} height={32} />
        </Link>
        <nav className="header-nav" aria-label="site">
          {location.pathname === "/" ? <a href="#how-it-works">How it works</a> : null}
          <button type="button" className="theme-toggle" onClick={toggle} data-theme-state={theme}>
            {theme === "dark" ? "Light mode" : "Dark mode"}
          </button>
          <Link to="/new" className="btn-primary header-cta">
            Get started
          </Link>
        </nav>
      </div>
    </header>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<SiteShell />}>
          <Route path="/" element={<Landing />} />
          <Route path="/new" element={<NewSheet />} />
          <Route path="/sheets/:runId" element={<RunView />} />
          <Route path="/projects/:pid" element={<ProjectDetail />} />
          <Route path="/runs/:runId" element={<RunsAlias />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}

/** Header shell shared by every route. */
function SiteShell() {
  return (
    <>
      <SiteHeader />
      <Outlet />
    </>
  );
}

/** /runs/:runId → /sheets/:runId (old links keep working). */
function RunsAlias() {
  const { runId } = useParams();
  return <Navigate to={`/sheets/${encodeURIComponent(runId ?? "")}`} replace />;
}
