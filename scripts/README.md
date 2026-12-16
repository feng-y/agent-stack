# Coordinated Agent release

The Herdr package is low-change shared infrastructure: one TypeScript source, one npm tarball containing both the library and CLI. Do not rebuild or port it in RDR or Hoopoe. Build the joint release from an Agent Stack commit and the standalone RDR commit pinned in [rdr-source.lock](rdr-source.lock):

    bash scripts/build-agent-release.sh /absolute/path/to/new-release

The release contains:

- `herdr-tools/`: the shared tarball (library + CLI) and its provenance.
- `hoopoe-core/`: the first TypeScript application module, linked against that exact tarball; **not** the complete migrated runtime.
- `superagent/`: private `@superagent/core` tarball, checked from an offline consumer. This is the reusable engine; it does not install or activate a Hoopoe or Rook host.
- `bot/`: internal Bot CLI tarball pinned to the same SuperAgent artifact; used by the Hoopoe CLI Bot entry point.
- `rdr/`: the RDR wheel; no Node dependency in Python core.
- `hoopoe-legacy/`: the runnable current Python host/Web wheel, transitional until the TS Core migration completes.
- `manifest.json`: Agent Stack commit, protocol version, SHA-256 for every artifact, and the source repository and exact commit for the RDR wheel.

The builder fetches the exact locked RDR commit from its public repository, checks the fetched SHA, and builds that source into the RDR wheel. It does not use a local RDR checkout, the latest upstream branch, or a PyPI release. Run with GitHub access; update the lock explicitly to upgrade. It tests the installed package pair and smoke-checks the installed RDR command entry points. Existing product CI and real HC verification remain the authoritative functional gates. It never deploys.

On an authorized Agent host, with Node 22 and Python 3.10+ already available:

    node scripts/agent-release.mjs verify /absolute/path/to/release
    bash scripts/install-agent-release-node.sh /absolute/path/to/release /absolute/path/to/new-node-prefix

Both the TS application and the CLI use the same installed `@feng-y/herdr-tools` package. Set RDR's target service environment `RDR_HERDR_TOOLS=/absolute/path/to/new-node-prefix/node_modules/.bin/herdr-tools` (or put that bin directory on PATH). For the legacy Hoopoe host, `CHIEF_HERDR_TOOLS` selects the same CLI. Remote HC hosts must have this CLI on the actual HC Core execution PATH (not just an interactive login shell). Verify from the controlling machine with `hc exec --on MACHINE -- herdr-tools doctor`; use a stable launcher in an existing Core PATH directory if needed. Keep the same versioned package behind the launcher, rather than restarting the Core or installing a second implementation. For the Python components, install the corresponding verified wheel with the existing release/venv procedure:

    node scripts/agent-release.mjs path /absolute/path/to/release rdr
    node scripts/agent-release.mjs path /absolute/path/to/release hoopoe_legacy

For a separate SuperAgent consumer, run `node scripts/agent-release.mjs path /absolute/path/to/release superagent_core` to obtain the SHA-verified tarball. Install that file in the consumer with `npm install --offline /absolute/path/to/superagent-core-0.1.0.tgz` (Node 22.20 or newer in the 22.x series). Existing schema 1 release manifests remain readable.

The existing Node-prefix installer also supports an internal Bot-only profile:
`bash scripts/install-agent-release-node.sh --bot-only RELEASE_DIRECTORY NEW_NODE_PREFIX`.
It verifies schema 3 release hashes, installs only Bot and SuperAgent from local
tarballs. The Bot profile works with the manifest plus just its two artifacts;
it does not require the other release files. It exposes `NEW_NODE_PREFIX/node_modules/.bin/agent-stack-bot` to the
Hoopoe launcher. This does not change the default Herdr/Hoopoe Core profile or
install a runtime, accounts or global commands. Older manifests without Bot
are still readable and only the Bot profile requires schema 3.

The installer creates a **new** prefix, uses only local tarballs, and never changes active services. Switch the deployment configuration after validation. Do not publish private profile data, credentials or native logs in this release. The complete Hoopoe runtime migration is separate; do not declare it complete on the basis of this observation module.

## Inspect, upgrade and remove the shared helper

`node scripts/agent-release-node.mjs status PREFIX` reports the installed package version, protocol and recorded Git/tarball provenance. An upgrade installs the newly verified release into a new prefix using the existing installer; switch the consumer's explicit path after verification. It never replaces the active prefix. On an authorized host, after consumers have switched away from the old prefix, `node scripts/agent-release-node.mjs remove PREFIX` uninstalls only the two managed Node packages; the prefix and unrelated files are retained. The removal refuses a prefix without the installer marker and refuses a different installed package version. Remote distribution uses RDR's existing file transfer and execution, not a new download service.


For an existing Linux account Gateway, use [the versioned Gateway release procedure](https://github.com/feng-y/rdr/blob/8a4e2a33c433b5197aefff9ff0f8af3480af9c1c/DEPLOYMENT.md#已运行-account-gateway-的版本升级) rather than editing the systemd unit by hand. The builder and shared CLI installer remain deployment-free.
