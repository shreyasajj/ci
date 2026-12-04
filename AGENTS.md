# Instructions for agents

Shared CI building blocks: stdlib-only Python scripts behind composite GitHub Actions.

- Python floor is 3.12: the oldest Python CI runs (the runner's system Python in the report and
  test-level actions). Older versions are not tested.
- Use conventional commit messages (`feat:`, `fix:`, `docs:` ...); they drive releases.
- Never mention Claude, Claude Code or Anthropic in commits, pull requests, code or docs. Do not add
  `Co-Authored-By` lines or "Generated with" lines.
- Third-party actions are pinned to a full commit SHA and run on node24.
- Reporting stays read-only: report jobs only read and write the job summary, annotations and
  artifacts; they never change the repository.
