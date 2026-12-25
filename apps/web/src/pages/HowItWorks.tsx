import { Link } from "react-router-dom";

export function HowItWorks() {
  return (
    <main className="info-page">
      <nav className="breadcrumb" aria-label="breadcrumb"><Link to="/">Home</Link><span>›</span><span className="crumb-here">How it works</span></nav>
      <p className="eyebrow">A local piano transcription workspace</p>
      <h1>From performance to score.</h1>
      <p className="page-lead">Bring in a performance, create a score, then listen, correct and export it.</p>

      <section aria-labelledby="architecture-heading">
        <h2 id="architecture-heading">How the app is put together</h2>
        <p>The browser is the workspace for projects, recordings and score review. A local API stores project data and accepts takes; a background worker processes submitted runs and writes score files. The API and worker share the same local data directory.</p>
        <div className="how-grid">
          <article className="how-step"><p className="step-label">01 / Bring in</p><h3>Choose a performance</h3><p>Upload audio or MIDI, record audio through your microphone, or capture notes from a connected MIDI keyboard.</p></article>
          <article className="how-step"><p className="step-label">02 / Process</p><h3>Make a score</h3><p>Audio is transcribed by the audio engine. MIDI already contains note and timing data, so it is converted directly into notation.</p></article>
          <article className="how-step"><p className="step-label">03 / Review</p><h3>Listen and refine</h3><p>Open the score, compare it with the original take, correct notes, and save revisions.</p></article>
          <article className="how-step"><p className="step-label">04 / Export</p><h3>Take it with you</h3><p>Download MusicXML or MIDI. PDF export is available when MuseScore is installed in the API environment.</p></article>
        </div>
      </section>

      <section aria-labelledby="after-heading">
        <h2 id="after-heading">What to do next</h2>
        <ol>
          <li>Create a project and choose an audio or MIDI input.</li>
          <li>Submit the take and follow the run status while it is processed.</li>
          <li>Open the score to listen, make corrections and export.</li>
        </ol>
        <p><Link to="/" className="btn-primary">Start a project</Link> <Link to="/library" className="btn-secondary">Open the library</Link></p>
        <p>For setup, detailed workflows, editing, exports and known limitations, read the <a href="https://vvicaretti.github.io/sheethappens/user-guide.html">full user guide</a>.</p>
      </section>
    </main>
  );
}
