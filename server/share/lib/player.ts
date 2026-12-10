"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { Share } from "./api";

export interface PlayerState {
  /** The track loaded (index into share.tracks), if any. */
  current: number | null;
  playing: boolean;
  /** Seconds into the current track, and its length (NaN until known). */
  position: number;
  duration: number;
}

export interface Player extends PlayerState {
  /** Play a track, or pause/resume it if it is the current one. */
  toggle: (index: number) => void;
  /** Seek the current track to a fraction of its length. */
  seek: (fraction: number) => void;
}

/** One audio element for the page: plays a share's tracks in turn. */
export function usePlayer(share: Share | null): Player {
  const audio = useRef<HTMLAudioElement | null>(null);
  const [state, setState] = useState<PlayerState>({
    current: null,
    playing: false,
    position: 0,
    duration: NaN,
  });
  const current = useRef<number | null>(null);

  const load = useCallback(
    (index: number) => {
      const element = audio.current;
      const track = share?.tracks[index];
      if (!element || !track?.stream_url) return;
      current.current = index;
      element.src = track.stream_url;
      const lengthSeconds = track.length_ms != null ? track.length_ms / 1000 : NaN;
      setState({ current: index, playing: true, position: 0, duration: lengthSeconds });
      void element.play().catch(() => setState((s) => ({ ...s, playing: false })));
      if ("mediaSession" in navigator && share) {
        const artwork = track.cover_url ?? share.cover_url;
        navigator.mediaSession.metadata = new MediaMetadata({
          title: track.title,
          artist: track.artist,
          album: track.album ?? share.title,
          artwork: artwork ? [{ src: new URL(artwork, location.href).href }] : [],
        });
      }
    },
    [share],
  );

  const next = useCallback(
    (from: number, step: number) => {
      if (!share) return null;
      for (let i = from + step; i >= 0 && i < share.tracks.length; i += step) {
        if (share.tracks[i].stream_url) return i;
      }
      return null;
    },
    [share],
  );

  useEffect(() => {
    const element = new Audio();
    element.preload = "none";
    audio.current = element;
    const update = () =>
      setState((s) => ({
        ...s,
        position: element.currentTime,
        duration: Number.isFinite(element.duration) ? element.duration : s.duration,
      }));
    const onPlay = () => setState((s) => ({ ...s, playing: true }));
    const onPause = () => setState((s) => ({ ...s, playing: false }));
    element.addEventListener("timeupdate", update);
    element.addEventListener("durationchange", update);
    element.addEventListener("play", onPlay);
    element.addEventListener("pause", onPause);
    return () => {
      element.pause();
      element.removeAttribute("src");
      element.removeEventListener("timeupdate", update);
      element.removeEventListener("durationchange", update);
      element.removeEventListener("play", onPlay);
      element.removeEventListener("pause", onPause);
      audio.current = null;
    };
  }, []);

  // At the end of a track, the next one that plays.
  useEffect(() => {
    const element = audio.current;
    if (!element) return;
    const onEnded = () => {
      const following = current.current == null ? null : next(current.current, 1);
      if (following != null) load(following);
      else setState((s) => ({ ...s, playing: false, position: 0 }));
    };
    element.addEventListener("ended", onEnded);
    return () => element.removeEventListener("ended", onEnded);
  }, [load, next]);

  const toggle = useCallback(
    (index: number) => {
      const element = audio.current;
      if (!element) return;
      if (current.current === index) {
        if (element.paused) void element.play();
        else element.pause();
      } else {
        load(index);
      }
    },
    [load],
  );

  const seek = useCallback((fraction: number) => {
    const element = audio.current;
    if (!element || current.current == null) return;
    const duration = Number.isFinite(element.duration) ? element.duration : NaN;
    if (Number.isFinite(duration)) element.currentTime = Math.max(0, Math.min(1, fraction)) * duration;
  }, []);

  // Lock screen and media keys.
  useEffect(() => {
    if (!("mediaSession" in navigator)) return;
    const session = navigator.mediaSession;
    session.setActionHandler("play", () => void audio.current?.play());
    session.setActionHandler("pause", () => audio.current?.pause());
    session.setActionHandler("nexttrack", () => {
      const following = current.current == null ? null : next(current.current, 1);
      if (following != null) load(following);
    });
    session.setActionHandler("previoustrack", () => {
      const before = current.current == null ? null : next(current.current, -1);
      if (before != null) load(before);
    });
    return () => {
      for (const action of ["play", "pause", "nexttrack", "previoustrack"] as const) {
        session.setActionHandler(action, null);
      }
    };
  }, [load, next]);

  return { ...state, toggle, seek };
}
