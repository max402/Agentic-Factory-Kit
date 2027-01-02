# Agentic Factory Kit (afk)

Continuous software development by AI agents.

afk is at its beginning. It takes tickets from an idea to the merge by itself: it works them out, builds, checks, reviews, repairs and merges. That is tried in practice repositories only: one on one machine, and a small one with pull requests on GitHub.

## Set up a project

```bash
afk init
```

It looks for the coding tools and model servers on your machine, asks who may do what, shows the result, and writes it after a yes. Run it again to change something. `afk init --from FILE` takes a finished configuration and asks nothing.

The result is a file `.afk/config.toml` in the checkout:

```toml
[project]
key = "SHOP"            # in front of every ticket number
repo = "someone/shop"   # on GitHub; leave it out for a project without GitHub

[policy]
auto_merge = ["fast", "standard", "careful"]   # lanes that merge without you; [] for none
architect_on_standard = true        # the architect also reviews standard tickets

[roles]                 # who may do it; the one with the most of its plan left starts,
                        # an own server after a plan with plenty left and before a short one
dev = ["local-high"]
senior_dev = ["sonnet-high"]
reviewer = ["sonnet-low", "opus-medium"]   # must be stronger than the author, and level 3 or more
                        # when no reviewer has usage left, reviews wait and other work goes on

[agents.local-high]
provider = "attic"      # a tool, or a server from machine.toml
model = "my-model"
effort = "high"
level = 1               # 1 to 5: which tickets it can do, and whose work it may review

[import.levels]         # GitHub label = the level an agent needs, 1 to 3
"good first issue" = 1
```

More settings, all optional:

```toml
[project]
base = "main"           # the branch that changes are merged into

[policy]
public_ok = false       # afk may push to and merge in this public repository
deploys = false         # a merge into the base branch deploys by itself, so each one waits for you
copy_tickets = false    # copy the tickets to GitHub issues

[paths]
sensitive = ["login/*"]    # makes a ticket a careful one
cannot_undo = ["legal/*"]  # the merge waits for you

[checks]
commands = ["make test"]   # must pass on every commit, run by afk on this machine
minutes = 30

[qa.shop]                  # a way to try the product; a criterion can ask for it by its name
command = "make smoke"     # its output must say how many tests ran
task = "start the shop and buy something, the way a customer would"  # done by an agent with the role qa
minutes = 15
```

| Command | What it does |
|---|---|
| `afk ticket new`, `show`, `edit`, `list` | Tickets and their states |
| `afk ready` | The tickets that can start now, the first one first |
| `afk link SHOP-2 blocked-by SHOP-1` | Also `part-of` and `discovered-from` |
| `afk import github` | Reads the issues with the `gh` program. A second run creates nothing twice and leaves tickets alone that you changed here |
| `afk sync --dry-run` | Shows what a copy to GitHub would change |
| `afk sync` | Copies the tickets to GitHub issues, one way. Off until `copy_tickets` is true. Then `afk run` does it every five minutes. What a person changed on GitHub is left alone |

What everybody in a role should know about your project goes into `.afk/roles/dev.md`, `reviewer.md` and so on. An update of afk never touches these files.

Every agent also gets the `AGENTS.md` in the root of your project, as the base branch has it, so a change cannot rewrite the rules of its own reviewer. afk's rules win over it. Above 32,000 characters no agent starts until it is shorter; `afk doctor` says so. One limit: Grok also reads the checkout's own copy if you have trusted the repository in it.

**Skills.** A skill is a folder with a `SKILL.md`: front matter with `name` and `description`, then the rules. Commit yours in `skills/` of the project; private ones go into `.afk/skills/` and win over a committed one of the same name. Say in `.afk/config.toml` which role gets which:

```toml
[skills]
dev = ["test-first"]
reviewer = ["security-review", "api-style"]
listed_only = ["api-style"]   # only name and description; the agent reads it when it applies
```

An agent gets the full text of its role's skills as a part of its system prompt, and may read the other files of their folders. Committed skills are taken from the base branch, so a change cannot rewrite its reviewer's skills. Links are not followed. A skill given in full has at most 24,000 characters, all of one role 48,000; nothing is cut, and no agent of the role starts while one is missing, broken or too long. `afk doctor` says which. What differs from machine to machine, such as where files are, belongs into afk's configuration and not into a skill. Each run records the skills and versions it got.

All of them accept `--json`. The board is one file under `~/.local/share/afk/`, with a daily backup under `~/.local/state/afk/backups/`.

## The loop

```bash
afk run
```

It gives every ticket its next step until you stop it. Each ticket has a checkout of its own under `~/.afk/work/`; your own checkout is not touched. Only afk commits, pushes and merges, never with force. If afk dies in the middle, its agents go on, and the next `afk run` takes them over. After `afk stop` or when the machine went down, it repeats the open steps.

`afk restart` takes in new code of afk within seconds; the running agents go on. Checks and tries by QA start again. If the new code does not even start, the old loop goes on.

