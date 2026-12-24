# Agent Stack

- [Hoopoe](hoopoe/README.md) owns goal delegation, supervision and acceptance. The installed command stays `chief-time`; use `chief-time install-skill` for its native Agent instructions.
- [Bot](bot/README.md) defines a shared Orca-compatible Bot subset and standalone entry point.
- [SuperAgent](superagent/README.md) provides reusable durable Agent execution.
- [Workflow](workflow/README.md) owns workflow definitions, versions and durable runs. Hoopoe shows it.
- [UI](ui/README.md) is what the pages of Bots and Workflow share, in Rook's stack.
- [RDR](https://github.com/feng-y/rdr) provides remote execution and transport.
- [Herdr Tools](herdr-tools/README.md) is the shared Herdr library and CLI.

See the [capability map and integration gates](docs/capabilities.md) for ownership, existing interfaces, and the next verified integration steps.

The [release guide](scripts/README.md) builds the coordinated artifacts from the committed Agent Stack tree and the pinned standalone RDR source. This move does not change installed commands, configuration, profile paths, or running services.

Direct Skill installation (Northstar, Verify, To Pages, etc.) stays in [feng-y/skill](https://github.com/feng-y/skill). For historical commits, reviews, and pre-move source paths, start at the [original source revision](https://github.com/feng-y/skill/tree/041d8a23ce7f0a753b0c2328fdd8a05e43db51d7). The verified history inputs used by the migration tests are fetched at their exact SHAs, not rerecorded or rebased onto the new tree.

## Local validation

```sh
bash scripts/fetch-legacy-chief-evidence.sh
python3 evals/chief-time/prompt-eval/check.py
python3 -m unittest discover -s hoopoe/tests
bash scripts/build-agent-release.sh /absolute/path/to/new-release
```
