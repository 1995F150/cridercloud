# CriderCloud

CriderCloud stores files and metadata on the private server. Open the configured Tailscale HTTPS address and sign in as `owner` with the existing owner password. From the hamburger menu, open Settings and choose Create sign-up link. Copy the link and send it to someone with authorized tailnet access. Each link allows one account registration and expires after 48 hours. The owner can revoke unused links.

Each user gets a private 10 GB quota in decimal units, including the recycle bin. The site has a configurable 40 GB combined cap, a 12 GB free disk reserve, and a 1 GB raw upload limit. Legacy multipart requests are limited to 1 MB to keep request data from spooling to disk. Up to four concurrent uploads reserve capacity transactionally. Server capacity may reduce available space below an account's allocation.

File contents are encrypted on disk with chunk-authenticated AES-256-GCM. Existing file objects are assigned to the owner and migrated by verifying a decrypted SHA-256 before atomic replacement. Files are decrypted on authorized downloads. SQLite metadata, including filenames and user names, is protected by filesystem permissions. Passwords created through sign-up are salted and hashed using scrypt. The existing owner password file remains protected by root filesystem permissions. HTTPS is required for browser sessions. The server can decrypt stored files, and historical plaintext copies in independent backups or disk snapshots are outside this migration.

## File previews

File lists show extensions and lazy-load image thumbnails for supported images up to 8 MiB. Click a supported image, PDF, or video filename for its browser preview. Video support depends on the browser and the file's codec. Downloads remain available, and PDF previews can be opened in a separate tab.

## Browser editing

Click a text or source filename to open the paged viewer, then choose **Edit** when available. **New text file** starts a blank editor. The viewer renders uploaded markup as inert source, with line numbers, syntax coloring, wrap, themes, font size and search. Search examines up to eight pages per pass. Files over 1 MiB can be copied page by page or downloaded. UTF-8 files belonging to supported text types can be edited up to 1 MiB. UTF-16 with a byte-order mark is preview-only. Named sensitive files and unsupported binary files use the existing authenticated download route. Edit supports find/replace, indentation, native undo/redo, Save As and Ctrl/Cmd+S. Each save keeps the older contents in a downloadable sibling named with a `.previous-` timestamp suffix. The older copy counts against the quota. To recover it, download it and upload it under a chosen filename. An editor opened before another save must reopen the current file before submitting changes.

## Deployment and maintenance

1. Provision a dedicated system account named `cridercloud`. Install the validated source under `/opt/cridercloud/app` and the packages from `requirements.lock` in `/opt/cridercloud/venv`.
2. Store the existing owner password in root-only `/etc/cridercloud/owner-password`. For a new installation, create an owner password of at least 20 characters.
3. Provision a 32-byte random storage key once as root with `(umask 077; set -C; head -c 32 /dev/urandom > /etc/cridercloud/storage-key)`. Save a protected backup of the key separately. Restoring file contents requires this key. Avoid regenerating it on an existing store.
4. Install `deploy/cridercloud.service` and use `deploy/service.env.example` as the basis for `/etc/cridercloud/service.env`. The service uses systemd credentials and listens on loopback. Run `systemctl daemon-reload` and `systemctl enable --now cridercloud`.
5. Confirm the dedicated HTTPS port is free in `tailscale serve status` before adding a private route with `tailscale serve --bg --https=11443 http://127.0.0.1:18194`. Access requires tailnet authorization and application sign-in. For a LAN-only installation, provide a separate trusted HTTPS ingress before accepting credentials.

For diagnostics use `systemctl status cridercloud` and `journalctl -u cridercloud`. For a consistent backup, stop only CriderCloud, copy its private state and protected configuration to a restricted backup location, and start it again. Verify restores in a separate location. For emergency rollback, disable only `cridercloud.service` and retain the state and key, then deploy an encryption-compatible build. A pre-encryption build requires a separately restored or decrypted dataset. To roll back just the CriderCloud HTTPS route, use `tailscale serve --https=11443 off`.

## Validation

In an isolated virtual environment, install `requirements-test.txt`, then run `python -B -m unittest discover -s tests -v` and `node --check frontend/app.js`.
