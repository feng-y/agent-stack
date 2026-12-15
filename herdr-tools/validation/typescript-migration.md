# Migration to the single TypeScript implementation

The user confirmed Hoopoe's target is TypeScript Core. The initial Python package was a real-environment validation baseline, now retired as a maintained implementation. Keep the original evidence report; rerun the same scenarios against the TS tarball.

Owner: shared Herdr tools only. Consumers: RDR (remote CLI), Hoopoe TS Core (direct import), legacy Hoopoe (temporary CLI compatibility). Human Viewer is read-only. No new service or transport.

Completion gates:
- TypeScript compilation and shared contract tests pass; package contains both library declarations and working CLI.
- iscc checks the packaged CLI and direct import on the owning HC host, then repeats real-runtime and browser checks from the earlier report.
- Actual TS Hoopoe integration is attached to the confirmed migration ref; no claim of direct import into an absent Core.
- One source and one release tarball; no Python copy of the shared parser.
- Review before merging/deploying. Preserve current Chief correlation and task authority.

Current known limitations: exact native pending request/approval adapter and native delivery readback are not implemented; remote-machine and Pi live branch switch need real tests.
