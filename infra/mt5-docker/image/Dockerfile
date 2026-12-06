FROM ghcr.io/linuxserver/baseimage-kasmvnc:debianbookworm

# set version label
ARG BUILD_DATE
ARG VERSION
LABEL build_version="Metatrader Docker:- ${VERSION} Build-date:- ${BUILD_DATE}"
LABEL maintainer="gmartin"

ENV TITLE=Metatrader5
ENV WINEPREFIX="/config/.wine"
ENV WINEDEBUG=-all

# Install all packages in a single layer to reduce image size
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    wget \
    curl \
    gnupg2 \
    software-properties-common \
    ca-certificates \
    && mkdir -pm755 /etc/apt/keyrings \
    && wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key \
    && wget -NP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources \
    && dpkg --add-architecture i386 \
    && apt-get update \
    # Pin Wine to 10.0 — Wine 11 (released Dec 2025) reimplemented
    # NtQueryInformationProcess(ProcessDebugPort), which MT5's mt5setup.exe
    # reads as "A debugger has been found running in your system" and aborts.
    # Wine 10 doesn't trigger that check.
    && WINE_VERSION=10.0.0.0~bookworm-1 \
    && apt-get install --install-recommends -y \
         winehq-stable=$WINE_VERSION \
         wine-stable=$WINE_VERSION \
         wine-stable-amd64=$WINE_VERSION \
         wine-stable-i386:i386=$WINE_VERSION \
    && apt-mark hold winehq-stable wine-stable wine-stable-amd64 wine-stable-i386 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/* /etc/apt/keyrings/winehq-archive.key


COPY /Metatrader /Metatrader
RUN chmod +x /Metatrader/start.sh
COPY /root /

EXPOSE 3000 8001
VOLUME /config
