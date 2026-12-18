# Security policy

## What this project touches

- **The service** talks to Podman only through its own proxy (`python -m image_keeper proxy`, a second
  container from the same image). The proxy passes on four requests: `GET /images/json`,
  `GET /images/<name>/get` (`save` of one image), `GET /_ping` and `GET /version`. Containers, events,
  search, `POST`, `DELETE`, exec and the libpod API get 403 and never reach Podman, so the service can
  read images but can't start, stop, change or delete anything. The request that goes to Podman is
  built anew from the checked path; the client's headers are dropped.
- **The proxy** has no network at all. It listens on a unix socket (`600`, root) in the volume
  `image-keeper-proxy`, which only the service mounts, read only. Nothing on the host network can reach
  it. The proxy itself has the Podman socket, and with it everything Podman can do: it is the part to
  keep small, and it is about 150 lines of Python in `image_keeper/proxy.py`.
- **Both containers** are root inside, without a user namespace, but with all capabilities dropped,
  `no-new-privileges`, a read-only root file system and memory and process limits. SELinux separation
  is off for both (`SecurityLabelDisable=true`): the proxy has to connect to the socket of the container
  runtime, and the service reads `/etc/containers/systemd` without relabeling that system folder.
- **The service** can read every Quadlet file (with whatever settings other units keep there, such as
  passwords in `Environment=`) and, through the proxy, every image. It has a network to reach Telegram.
  If it were taken over, that is what could leak. It writes only to `/var/lib/image-keeper`.
- **Port 9890** (`/health`, `/metrics`) is not published, but the host itself and the containers on the
  `image-keeper` network can open it. It gives counts and image names, no secrets.
- **The host hook** (`/usr/local/sbin/image-keeper`) runs as root before every Quadlet container starts.
  It only reads the copies and runs `podman load`, and only for an image the unit itself names, that
  matches `KEEP_REGEX` and is not pinned by digest. Unit names are checked against a strict pattern.
- **The copies folder can be written by the service.** So the hook trusts nothing in it: a copy is
  unpacked into a folder only root can open, and loaded only if its `manifest.json` has exactly the form
  `podman save` writes and holds exactly one image with exactly the name the unit asks for (otherwise
  `podman load` would also tag any other name in it). A link in place of a copy is not followed. The
  outbox for late messages is written from inside the real folder and never over an existing file. The
  hook keeps its alert state in `/run/image-keeper`, which only root can write to.
  What is left: whoever can write to `/var/lib/image-keeper` chooses what a missing image is replaced
  with, under its own name. Only root and the service can write there.
- **The settings files** are read as plain `KEY=value` lines, the way `podman --env-file` reads them:
  nothing in them is run, the hook takes only its own keys and ignores the environment of the unit that
  starts. A file that is not owned by root, or that the group or others can write to, is ignored.
- The bot token goes to `curl` through stdin (not the command line) and is never written to a log.
  Telegram is the only address the service connects to; `TG_API_URL` can point to your own Bot API server.
- Everything that comes from image and unit names is HTML-escaped before it goes into a message.
- `install.sh` turns on `podman.socket` if it is off: the proxy needs it.

## What the copies give away

A copy is the whole image: anything that was built into it (files, environment, history) is in the copy.
The copies folder is `700 root`; keep it out of backups that other people can read, or treat those
backups like the images themselves.

## Reporting a vulnerability

Please use GitHub's private reporting: **Security → Report a vulnerability** on this repository.
Do not open a public issue for security problems. You can expect a first answer within a week.

## Supported versions

Only the latest release.
