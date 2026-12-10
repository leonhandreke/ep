// The public share API (server/ep/api/share.py): ShareRead and ShareTrackRead.

export type ShareKind = "album" | "track" | "playlist";

export interface ShareTrack {
  number: string;
  title: string;
  artist: string;
  album: string | null;
  length_ms: number | null;
  cover_url: string | null;
  stream_url: string | null;
  download_url: string | null;
}

export interface Share {
  kind: ShareKind;
  id: string;
  title: string;
  artist: string | null;
  date: string | null;
  cover_url: string | null;
  length_ms: number | null;
  download_url: string | null;
  tracks: ShareTrack[];
}

export type Address = { kind: ShareKind; id: string };

/** The share an address names: /share/<album|track|playlist>/<id>. */
export function parseAddress(pathname: string): Address | null {
  const match = pathname.match(
    /^\/share\/(album|track|playlist)\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?$/i,
  );
  return match ? { kind: match[1] as ShareKind, id: match[2].toLowerCase() } : null;
}

export class NotFound extends Error {}

export async function loadShare({ kind, id }: Address, signal?: AbortSignal): Promise<Share> {
  const response = await fetch(`/api/share/${kind}/${id}`, { signal });
  if (response.status === 404 || response.status === 422) throw new NotFound();
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  return response.json();
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "–:––";
  const total = Math.round(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}` : `${minutes}:${seconds}`;
}

export function formatTotal(ms: number | null): string | null {
  if (ms == null) return null;
  if (ms < 60000) return `${Math.round(ms / 1000)} s`;
  const minutes = Math.round(ms / 60000);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}
