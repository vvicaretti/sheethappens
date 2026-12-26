import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiProblem } from "../api/client";
import { runtime as api } from "../runtime";
import { LandingHero } from "./LandingHero";

export function Landing() {
  const navigate = useNavigate();
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const project = await api.createProject(title.trim() || null);
      navigate(`/projects/${project.id}`);
    } catch (e) {
      setError(e instanceof ApiProblem ? e.body.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="home-page">
      <LandingHero description="Turn piano performances into sheet music. Start with an audio recording, a microphone, a MIDI file or a connected keyboard.">
        <div className="home-create">
          <input
            id="project-title"
            placeholder="Project title (optional)"
            aria-label="Project title (optional)"
            value={title}
            maxLength={200}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void create(); }}
          />
          <button id="create-project" className="btn-primary" onClick={() => void create()} disabled={busy}>
            {busy ? "Creating…" : "New project"}
          </button>
        </div>
        {error ? <p role="alert">{error}</p> : null}
        <nav className="home-links" aria-label="Explore Sheet Happens">
          <Link to="/library">Library</Link>
          <Link to="/how-it-works">How it works</Link>
        </nav>
      </LandingHero>
    </main>
  );
}
