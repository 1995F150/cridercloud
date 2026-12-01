# CriderCloud 2.0 implementation report

## Deployment status

Phase 1 is deployed on pve. The update was developed on the isolated local branch `cridercloud-2.0-phase-1` and exercised on a loopback-only staging instance with synthetic data. The existing LAN HTTPS and Tailscale routes serve the same release. Phases 2–6 remain open.

## Completed and verified

- Inert source and text previews cover recognized plain text, programming, data and configuration filenames plus bounded detection for extensionless files. The backend checks allowed names and decodes a bounded content sample. HTML, Markdown and RTF appear as source text. Unsupported binaries show metadata and a download link.
- The code viewer includes lightweight syntax coloring, line numbers, word wrap, font controls, dark/light themes, an expanded view, clipboard actions, and bounded paging and search. Full-file clipboard support is capped at 1 MiB. Search inspects up to eight pages per action. UTF-8 and BOM-marked UTF-16 decode locally. UTF-16 is preview-only.
- The UTF-8 editor preserves the 1 MiB limit and adds find/replace, indentation, native textarea undo/redo, Save As, Ctrl/Cmd+S and unsaved-change prompts. The existing original file ID required by the save operation rejects stale edits. Previous contents remain as separate, downloadable, quota-charged sibling files.
- Named sensitive files such as environment files and private-key formats have download-only access under existing account authorization. The new endpoint requires authorization for each file and returns JSON for DOM text rendering. There is no preview cache, indexing or AI data transfer in this phase.

## Already present

- Separate accounts and one-use invitation links, password-authenticated sessions, encrypted on-disk objects, tenant checks, quota and upload reservations, folder creation and search, recycle bin restoration, media and PDF previews, and private LAN and Tailscale entrances.
- The application runs under the dedicated `cridercloud` service account, with a 384 MiB hard RSS/cgroup memory cap and a one-CPU quota. CriderCloud's initial staged deployment measured about 38 MiB of current cgroup memory just after startup. That is a spot measurement rather than a workload benchmark.
- The 10 GB account allowance, 40 GB aggregate cap, 1 GB raw upload cap, four concurrent upload reservations and 12 GB disk reserve carry forward. The host showed about 70 GiB free during inspection.

## TLS verification

The local IP listener uses the CriderCloud private CA. OpenSSL rejected the chain using only the host's default trust store and verified it successfully after supplying the CriderCloud CA and matching the LAN IP. Local devices need to trust the CA once. The existing Tailscale URL passed ordinary HTTPS certificate verification. No firewall, routing, Funnel or credential changes were made.

## Code and data changes

- `backend/textfiles.py` implements detection and decoding. `backend/app.py` adds viewer authorization, paged preview, and the editor's original-text validation.
- `frontend/app.js`, `frontend/index.html` and `frontend/style.css` implement the viewer and editor controls.
- `tests/test_cloud.py` and `tests/browser_phase1.mjs` cover backend and browser behavior. `README.md` records the viewer and editor limits.
- Database migrations: none. No production file or account record was rewritten by deployment. Inventory counts matched before and after restart.

## Tests, backup and rollback

- 13 backend tests passed, including authorization, quota enforcement, encrypted byte-range requests, simultaneous upload admission, stale edit prevention, inert script-containing HTML, UTF-8/UTF-16 page boundaries, sensitive-name rejection and synthetic restoration.
- A separate Chromium profile passed sign-in, upload, inert rendering, syntax coloring, search and editing with Save As against the synthetic instance.
- The synthetic restore copied SQLite metadata and encrypted object bytes into a separate directory, then verified the protected download yielded the original bytes with the matching test key.
- The live database snapshot is in `/var/backups/cridercloud-phase1.6a3tVniw`, restricted to root and checked with SQLite quick_check. The previous app is `/opt/cridercloud/app-before-phase1-6a3tVniw`. This is a local rollback backup, not cross-server replication. The production snapshot contains metadata. Existing encrypted objects remain in their production storage.
- To roll back this code-only deployment, stop `cridercloud`, move `/opt/cridercloud/app` aside, rename the previous app directory to `/opt/cridercloud/app`, and start the service. Keep the current database, objects and encryption key in place. The LAN ingress service can stay running during rollback.

## Partial and pending

| Phase | Status |
| --- | --- |
| 1. Text and editing | Deployed. The editing surface is a native textarea. Syntax coloring is in the viewer. Autosave and a version-restore UI remain pending. |
| 2. File management, sidebar and multimedia | Existing PDF/image/video viewing and basic folders/recycle bin are operational. Office and spreadsheet conversion, multimedia expansion, classification views, and advanced file operations remain pending. |
| 3. HTTPS, storage and backups | Trusted tailnet HTTPS and private-CA LAN HTTPS are operational. The local backup and synthetic restore were verified. Storage analytics, scheduled cross-server backups, full version history and recovery drills remain pending. |
| 4. Accounts and sharing | Existing owner and standard account isolation is operational. Role expansion and file/folder sharing policies remain pending. |
| 5. AI and search | Filename search exists. Local FTS5 is available in the installed SQLite; no content index was created and no model endpoint was connected. |
| 6. Sync and integrations | No synchronization or ecosystem integration was deployed. |

The next implementation phase should add metadata-based views, folder navigation and file operations. Office preview conversion and cross-server backup should each get their own isolated verification before exposure to production data.
