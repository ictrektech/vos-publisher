# VOS publisher

Central VOS App Store pilot. Only reviewed repositories in `publisher.py` can publish. Never run release contents as code.

Configure the private repository's `vos-appstore` environment for the main branch only. Set `VOS_APPSTORE_URL` to the direct origin and add `VOS_CONSOLE_USERNAME`, `VOS_CONSOLE_PASSWORD`, `PUBLISHER_APP_ID` and `PUBLISHER_APP_PRIVATE_KEY`. Install the dedicated GitHub App on this repository alone with Environments write access. Keep Console credentials and the installation key out of source applications.

Run the VOS publisher workflow from main. Use `writer-check` to verify installation and environment access without Console credentials. Start with `check` for the GitHub digest and manifest. Use `verify` for an existing stable version twice. Confirm the first run stores the verified PAT and the second reuses it. Set repository variable `RENEW_ENABLED=true` after that check. The daily 01:17 UTC maintenance run and every verify/publish run check for renewal within seven days. A 401 on preflight causes a single replacement. Other errors stop the job. Failed validation leaves the stored credential untouched. Old tokens expire naturally.

For a new stable release, suppress the source app's direct publication first. Dispatch `publish` with the source and version without v. Upload is stable with force=false. Check the stable entry and downloaded bytes. On uncertain upload results use `verify` first. Never retry with overwrite. Keep the direct publisher intact until acceptance. A successful check alone does not authorize removing source credentials.

The first pilot accepts public V-Scheduler releases. Additional private sources require separate Contents read access and explicit catalog entries. No arbitrary URLs or caller-provided app IDs are accepted.
