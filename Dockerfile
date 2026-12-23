# Stage 1: Builder — installs runtime dependencies only; no test tooling.
# Digest pinned to python:3.12.16-slim. Refresh on dependency-bump rotations:
#   docker pull python:3.12.16-slim && docker inspect --format='{{index .RepoDigests 0}}' python:3.12.16-slim
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# No build toolchain is installed: every pinned dependency in requirements.lock
# ships a prebuilt cp312 wheel for both linux/amd64 and linux/arm64, and the
# project itself is pure Python, so nothing is ever compiled from an sdist and
# gcc is never invoked. This shaves the apt layer (and its slow dpkg unpack)
# off both arch builds. If a future dependency lacks a wheel for a target arch,
# the build fails loudly at the pip step below — reinstate build-essential
# (plus rust, for pyo3/maturin packages such as cryptography or pydantic-core)
# at that point.
WORKDIR /app
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy README.md so `pip install .` can read the readme field in pyproject.toml.
COPY README.md ./
COPY pyproject.toml ./
COPY requirements.lock ./
COPY src/ src/
# Pin all transitive dependencies to the audited versions in requirements.lock,
# then install the project itself (which re-uses the already-installed deps),
# then pre-compile the whole venv to .pyc so the runtime image starts with
# bytecode already present. compileall writes bytecode regardless of
# PYTHONDONTWRITEBYTECODE, and COPYing the venv preserves the .py mtimes so the
# .pyc files stay valid in the final stage (both stages pin the same digest, so
# the interpreter that compiled them matches the one that loads them).
RUN pip install --no-cache-dir --require-hashes -r requirements.lock \
    && pip install --no-cache-dir --no-deps . \
    && python -m compileall -q /opt/venv

# Stage: ffmpeg — a static ffmpeg with only what mediaman runs: "Reduce loud sounds"
# levels AAC audio (ADTS) and remuxes MPEG-TS, and the player's text subtitles are
# read out of Matroska and MP4 files as SubRip (zlib for Matroska's compressed
# tracks). A distro ffmpeg pulls in
# hundreds of MB of codec libraries; this binary is a few MB. Source is the
# official release tarball, pinned by SHA256 (the build fails on a mismatch).
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS ffmpeg

ARG FFMPEG_VERSION=7.1.5
ARG FFMPEG_SHA256=de668509caf9e35e3cd162473441fdb29538c6d96ed080292b3cf9e6fc5d558f

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl xz-utils zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL --retry 3 -o ffmpeg.tar.xz "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz" \
    && echo "${FFMPEG_SHA256}  ffmpeg.tar.xz" | sha256sum -c - \
    && tar -xJf ffmpeg.tar.xz --strip-components=1 \
    && ./configure \
        --disable-everything --disable-autodetect --disable-network \
        --disable-doc --disable-debug --disable-ffplay --disable-ffprobe \
        --disable-avdevice --disable-swscale --disable-x86asm \
        --enable-static --disable-shared \
        --enable-protocol=pipe,file --enable-zlib \
        --enable-demuxer=aac,mpegts,matroska,mov --enable-muxer=adts,mpegts,srt \
        --enable-decoder=aac,subrip,srt,ass,ssa,webvtt,movtext,text --enable-encoder=aac,subrip \
        --enable-parser=aac,h264,hevc \
        --enable-bsf=aac_adtstoasc,h264_mp4toannexb,hevc_mp4toannexb,extract_extradata \
        --enable-filter=acompressor,alimiter,aresample,aformat,anull,abuffer,abuffersink,buffer,buffersink,format,null,copy \
    && make -j"$(nproc)" \
    && strip ffmpeg \
    && install -m 0755 ffmpeg /usr/local/bin/ffmpeg

