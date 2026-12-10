import type { NextConfig } from "next";

// Built (`next build`): static files in out/, served by the EP server at /share, which
// answers every /share/<kind>/<id> with out/index.html (ep/api/share.py); the page reads
// the kind and ID from the address. In development (`next dev`): the same paths are
// rewritten to the page, and /api goes to the server (EP_SERVER, default localhost:8000).
const dev = process.env.NODE_ENV === "development";
const server = process.env.EP_SERVER ?? "http://localhost:8000";

const config: NextConfig = {
  basePath: "/share",
  ...(dev
    ? {
        async rewrites() {
          return [
            { source: "/:kind(album|track|playlist)/:id", destination: "/" },
            { source: "/api/:path*", destination: `${server}/api/:path*`, basePath: false },
          ];
        },
      }
    : { output: "export" }),
};

export default config;
