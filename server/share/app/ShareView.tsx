"use client";

import { useRef, useState } from "react";
import { formatDuration, formatTotal, type Share, type ShareTrack } from "@/lib/api";
import { usePlayer, type Player } from "@/lib/player";
import { Frame } from "./Frame";

const LABELS = { album: "Album", track: "Track", playlist: "Playlist" } as const;

export function ShareView({ share }: { share: Share }) {
  const player = usePlayer(share);
  return (
    <Frame label={LABELS[share.kind]}>
      {share.kind === "track" ? (
        <SingleTrack share={share} player={player} />
      ) : (
        <Collection share={share} player={player} />
      )}
    </Frame>
  );
}

// An album or a playlist: the cover up front, the tracks below.

function Collection({ share, player }: { share: Share; player: Player }) {
  const playable = share.tracks.filter((t) => t.stream_url).length;
  const first = share.tracks.findIndex((t) => t.stream_url);
  const year = share.date?.slice(0, 4);
  const meta = [
    year,
    `${share.tracks.length} ${share.tracks.length === 1 ? "track" : "tracks"}`,
    formatTotal(share.length_ms),
  ].filter(Boolean);
  const anyPlaying = player.current != null && player.playing;
  const playlist = share.kind === "playlist";

  return (
    <article className="collection">
      <section className="hero">
        {share.cover_url ? (
          <Cover src={share.cover_url} alt={`Cover of ${share.title}`} />
        ) : playlist ? (
          <Mosaic tracks={share.tracks} />
        ) : null}
        <div className="heading">
          <h1>{share.title}</h1>
          {share.artist && <p className="artist">{share.artist}</p>}
          <p className="meta">{meta.join(" · ")}</p>
          <div className="actions">
            {first >= 0 && (
              <button
                type="button"
                className="action primary"
                onClick={() => player.toggle(player.current ?? first)}
              >
                <PlayIcon playing={anyPlaying} />
                <span>{anyPlaying ? "Pause" : "Play"}</span>
              </button>
            )}
            {share.download_url && (
              <a className="action" href={share.download_url} download>
                <DownloadIcon />
                <span>Download ZIP</span>
              </a>
            )}
          </div>
          {playable < share.tracks.length && (
            <p className="note">
              {playable === 0
                ? "None of these tracks can be played here."
                : `${share.tracks.length - playable} of these tracks cannot be played here.`}
            </p>
          )}
        </div>
      </section>

      <ol className="tracks">
        {share.tracks.map((track, index) => (
          <TrackRow
            key={index}
            track={track}
            index={index}
            player={player}
            showArtist={playlist || track.artist !== share.artist}
            showCover={playlist}
          />
        ))}
      </ol>
    </article>
  );
}

function TrackRow({
  track,
  index,
  player,
  showArtist,
  showCover,
}: {
  track: ShareTrack;
  index: number;
  player: Player;
  showArtist: boolean;
  showCover: boolean;
}) {
  const active = player.current === index;
  const playable = track.stream_url != null;
  const length = active && Number.isFinite(player.duration) ? player.duration * 1000 : track.length_ms;
  return (
    <li className={`track${active ? " active" : ""}${playable ? "" : " unplayable"}`}>
      <span className="number">{track.number}</span>
      <PlayButton
        playing={active && player.playing}
        disabled={!playable}
        onClick={() => player.toggle(index)}
        label={`${active && player.playing ? "Pause" : "Play"} ${track.title}`}
      />
      {showCover && (
        <Picture
          className="thumb"
          src={track.cover_url}
          fallback={<span className="thumb blank" aria-hidden="true" />}
        />
      )}
      <div className="body">
        <div className="line">
          <span className="title">{track.title}</span>
          {showArtist && <span className="by">{track.artist}</span>}
        </div>
        <Progress
          active={active}
          position={active ? player.position : 0}
          duration={active ? player.duration : NaN}
          onSeek={player.seek}
        />
      </div>
      <span className="time">
        {active && (player.playing || player.position > 0) ? (
          <>
            {formatDuration(player.position * 1000)}
            <span className="of"> / {formatDuration(length)}</span>
          </>
        ) : (
          formatDuration(track.length_ms)
        )}
      </span>
    </li>
  );
}

// One track: a poster of it.

function SingleTrack({ share, player }: { share: Share; player: Player }) {
  const track = share.tracks[0];
  const active = player.current === 0;
  const playing = active && player.playing;
  const length = active && Number.isFinite(player.duration) ? player.duration * 1000 : track.length_ms;
  return (
    <article className="single">
      <div className="poster">
        {share.cover_url ? (
          <Cover src={share.cover_url} alt={`Cover of ${share.title}`} />
        ) : (
          <Composition />
        )}
        {track.stream_url && (
          <button
            type="button"
            className={`big-play${playing ? " playing" : ""}`}
            onClick={() => player.toggle(0)}
            aria-label={playing ? "Pause" : "Play"}
          >
            <PlayIcon playing={playing} />
          </button>
        )}
      </div>
      <div className="details">
        <h1>{track.title}</h1>
        <p className="artist">{track.artist}</p>
        {track.album && <p className="meta">from {track.album}</p>}
        {track.stream_url ? (
          <div className="scrubber">
            <Progress
              active={active}
              position={active ? player.position : 0}
              duration={active ? player.duration : NaN}
              onSeek={player.seek}
              thick
            />
            <div className="times">
              <span>{formatDuration(active ? player.position * 1000 : 0)}</span>
              <span>{formatDuration(length)}</span>
            </div>
          </div>
        ) : (
          <p className="note">This track cannot be played here.</p>
        )}
        {share.download_url && (
          <div className="actions">
            <a className="action" href={share.download_url} download>
              <DownloadIcon />
              <span>Download</span>
            </a>
          </div>
        )}
      </div>
    </article>
  );
}

