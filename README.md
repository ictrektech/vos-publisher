# VOS publisher

Run [VOS publisher](https://github.com/ictrektech/vos-publisher/actions/workflows/publish.yml) on main. Source workflows attach a GitHub Actions bot request named `vos-publish.json` to a stable release. A successful request still needs central verification. With `SCAN_ENABLED=true`, scan runs at minutes 09 and 39 UTC and considers recent markers (48 hours, 30 most recent releases per repo). Application CI dispatches deliver immediately and waits for its conclusion. Scan is a fallback for missed requests. Verify existing releases with verify before manual publish retries. Use the GitHub version without v. Always check stable status and downloaded bytes. Upload uses force=false.

The Reader installation covers the organization. Short-lived read tokens are scoped to VAI and its app submodules separately. VAI main authorizes sources through its gitlinks and .gitmodules. Existing ID bindings are protected by sources.json. New apps require a distinct com.ictrek.* ID in ictrek.app/src/manifest.yml at the pinned commit. No separate registration is needed. Never run app code here. Audit checks latest GitHub assets without store credentials. Check validates one package.

Restrict the vos-appstore environment to main. Set VOS_APPSTORE_URL, VOS_CONSOLE_USERNAME, VOS_CONSOLE_PASSWORD, READER_APP_ID, READER_APP_PRIVATE_KEY, PUBLISHER_APP_ID and PUBLISHER_APP_PRIVATE_KEY. Install the environment writer only on this repository. Check with writer-check. With RENEW_ENABLED=true, daily 01:17 UTC maintenance checks STORE_PAT. Store operations also check expiry. The Console account must have the asset content manager role or equivalent. Request only `asset:content:manage` and verify the granted permission before storing the PAT. Credentials without that permission metadata are replaced on the next check, even when read access works. Within seven days of expiry or on a preflight 401, validate and save a replacement. Other failures stop renewal.

## Feishu publication alerts

Set repository secrets `FEISHU_APP_ID`, `FEISHU_APP_SECRET` from the docker build application and `VAI_FEISHU_CHAT_ID` to the VAI group ID. Dispatch `alert-test` to send a simulated failure without touching the store. Enable the repository variable `ALERT_ENABLED=true` after verifying the receipt.

Automatic notifications cover only VAI releases processed by deliver or discovered by a scan with both release and package created after 2026-12-23 14:29:04 UTC. Historical backfills, manual republication and general scan errors stay in Actions. Successful uploads require download verification. An idle scan sends nothing. Failures include the application, version, stage, safe diagnostic and Actions link. Mixed results list successes separately. Subsequent scans can report unresolved errors again. A canceled run or unavailable runner may prevent delivery.

## Immediate publication

Run the main workflow with mode `deliver`, the registered source repository name and the GitHub release version without v. This handles one signed-in Actions bot request after the application attaches its marker. The publisher checks the release, request, package digest and manifest, queries the exact version and uploads only on 20407. After a transient upload failure it checks the version again before retrying. Existing versions must also pass a stable download byte comparison. A failed job is a failed delivery. Retry the same version without bumping it. Scheduled discovery remains available for missed requests. New uploads use the same notification rules as the scanner.

Store GET requests (including the credential probe, version lookup and package download) retry HTTP 502, 503 and 504 after 10, 20, 40, 80, 160 and 240 seconds. Each read has at most seven attempts within the existing 15-minute job timeout. An outage alone never triggers token replacement. In `deliver`, transient upload failures trigger another exact-version lookup after 10, 20 and 40 seconds. Only a confirmed 20407 permits another upload, with at most three uploads total. If retries run out, check the same version with `verify` before retrying delivery.

## Model cards

Push reviewed `offline/model_com.ictrek.<name>_<version>.tar` files to [modelinfer-cards/main](https://github.com/ictrektech/modelinfer-cards/tree/main/offline). The public [central sync](https://github.com/ictrektech/vos-publisher/actions/workflows/offline.yml) reads the private repository’s main tree every five minutes using its own read-only GitHub App token. Pushes limited to `offline/` on main consume no private Actions minutes. Publication and delisting continue when private Actions minutes are exhausted. GitHub may delay scheduled runs. Direct uploads to `model-card-prod/offline/` are also supported. The [raw repository workflow](https://github.com/ictrektech/vos-publisher/actions/workflows/raw-offline.yml) scans for additions and removals every five minutes, subject to queue delays. Restrict main writes to trusted publishers.

The publisher reconciles the current main tree, verifies Git blobs, checks the archive without executing it and writes immutable versioned files before the index. The index field `x-github-offline` tracks source path and Git blob ID. The GitHub workflow adopts historical entries only when the unpacked file paths and contents match. Packaging timestamps and explicit directory entries may differ. Same-version content conflicts leave the existing version unchanged, generate a warning and a Feishu failure report, and require a version bump. Repeated identical failure batches are suppressed while cached. The raw workflow also covers existing versions. Prefer versioned filenames. A short `model_<id>.tar` tracks only the version in its manifest.

After a removal, a second complete listing of the same source 30 seconds later must confirm the change. Raw removals also require HTTP 404 for absent package paths. Incomplete scans and concurrent source changes prevent removal. Delisting removes only the matching index entry. Retained package and metadata links remain usable. The same index write records the counterpart in `x-offline-hold` so an unchanged copy cannot undo the removal. Restore the original tar at the source where it was removed to republish. VAI Feishu receives publication and delisting results with `ALERT_ENABLED=true`. Empty runs and previews are silent. Retry a failed sync from the public workflow with dry_run disabled, or wait for the next scan. Set `OFFLINE_CARDS_DISABLED=true` to pause.

### Alternative private review workflow

[Check the target](https://github.com/ictrektech/vos-publisher/actions/workflows/card-store.yml) using the existing content PAT. An asset administrator provisions an active raw repository named model-card-prod with anonymous downloads, authenticated writes and a dedicated read-only download route. Never grant repository creation to the publisher. Allow only this workflow to modify the index. Keep the appstore repository separate.

[Review and publish one model card](https://github.com/ictrektech/vos-publisher/actions/workflows/cards.yml) loads a private review candidate from modelinfer-cards. Run check on main with the full reviewed main commit, model_*.tar filename and approved outer SHA-256. Only a maintainer who has verified the source, licenses, scripts, binary contents and deployment should select publish with these exact values. That action makes the card public. It writes immutable package files before updating index.yml and checks downloads. No card code runs in the publisher. On a first-upload interruption, inspect any orphaned files and restore a valid catalog before retrying. Never reuse a version for changed content.

Card and application publication share the vos-appstore queue and PAT preflight and renewal. Card checks run without write credentials. Review approval binds the private commit, archive name and outer SHA-256. The raw repository receives only the approved files, followed by index.yml. An ordinary application scan never approves or publishes a model card.

For a new empty repository only, select initialize in Check the target. It creates index.yml and verifies its anonymous download. Leave initialize unchecked for read-only inspection.

Card uploads stream a fixed-length request body with a 90-second timeout per socket write and a 30-minute job limit. After a timeout or connection loss, the publisher reads the object before retrying. Matching bytes are reused and unexpected changes stop publication.

### Verified dependency catalog

The public [catalog branch](https://github.com/ictrektech/vos-publisher/tree/catalog/versions)
contains only release metadata under `versions/<app-id>.json`. After stable download
verification, deliver, publish and verify update the current GitHub latest release.
Older retries cannot replace it. The daily catalog-sync reconciles all registered
apps when SCAN_ENABLED is true. Run catalog-sync manually to bootstrap or repair.
Failed verifications retain the last verified entry and fail the audit.
Writes use this repository's workflow token and a non-forced ref update.

Catalog sync preserves the actual rolling channel of legacy packages. Dependency builds require stable. Only catalog-sync accepts rolling records. Store-audit and delivery still require stable.
