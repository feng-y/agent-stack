# Daily private handoff backup

The standalone standard-library Python backup tool is an operations component,
not an Agent or a second task/memory store. It is not loaded into the runtime
prompt. Install the same reviewed backup.py on the source and receiving hosts.

## Source configuration

Keep a private JSON configuration outside Git with fields:
- root: owned canonical private backup directory.
- profile: selected existing Hoopoe Profile directory containing chief.db.
- repo: persistent Git repository, including the locally observed origin/main.
- integration_ref: committed integration branch reference; if it no longer
  exists, the main reference is used.
- integration: optional current integration worktree, for dirty-state metadata
  only. Uncommitted source is never copied.
- handoff: private historical implementation handoff document.
- targets: mapping from target name to ssh (an existing authenticated SSH host
  or alias), receiver (absolute installed backup.py path), and root (private
  receiver backup directory).

The source snapshots active memory and Todo descriptions from the selected
Profile using a read-only SQLite transaction. It includes the historical
handoff and allowlisted committed documents and formal models, never the
whole database, executable grants, credentials, raw conversations, or
uncommitted source. Each snapshot pins the observed Git refs and notes missing
optional sources. No remote Git refresh is required for a backup.

Use an existing authenticated SSH route with strict host-key checking. Configure
SSH trust through the normal authorized administration workflow; do not weaken
host verification or reuse unrelated credentials. The receiver accepts today's
snapshot with its expected SHA-256 and validates its internal manifest before
publishing it atomically. A repeated identical snapshot is idempotent.

## Operation

- Run: python3 backup.py run --config PRIVATE_CONFIG
- Scheduler: call the same command with --scheduled every hour. It skips before
  03:00 Beijing time, creates one snapshot per calendar day, and retries failed
  destinations without regenerating that day's verified archive.
- Status: python3 backup.py status --root PRIVATE_BACKUP_ROOT
- Restore for review: python3 backup.py restore ARCHIVE --output NEW_DIRECTORY

The root is private (0700) and archive/checksum files are private (0600).
Receivers prune verified snapshots older than the last seven UTC+8 calendar
days after a successful receive. The source prunes after at least one verified
remote copy; on total transfer failure it preserves prior snapshots. Unknown
or corrupted directories are not deleted. The initial date-commit handoff
archives use the same retention window. The restore operation extracts verified
files into a new directory, not the live Profile, and never imports grants.

Tests: python3 -m unittest discover -s skills/chief-time/tests -p test_backup.py
