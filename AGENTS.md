# Agent instructions

## Memory and plans

- Before work, read and follow `~/code/llm-memory/afk/AGENTS.md`, including the shared rules and wiki index it references. Follow those instructions for recording, committing and pushing memory.
- They are private and this repository is public. Never commit, quote or copy their content into this repository, its issues or its pull requests.

## Commits and pushes

- In this code repository, collect small changes on a branch. Push them together when a larger piece of work is finished or the owner asks for a push.

## Code

- `scripts/check.sh` runs everything CI runs. Run it before each commit.
- `src/afk/domain` holds the rules as pure functions: no files, no clock, no network, no import from another part of afk.
- `tests/test_architecture.py` says which part may import what. A new part needs an entry there.
- The core uses the standard library only. Vendor, model and agent names appear only in `providers`.
- Create `private-names.txt` (ignored by git) with one name per line that must never be published. A test then searches the repository for them.
