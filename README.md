# CriderCloud

CriderCloud is a single-owner file workspace. The browser UI and authenticated API are served by the same local Python process. SQLite stores metadata and the filesystem stores bytes. The browser uses relative URLs and assets bundled in the application.

## Private deployment on pve

Defaults use decimal units. The quota is 10 GB (10,000,000,000 bytes) and uploads are capped at 1 GB (1,000,000,000 bytes). Files in the recycle bin count until explicitly purged. A separate 12 GB disk reserve protects other services. Up to four simultaneous uploads can reserve quota, each in a SQLite write transaction. The browser uploads a bounded stream. Original multipart clients are supported and reserve a conservative allowance for framing and spooling. Recycle bin contents can be restored, or permanently deleted after confirmation.

1. Provision a dedicated non-login system account called `cridercloud`. Put the validated commit under `/opt/cridercloud/app`. Create a separate virtual environment at `/opt/cridercloud/venv` and install `requirements.lock`.
2. Create `/etc/cridercloud` mode 0700, install the example environment file at `service.env` mode 0600, and provision a random owner password of 20 or more characters at `owner-password` mode 0600. Keep these files outside Git. The login username is `owner`.
3. Install `deploy/cridercloud.service`, verify port 18194 is available on loopback, and enable and start the unit. Its state directory is `/var/lib/cridercloud` with `metadata.sqlite3` and the `objects` directory. Use one worker process per shared state directory. The service automatically recovers unfinished uploads or purges on restart.
4. Verify the local API before attaching it to Tailscale. Check existing active routes and choose an unused HTTPS port. On the audited pve configuration, run `tailscale serve --bg --https=11443 http://127.0.0.1:18194`. Use Serve only. Check the effective port ACL and access from a second authorized device.

To obtain the initial password locally, an authorized administrator can run `sudo cat /etc/cridercloud/owner-password` in their own pve terminal. A private password manager can store it. Rotate by replacing the protected file and restarting only CriderCloud.

Diagnostics use `systemctl status cridercloud` and `journalctl -u cridercloud`. For a consistent filesystem backup, stop only CriderCloud, snapshot/copy its private state and protected config to an authorized backup location, then start it again. Keep access private and verify a restore separately. Roll back ingress with `tailscale serve --https=11443 off`; roll back app deployment by stopping/disabling only `cridercloud.service` and retaining the data directory. Never reset all Serve routes for this deployment.

## Development verification

In an isolated venv, install `requirements-test.txt` and run `python -B -m unittest discover -s tests -v` plus `node --check frontend/app.js`. The test quota is intentionally small so quota and concurrency checks do not fill the host disk. Production settings are read from the service configuration.

CriderCloud currently supports a single authenticated owner and has no file sharing, client synchronization, external storage, or code execution. Backups are operator-managed.
