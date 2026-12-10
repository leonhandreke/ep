# The share page (share/): a Next.js app exported as static files, served at /share.
FROM node:24-slim AS share
WORKDIR /share
COPY share/package.json share/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY share/ ./
RUN npm run build

FROM python:3.15-slim-trixie

# ffprobe reads duration and codec of audio files (ep.probe); ffmpeg remuxes yt-dlp's
# audio downloads; fpcalc (libchromaprint-tools) fingerprints radio slices for AcoustID
# (ep.fingerprint). yt-dlp and Deno (its JavaScript runtime for YouTube) are Python
# dependencies (yt-dlp[default,deno]), in the virtualenv.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libchromaprint-tools

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first (cached layer), then the project itself.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked
COPY --from=share /share/out /app/share/out

EXPOSE 8000
CMD ["uvicorn", "ep.main:app", "--host", "0.0.0.0", "--port", "8000"]
