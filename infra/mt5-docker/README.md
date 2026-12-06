# MetaTrader 5 fleet in Docker

Five MetaTrader 5 terminals, each with its own demo account, running under Wine in Docker on one Linux server.
Python code on the same server drives each terminal through an RPyC bridge; a browser session (KasmVNC) is used
to log in to the broker once. Built in May 2026 so that the [platform](../../platform)'s MetaTrader 5 adapter could
trade from Linux instead of a Windows machine.

[Back to the trading branch](../../README.md)

## In short

- `compose.yaml` defines five identical services, `mt5-strategy-1` to `mt5-strategy-5`, each with its own volume,
  so a terminal keeps its installation and broker login across restarts.
- Instance *N* serves the RPyC bridge on `127.0.0.1:800N` and the KasmVNC web desktop on `127.0.0.1:300N`; both
  are reachable only from the server itself.
- `fleet.sh` builds, starts, stops and pings any subset of instances (`./fleet.sh up 1 2`), for a small server
  that cannot run all five.
- The hard part was getting the installer to run at all: Wine 11 made MetaTrader's installer report "A debugger
  has been found running in your system" and quit, so the image pins Wine 10.0.

## How it works

```
image/Dockerfile            linuxserver KasmVNC base (Debian bookworm) + Wine 10.0 from WineHQ, held at that version
image/Metatrader/start.sh   first-boot installer and launcher, run inside each container
image/root/defaults/        desktop autostart and menu
compose.yaml                five services sharing one image
fleet.sh                    helper: build / up / down / status / logs / restart / tail-start / test / clean-rebuild
nginx-mt5-vnc.conf          optional HTTPS reverse proxy for the five web desktops, one subdomain each
```

On first start, `start.sh` installs, in order: Wine Mono 10.3.0, MetaTrader 5 from MetaQuotes' installer (silent
mode), started in portable mode, then Python 3.9.13 for Windows inside Wine, then `rpyc==5.2.3`, `plumbum==1.7.0`,
`numpy<2` and the `MetaTrader5` package inside Wine. Last, it starts an RPyC classic server on port 8001 inside the
container and waits up to a minute for the port to open. Everything it prints also goes to `/config/start.log`,
so a failed first boot can be read afterwards (`./fleet.sh tail-start N`). Later starts skip the installed steps.

The platform's adapter connects to the bridge and calls the `MetaTrader5` package inside Wine. Its helper
`create_docker_adapter`, in `platform/src/algotrading_platform/adapters/mt5/__init__.py`, maps an
instance number to its port (1 to 8001, 2 to 8002).

## How to run

Needs a Linux x86_64 host (Wine does not run MetaTrader under QEMU or Rosetta), Docker with Compose v2, and, by the
private README's estimate, at least 8 GB of memory and about 30 GB of disk for five instances.

```bash
cp env.example .env
for i in 1 2 3 4 5; do              # one long random password per web desktop
  pw=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32)
  sed -i "s|^PASSWORD_$i=.*|PASSWORD_$i=$pw|" .env
done
chmod 600 .env

./fleet.sh build        # first build downloads Wine
./fleet.sh up 1         # first boot installs MetaTrader 5 and Python into the volume
./fleet.sh tail-start 1 # watch the install log
./fleet.sh test 1       # RPyC ping: prints PASS when the bridge answers
```

Then open a tunnel from your own computer, `ssh -L 3001:localhost:3001 user@<server>`, browse to
`http://localhost:3001` (or put `nginx-mt5-vnc.conf` with a TLS certificate in front), sign in with
`CUSTOM_USER` / `PASSWORD_1`, and log the terminal in to a demo
account. The login is stored in the instance's volume.

## Security

