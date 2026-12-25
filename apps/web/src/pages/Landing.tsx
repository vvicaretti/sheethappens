import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiProblem, SheethappensApi } from "../api/client";

const api = new SheethappensApi();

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
      <section className="home-hero" aria-labelledby="home-heading">
        <div>
          <p className="eyebrow">Piano transcription</p>
          <h1 id="home-heading">You play.<br /><span>We write.</span></h1>
          <p className="home-description">
            Turn piano performances into sheet music. Start with an audio recording,
            a microphone, a MIDI file or a connected keyboard.
          </p>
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
        </div>
        <picture>
          <source
            type="image/webp"
            srcSet="/brand/hero/hero-transcription-768.webp 768w, /brand/hero/hero-transcription-1200.webp 1200w, /brand/hero/hero-transcription-1536.webp 1536w"
            sizes="(max-width: 760px) calc(100vw - 32px), 580px"
          />
          <img
            src="/brand/hero/hero-transcription.png"
            alt="An audio waveform becoming piano sheet music"
            width={1536}
            height={1024}
          />
        </picture>
      </section>
    </main>
  );
}