When the checks of the base branch itself fail, afk makes a bug ticket for it with the highest priority, and nothing else is merged until it is repaired. Drop that ticket to go on anyway.

| Command | What it does |
|---|---|
| `afk watch` | What afk would do now, and with which agent. Starts nothing |
| `afk run`, `stop`, `restart`, `pause`, `resume` | The loop. `pause` lets running agents finish |
| `afk run --only-proofs` | Lets the analyst add missing proofs to tickets that are ready otherwise, for example after an import. Their words stay, nothing is built or pushed |
| `afk status`, `afk why SHOP-1` | Where each ticket is, and why |
| `afk report` | The news since the last session |
| `afk decisions TEXT`, `afk change 12 "…"` | What afk decided, and how to decide something else. The report shows only the few that matter, 7 at most; `afk decisions --new` lists all since the last session |
| `afk dashboard` | Shows all of it in the browser, read-only, on this machine: also what each agent did in a run, how long tickets take, and the other projects that afk has worked on here. `--home-network` also opens it for your phone, with a secret link |
| `afk cost --days 7` | Tokens, list price, the largest request and the share of the 5-hour and weekly limits, by kind of work, agent and ticket. Also what a finished ticket costs with everything around it, by who built it first, and how often the architect refused what the reviewer had approved. `--requests` lists every request as CSV, with its size and where its cache breakpoint was, for tools that tell |
| `afk health` | Every 3 hours fixed rules look for trouble that comes again and again: the same failure, many repairs, a ticket far dearer or slower than usual, one that stands still. The analyst judges only what is new. `--now` looks without a model |
| `afk wiki` | With `wiki = "docs/wiki"` in `[project]`, agents get the pages that fit the files of their ticket. A page names them in a line like `Files: src/shop/*`. This command lists dead links, pages about files that are gone and pages nobody gets |
| `afk lessons` | What agents have learned here and the analyst has kept; the next agents get it. `--drop 3` takes one back |
| `afk approve 14` | Allows one step that cannot be undone |
| `afk start`, `afk stop`, `afk status` | The same loop in the background, without a terminal |
| `afk login on`, `off`, `show` | macOS: starts the loop at each login, and again after a breakdown. `show` prints the file and changes nothing |
| `afk session` | The instructions for a coding tool that goes through the news with you |
| `afk coordinator claude` | Opens that tool with these instructions. In a new project the first talk is about the product: it ends with a brief and the first milestones |
| `afk skills ~/.claude/skills` | Writes three small skills there, so that a coding tool knows by itself when to open the session, talk about a new product or explain a ticket |
| `afk session --task` | The text for a scheduled task of your coding tool, so that the session starts by itself every day |
| `afk brief` | What the product is for, as you said it. The agents who plan tickets and judge the design get it |

**What waits for you.** afk decides by itself and reports it. Only what cannot be undone waits: a merge that may lose data, release, deploy, or change access or guards, and one that an agent has doubts about. A yes counts for that one change.

**Big wishes.** A whole feature is one ticket, with its tasks as checkboxes. One developer builds all of it in one session. CI, QA and the review come once, for the whole feature. An agent whose conversation had to be summed up 3 times is stopped, and a stronger one goes on with its files. A wish that holds several features is cut into them, 8 at most.

**Plans.** The analyst describes each feature in detail, with criteria that can be checked. A wish that holds several features is split into them, and afk puts them into stories of 3 or 4. The architect cuts them so that they can be built at the same time.

**Review notes.** What a review found but did not have to block goes to the analyst once a day, after the merge. It drops each note with a reason or makes tickets of them, which afk builds.

**Named tests.** A reviewer is told how each test ended that a criterion names, as far as the logs of CI and of the project's checks name single tests. So let the test runner print them, such as `pytest -v`.

**One line of history.** A finished ticket arrives on the base branch as one commit, without a merge commit. A story arrives as one commit for each feature, and one more if its review found something. With GitHub, the repository has to allow squash merging and rebase merging.

**Stories.** A story is a few features, usually 3 or 4, that are built at the same time and then reviewed and merged as one. Make it with `afk ticket new "Prices" --kind story --story "..."` and add each feature with `afk link SHOP-3 part-of SHOP-2`. A feature is built on the story's branch and is not reviewed by itself: once the project's own checks pass, it joins that branch. A feature that is marked as waiting for another one starts only after it, from what is there. The others are built side by side, also if they change the same files, and what does not fit together is repaired when the second one joins. When all have joined, the story takes over their criteria and the whole goes through CI, QA and one review. What the review finds is repaired on the story's branch, and only then is it merged. So nothing of a story reaches the base branch before all of it does, and a parked feature holds its story back. Without `[checks]` commands a feature joins untested, and CI sees it first with the whole story.

**After the merge.** What can be seen only then is checked by a CI job or by QA. If it is not met, afk writes a bug and works on it.