# Stage 2: Production — lean image; no build tools, no test deps.
# Same digest as the builder stage — both must match for reproducible builds.
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# PYTHONDONTWRITEBYTECODE is deliberately NOT set in the runtime stage (only in
# the builder). The venv copied from the builder already ships pre-compiled
# .pyc, so imports are fast; leaving bytecode writing enabled lets Python cache
# any lazily-imported module on first use instead of recompiling it every time.
ENV PYTHONUNBUFFERED=1
# glibc makes one malloc arena per thread (up to 8 per core); with many pool threads that fragments
# and holds memory the process never gives back, so cap them at two.
ENV MALLOC_ARENA_MAX=2
# Blocks of 128 KiB and up go back to the system when freed. Set here, the two also stop glibc
# from raising them by itself, after which it keeps what a film's segments took.
ENV MALLOC_MMAP_THRESHOLD_=131072 MALLOC_TRIM_THRESHOLD_=131072

# Create a fixed UID/GID 1000:1000 so the container always owns /data
# with a predictable numeric identity. The compose file does not need to
# override `user:` — it is documented but redundant now and has been removed.
RUN groupadd --gid 1000 mediaman \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin mediaman
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
# Outbound TLS (TMDB, OpenAI, mail, OMDb, Plex and the Arrs over https) runs on
# this image's OpenSSL. From 3.5 it offers the hybrid post-quantum X25519MLKEM768
# key exchange by default, and neither Python's ssl nor urllib3 replaces the group
# list. A base image with an older OpenSSL fails the build here rather than
# silently falling back to classical key exchange.
RUN /opt/venv/bin/python -c "import ssl, sys; \
ssl.OPENSSL_VERSION_INFO >= (3, 5) or sys.exit('OpenSSL 3.5+ is needed for post-quantum TLS, got ' + ssl.OPENSSL_VERSION); \
print(ssl.OPENSSL_VERSION)"
# ffmpeg levels the sound server-side for the "Reduce loud sounds" option.
COPY --from=ffmpeg /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
# A wrong configure fails the image build here, not at the first playback.
RUN ffmpeg -hide_banner -encoders | grep -qw aac \
    && ffmpeg -hide_banner -muxers | grep -qw adts \
    && ffmpeg -hide_banner -muxers | grep -qw mpegts \
    && ffmpeg -hide_banner -filters | grep -qw acompressor \
    && ffmpeg -hide_banner -filters | grep -qw alimiter \
    && ffmpeg -hide_banner -filters | grep -qw aresample \
    && ffmpeg -hide_banner -demuxers | grep -qw matroska \
    && ffmpeg -hide_banner -demuxers | grep -qw mov \
    && ffmpeg -hide_banner -encoders | grep -qw subrip \
    && ffmpeg -hide_banner -muxers | grep -qw srt
ENV PATH="/opt/venv/bin:$PATH"
# The app's own leveller, with its exact ffmpeg arguments, levels two real segments (the second
# warmed up by the first), and its subtitle reader takes a text subtitle out of a Matroska file,
# or the build fails.
RUN --mount=type=bind,source=tests/fixtures/level,target=/tmp/level \
    --mount=type=bind,source=tests/fixtures/subtitles,target=/tmp/subtitles \
    python -c "import pathlib, sys; \
from mediaman.domain.library.metadata.plex_level import find_leveller; \
from mediaman.domain.library.metadata.subtitle_files import _extract; \
leveller = find_leveller() or sys.exit('no working ffmpeg'); \
first, second = (pathlib.Path('/tmp/level', n).read_bytes() for n in ('00000.ts', '00001.ts')); \
out = leveller.level(second, leveller.level(first).tail); \
print('levelled two segments, the second', len(second), '->', len(out.data), 'bytes'); \
vtt = _extract('/tmp/subtitles/text.mkv', 0, 0, 5); \
'Signs.' in vtt or sys.exit('no subtitle read: ' + vtt); \
print('read a text subtitle out of a Matroska file')"

RUN mkdir -p /data && chown mediaman:mediaman /data
VOLUME /data

# Run as non-root uid/gid 1000:1000 (mediaman user created above).
USER mediaman
EXPOSE 8282

# Simple liveness check. /healthz returns 200 when the app is up.
# Reads MEDIAMAN_PORT at probe time so a custom port flows through; falls
# back to 8282 when unset (matches the EXPOSE / config defaults).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ.get('MEDIAMAN_PORT', '8282') + '/healthz')" \
        || exit 1

CMD ["mediaman"]