The RPyC bridge has no authentication, and a classic RPyC server runs any Python sent to it. In this copy it is
bound to `127.0.0.1`, so only code on the same server can reach it; from elsewhere, use an SSH tunnel. Inside the
container the RPyC server listens on `0.0.0.0`, so other containers on the same Docker network can reach port 8001
directly; do not attach untrusted containers to that network. The web desktops are bound to `127.0.0.1` as well and
use HTTP basic auth with a separate password per instance. They speak plain HTTP, so reach them through an SSH
tunnel (`ssh -L 3001:localhost:3001 user@<server>`) or through `nginx-mt5-vnc.conf` with a TLS certificate from
certbot, never as `http://<server address>`.

## Limitations

- **Demo accounts only.** The private README says that Wine on Linux was not considered stable enough for real
  money.
- **Not rebuilt for this copy.** There was no Docker host available when the copy was made, so the image was not
  built and no container was started. `compose.yaml` was checked by parsing it, and the shell scripts with
  `bash -n`.
- **Unpinned trading package.** `start.sh` installs whichever `MetaTrader5` package is newest at build time; its
  own comment says the newest release was chosen so that timeouts work and calls do not hang.
- **Stale notes in the private README.** It described a pinned `mt5linux==0.1.9` bridge; the final `start.sh`
  starts a plain RPyC server instead. This README describes the final scripts.

## What changed for this public copy

Copied from the private repository's last commit (30 May 2026), without its git history.

- **`compose.yaml`: bridge bound to localhost again, web-desktop passwords restored.** A 1 May commit ("Lock RPyC
  to loopback, give each VNC instance its own password") bound each bridge to `127.0.0.1` and gave each web desktop
  its own password. A 10 May rewrite published the bridges on all interfaces (`0.0.0.0:800N`) and dropped the
  passwords, while the private README still described the 1 May policy. Publishing an unauthenticated
  code-execution port in a public repository is not acceptable, so this copy keeps the 10 May file (named volumes,
  shared image, start options) with the 1 May port bindings and `CUSTOM_USER` / `PASSWORD_N` / `TZ` variables,
  and a comment at the top saying so.
- **`compose.yaml`: web desktops on localhost too.** Going one step further than the 1 May version, which published
  the web desktops (ports 3001 to 3005) on all interfaces, this copy binds them to `127.0.0.1`. They are reached
  through an SSH tunnel or the nginx proxy with TLS.
- **`env.example`: `TZ=UTC`** instead of Moscow time, matching the compose default.
- **`.env.example` renamed to `env.example`,** because this repository does not publish files named `.env*`.
- **`image/Dockerfile`:** the Wine version variable was renamed from `WINE_VER` to `WINE_VERSION` and its value
  unquoted (the value is unchanged), so that the repository's leak scanner does not read the Debian package version
  as an IP address.
- **`nginx-mt5-vnc.conf`:** a personal domain replaced by `example.com`; Russian comments translated.
- **`image/Metatrader/start.sh`:** one Russian comment translated.
- **Added:** `image/LICENSE-upstream.md`, because the image is a fork of
  [gmag11/MetaTrader5-Docker](https://github.com/gmag11/MetaTrader5-Docker) (MIT, © 2023 Germán Martín). The
  `Dockerfile`'s maintainer label is the upstream author's and was left as is.
- **Not copied:** the Russian README, replaced by this one.

## Timeline

From the private repository's commit history.

| When | What |
|---|---|
| 1 May 2026 | five-instance fleet; bridge locked to localhost, per-instance passwords; a day of install fixes ending with the Wine 10.0 pin |
| 8 May 2026 | named Docker volumes instead of host folders |
| 10 May 2026 | compose, `fleet.sh` and `start.sh` rewritten (the change this copy partly reverts) |
| 19 May 2026 | `start.sh` launches the terminal by its Windows path |
| 30 May 2026 | nginx reverse proxy for the web desktops |

Code: Mark Klementev with an AI coding assistant, as described in the trading branch's
[credits](../../README.md#credits-and-ai). The image builds on gmag11/MetaTrader5-Docker.
