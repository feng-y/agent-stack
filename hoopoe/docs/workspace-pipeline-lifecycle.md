# Workspace Pipeline template lifecycle

The Core owning the workspace stores template drafts and immutable revisions in its private catalogue. This follows [Temporal's version-pinning principle](https://docs.temporal.io/develop/python/workflows/versioning): new work selects a revision, in-flight work retains the original binding. Hoopoe reuses the existing Task snapshot, stage records and pinned-Artifact evidence path; this is not a new runner.

1. Create or update a draft with an optimistic catalogue revision.
2. Publish the draft to assign an immutable `workspace-<slug>@<N>` identifier. Publishing does not change defaults or running Tasks.
3. Select the exact revision when creating a Task. The Task keeps a snapshot, even after retirement. Alternatively, set the revision as a Workspace default using existing `pipeline-default`.
4. Retire a published revision after moving any Workspace default that points at it. Retired versions remain visible as history but cannot be selected for new Tasks. Idempotent retries of the original creation still return the existing Task.

This is deliberately an artifact-backed stage editor. Writable fields are template name and a list of one to eight uniquely identified stages with titles and acceptance criteria. The existing `pipeline-set` path records actual results against the owner Todo; stages complete in order with exact pinned Artifact references. A label does not grant merge/release authority, define a script, or enable native review/CI/MR behavior. Rook's typed receipts and the built-in generic readback are unchanged. Custom definitions never run the built-in forge/CI auto-progression.

The authenticated owning-Core endpoint is `GET/POST /machines/:key/pipeline-templates`. Writes take `{action, slug, expect}`, plus `definition` for `draft` or integer `version` for `retire`. `expect: 0` creates a new template. Writes return `{slug, revision, draft, versions}`; list returns `{templates: [...]}`. After an unknown outcome, read back before retrying. `task-options` exposes selectable active revisions. New automatic typed stage contracts should first extend the existing runner/proof model and carry real execution evidence; they should not be modelled as hidden actions in acceptance text.

## Development Bot lifecycle

`GET/POST /machines/:key/bot-templates` supports the same draft/publish/retire protocol. Its definition is `{name,job}`: bounded role text only; executable, Runtime, model, Memory, credentials and authorization fields are not accepted. Use only non-secret behavioral guidance in the role text. Existing default Bot settings remain unchanged and there is no second source for choosing a default.

The optional Task create field `bot` accepts an exact active `workspace-bot-<slug>@<N>` returned by `task-options.developmentBotVersions`. At present the explicit selector supports Rook's development scope, whose native Pipeline dispatch and managed HC development launch both consume the snapshot. Other Task kinds fail rather than appear to bind a Bot the executor may not consume. Later Bot edits and retirement do not affect existing Tasks. The Bot supplements the development prompt only; it does not supply a Review verdict or change Runtime choice or authority.
