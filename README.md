# VOS publisher

Run [VOS publisher](https://github.com/ictrektech/vos-publisher/actions/workflows/publish.yml) on main. Source workflows attach a GitHub Actions bot request named `vos-publish.json` to a stable release. A successful request still needs central verification. With `SCAN_ENABLED=true`, scan runs at minutes 09 and 39 UTC and considers recent markers (48 hours, 30 most recent releases per repo). Dispatch scan for immediate processing. Verify existing releases with verify before manual publish retries. Use the GitHub version without v. Always check stable status and downloaded bytes. Upload uses force=false.

The Reader installation covers the organization. Short-lived read tokens are scoped to VAI and its app submodules separately. VAI main authorizes sources through its gitlinks and .gitmodules. Existing ID bindings are protected by sources.json. New apps require a distinct com.ictrek.* ID in ictrek.app/src/manifest.yml at the pinned commit. No separate registration is needed. Never run app code here. Audit checks latest GitHub assets without store credentials. Check validates one package.

Restrict the vos-appstore environment to main. Set VOS_APPSTORE_URL, VOS_CONSOLE_USERNAME, VOS_CONSOLE_PASSWORD, READER_APP_ID, READER_APP_PRIVATE_KEY, PUBLISHER_APP_ID and PUBLISHER_APP_PRIVATE_KEY. Install the environment writer only on this repository. Check with writer-check. With RENEW_ENABLED=true, daily 01:17 UTC maintenance checks STORE_PAT. Store operations also check expiry. The Console account must have the asset content manager role or equivalent. Request only `asset:content:manage` and verify the granted permission before storing the PAT. Credentials without that permission metadata are replaced on the next check, even when read access works. Within seven days of expiry or on a preflight 401, validate and save a replacement. Other failures stop renewal.

Only after device acceptance, an operator may dispatch retire for v-octop with the accepted version and confirm_retire set to com.ictrek.v-agent. This verifies the replacement download before removing all legacy versions. Source requests and scheduled scans cannot request removal.

## Feishu publication alerts

Set repository secrets `FEISHU_APP_ID`, `FEISHU_APP_SECRET` from the docker build application and `VAI_FEISHU_CHAT_ID` to the VAI group ID. Dispatch `alert-test` to send a simulated failure without touching the store. Enable the repository variable `ALERT_ENABLED=true` after verifying the receipt.

A publish or scan reports newly uploaded stable packages after download verification. An idle scan sends nothing. Failures include the application, version, stage, safe diagnostic and Actions link. Mixed results list successes separately. Subsequent scans can report unresolved errors again. A canceled run or unavailable runner may prevent delivery.