// Pieces.

/** An image, or ``fallback`` if there is none or it does not load (a file's picture is
 * only looked for on the first request, and may not be there). */
function Picture({
  src,
  fallback,
  className,
  alt = "",
}: {
  src: string | null;
  fallback: React.ReactNode;
  className?: string;
  alt?: string;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  if (!src || failed === src) return <>{fallback}</>;
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={className} src={src} alt={alt} loading="lazy" onError={() => setFailed(src)} />;
}

function Cover({ src, alt }: { src: string; alt: string }) {
  return (
    <div className="cover">
      <span className="backdrop" aria-hidden="true" />
      <span className="dot" aria-hidden="true" />
      <Picture src={src} alt={alt} fallback={<Shapes />} />
    </div>
  );
}

/** A playlist's cover: up to four of its tracks' covers, shapes for the rest. */
function Mosaic({ tracks }: { tracks: ShareTrack[] }) {
  const covers = [...new Set(tracks.map((t) => t.cover_url).filter((u): u is string => !!u))].slice(0, 4);
  if (covers.length === 0) return <Composition />;
  const tiles: (string | null)[] = covers.length === 1 ? covers : [...covers, null, null, null].slice(0, 4);
  const tile = (i: number) => <span key={i} className={`tile tile-${i}`} aria-hidden="true" />;
  return (
    <div className="cover">
      <span className="backdrop" aria-hidden="true" />
      <span className="dot" aria-hidden="true" />
      <div className={`mosaic${covers.length === 1 ? " one" : ""}`}>
        {tiles.map((src, i) => (src ? <Picture key={i} src={src} fallback={tile(i)} /> : tile(i)))}
      </div>
    </div>
  );
}

/** Where there is no picture: circle, square, triangle. */
function Composition() {
  return (
    <div className="cover composition" aria-hidden="true">
      <span className="backdrop" />
      <Shapes />
    </div>
  );
}

function Shapes() {
  return (
    <div className="canvas" aria-hidden="true">
      <span className="c-circle" />
      <span className="c-square" />
      <span className="c-triangle" />
      <span className="c-bar" />
    </div>
  );
}

function Progress({
  active,
  position,
  duration,
  onSeek,
  thick = false,
}: {
  active: boolean;
  position: number;
  duration: number;
  onSeek: (fraction: number) => void;
  thick?: boolean;
}) {
  const bar = useRef<HTMLDivElement>(null);
  const fraction = Number.isFinite(duration) && duration > 0 ? Math.min(1, position / duration) : 0;
  const seekable = active && Number.isFinite(duration);
  const seekTo = (clientX: number) => {
    const rect = bar.current?.getBoundingClientRect();
    if (rect && rect.width > 0) onSeek((clientX - rect.left) / rect.width);
  };
  return (
    <div
      ref={bar}
      className={`progress${thick ? " thick" : ""}${seekable ? " seekable" : ""}`}
      role="slider"
      aria-label="Position"
      aria-valuemin={0}
      aria-valuemax={Math.round(Number.isFinite(duration) ? duration : 0)}
      aria-valuenow={Math.round(position)}
      tabIndex={seekable ? 0 : -1}
      onPointerDown={(e) => {
        if (!seekable) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        seekTo(e.clientX);
      }}
      onPointerMove={(e) => {
        if (seekable && e.currentTarget.hasPointerCapture(e.pointerId)) seekTo(e.clientX);
      }}
      onKeyDown={(e) => {
        if (!seekable) return;
        const step = 5 / duration;
        if (e.key === "ArrowRight") onSeek(fraction + step);
        if (e.key === "ArrowLeft") onSeek(fraction - step);
      }}
    >
      <span className="rail" />
      <span className="fill" style={{ transform: `scaleX(${fraction})` }} />
    </div>
  );
}

function PlayButton({
  playing,
  disabled,
  onClick,
  label,
}: {
  playing: boolean;
  disabled: boolean;
  onClick: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      className={`play${playing ? " playing" : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
    >
      <PlayIcon playing={playing} />
    </button>
  );
}

function PlayIcon({ playing }: { playing: boolean }) {
  return playing ? (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="6" y="5" width="4" height="14" />
      <rect x="14" y="5" width="4" height="14" />
    </svg>
  ) : (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <polygon points="7,4.5 20,12 7,19.5" />
    </svg>
  );
}

function DownloadIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="11" y="3" width="2" height="11" />
      <polygon points="6,10 18,10 12,17" />
      <rect x="4" y="19" width="16" height="2" />
    </svg>
  );
}
