import type { ReactNode } from "react";

const hero = `${import.meta.env.BASE_URL}brand/hero/`;

export function LandingHero({ description, children }: { description: ReactNode; children: ReactNode }) {
  return (
    <section className="home-hero" aria-labelledby="home-heading">
      <div>
        <p className="eyebrow">Piano transcription</p>
        <h1 id="home-heading">You play.<br /><span>We write.</span></h1>
        <p className="home-description">{description}</p>
        {children}
      </div>
      <picture>
        <source
          type="image/webp"
          srcSet={`${hero}hero-transcription-768.webp 768w, ${hero}hero-transcription-1200.webp 1200w, ${hero}hero-transcription-1536.webp 1536w`}
          sizes="(max-width: 760px) calc(100vw - 32px), 580px"
        />
        <img
          src={`${hero}hero-transcription${import.meta.env.MODE === "freenet" ? "-1200.webp" : ".png"}`}
          alt="An audio waveform becoming piano sheet music"
          width={1536}
          height={1024}
        />
      </picture>
    </section>
  );
}
