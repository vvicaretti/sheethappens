import { BrowserRouter, Link, MemoryRouter, Navigate, Outlet, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { lazy, Suspense, useEffect, useState } from "react";
import { ProjectDetail } from "./pages/ProjectDetail";
import { Landing } from "./pages/Landing";
import { NewSheet } from "./pages/NewSheet";
import { Library } from "./pages/Library";
import { HowItWorks } from "./pages/HowItWorks";
import { RunView } from "./pages/RunView";
import { applySystemTheme, applyTheme, currentTheme, otherTheme, storedTheme, type ThemeChoice } from "./pages/theme";

const FreenetWorkspace = import.meta.env.MODE === "freenet"
  ? lazy(() => import("./freenet/FreenetWorkspace"))
  : null;

function SiteHeader() {
  const navigate = useNavigate();
  const [theme, setTheme] = useState<ThemeChoice>(() => currentTheme());
  const themeLabel = theme === "dark" ? "Light mode" : "Dark mode";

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
        {import.meta.env.MODE === "freenet" ? (
          <button type="button" className="brand-link freenet-home-button" aria-label="Sheet Happens home"
            onClick={() => navigate("/")}>
            <img src={`${import.meta.env.BASE_URL}brand/icon.svg`} alt="" width={32} height={32} />
            <span>Sheet Happens</span>
          </button>
        ) : (
          <Link to="/" className="brand-link" aria-label="Sheet Happens home">
            <img src={`${import.meta.env.BASE_URL}brand/icon.svg`} alt="" width={32} height={32} />
            <span>Sheet Happens</span>
          </Link>
        )}
        <div className="header-controls">
          <button type="button" className="theme-toggle" onClick={toggle} data-theme-state={theme}
            aria-label={themeLabel} title={themeLabel}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
              strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              {theme === "dark" ? (
                <>
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" />
                </>
              ) : (
                <path d="M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10Z" />
              )}
            </svg>
          </button>
        </div>
      </div>
    </header>
  );
}

export function App() {
  if (FreenetWorkspace) {
    return (
      <MemoryRouter>
        <SiteHeader />
        <Suspense fallback={<main>Loading workspace…</main>}>
          <FreenetWorkspace />
        </Suspense>
      </MemoryRouter>
    );
  }

  return (
    <BrowserRouter>
      <Routes>
        <Route element={<SiteShell />}>
          <Route path="/" element={<Landing />} />
          <Route path="/new" element={<Navigate to="/" replace />} />
          <Route path="/wizard" element={<NewSheet />} />
          <Route path="/library" element={<Library />} />
          <Route path="/projects" element={<Navigate to="/library?view=projects" replace />} />
          <Route path="/how-it-works" element={<HowItWorks />} />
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