**GitHub.** afk needs a GitHub app of yours. It needs write access to contents and actions, to workflows if tickets change those, and to issues if tickets are copied. It needs no webhook. With pull requests it also needs write access to those, and there is a second app, the reviewer, because nobody can approve an own change. Install them on the repository and put into `machine.toml`:

```toml
[github]
writer = { app = "123", key_file = "~/.config/afk/writer.pem" }
reviewer = { app = "456", key_file = "~/.config/afk/reviewer.pem" }   # only for pull requests
```

### Who plans

The architect sees the whole project. It decides first whether a new wish is one ticket or several, in which order, and what the design has to respect. The analyst then describes each ticket in detail, with its criteria. Without an architect the analyst does both. Bugs and what afk finds itself go straight to the analyst.

The architect can also read your plans. Name the pages in `.afk/config.toml`; they may lie in another git checkout:

```toml
[project]
plans = ["~/notes/shop/scope.md", "~/notes/shop/decisions"]
```

afk looks every hour (`plans_hours` in `[policy]`) for what was committed there. The architect turns what is decided into stories and tickets, or changes tickets that nobody has begun. A file is read from the start. Of a folder only what is new or changes from now on counts. A page with changes that are not committed waits until they are, and the other pages are read. The architect is told which pages are older than the product brief, and where such a page and the brief differ, the brief wins.

### Without pull requests

With `pull_requests = false` in `[policy]`, afk pushes the branches, waits for the CI that runs on them, and pushes the finished change to the base branch itself. The reviews stay on the board. CI has to run on pushes to `afk/**`, and only one GitHub app is needed, which has to be allowed to push to the base branch.

### afk works on itself

afk can look for its own faults. For that it needs a project of its own, with the key `AFK`, in the checkout that it runs from: a `.afk/config.toml` there with `improve_hours = 12` in `[policy]`. Then `afk start` in any project also starts this loop, and `afk stop` in the last one ends it.

Every 12 hours, if agents have worked since, the analyst reads the logs and boards of all projects. What it finds, the evidence, what it decides and why are on the board of `AFK` and on the dashboard under "Improvement", with what it read and thought. It files at most 3 tickets, which are built, reviewed and merged like any other.

With `update_itself = true` in `machine.toml` and a clean checkout of `main`, all loops restart with the new code once its CI has passed. Code that does not start, or breaks down within an hour, is taken back.

## The agents

afk starts Claude Code, Codex and Grok Build with the plans you are signed in to, and Claude Code with model servers of your own. Grok gets only roles that write no code.

| Command | What it does |
|---|---|
| `afk agents list` | The agents of each role and the room they have |
| `afk agents try dev "…"` | Runs one agent now, outside of any ticket |
| `afk usage` | How much of each plan is used |
| `afk doctor` | What keeps agents from working, and what they could get at. Asks no model |
| `afk heavy -- COMMAND` | Runs a build or a full test when the machine has room for it |

**Plans, not bills.** An agent starts only while its plan has something left, and not when that cannot be read. During a run afk looks again every minute and stops the run when the plan is used up. If your account allows paid extra usage, a run can still go over by what it uses in that minute. Turn paid usage off at the provider to exclude that.

**What an agent may do.** Everything that the user it runs as may do. Nobody is asked. So give afk a computer or a user of its own, without admin rights and without data that matters. On your own computer an agent can read, change or delete any of your files, and read keys that lie there. Only what is afk's own job stays with afk: agents get no GitHub sign-in from it, and afk alone commits, pushes and merges. Roles that only read get no tools to edit files, but they have a shell.

**How agents are kept to their instructions.** They are told the rules, and afk does not rely on that alone:

- Git itself refuses commits, branches, tags and pushes in an agent's checkout, whatever switch it uses. Repositories that its tests make are not affected.
- After every run afk reads the commands that were run. If one asks for more rights, looks for a sign-in, installs something outside the folder, changes afk's board or goes around a refusal, the answer of the run is not taken. It counts as a failed try, and the next agent reads why. This finds the usual ways, not every one.
- An agent says under `refused` what it needed and did not get. That is on the ticket, and the reviewer sees it, so that a guess or a stand-in does not pass as done.
- afk looks in the change for lost or skipped tests and muted warnings, and the reviewer has to settle each one.

What belongs to the machine is in `~/.config/afk/machine.toml`. All of it is optional:

```toml
update_itself = false        # restart with new code of afk once it is on main and its tests have passed;
                             # only if afk runs from a clean checkout of main. New code that does not
                             # start, or breaks down within an hour, is taken back
heavy_jobs = 1               # builds and full tests at the same time

[providers.attic]
tool = "claude"
url = "http://127.0.0.1:8000"
key_file = "~/.config/afk/attic.key"   # readable only for you
slots = 1                    # agents at the same time

[providers.claude]
tool = "claude"
keep_free = 10               # percent of the plan left for yourself; 0 if not set
```

## Development

You need [uv](https://docs.astral.sh/uv/). It brings the right Python.

```bash
scripts/check.sh
```

This runs everything CI runs: format, lint, types, tests, and an installation of the built package. It needs no credentials.
