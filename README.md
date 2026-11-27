# airboss

The air boss runs a carrier's flight deck: launches aircraft and lands them safely. airboss does that for coding agents: it launches them in parallel and lands their pull requests.


A small, dependency-free tool for running several coding agents (Claude Code, Codex CLI, Cursor CLI, Antigravity, or anything with a CLI) in parallel on one machine, and landing their pull requests safely. One Python file, no packages to install. It was built while one reviewer agent (Claude Code) managed two to four delegate agents on a single small cloud VM.

## Quick start

Needs Python 3.9+, `git` and the GitHub CLI (`gh`, signed in), plus whichever agent CLIs you use.

```
curl -fsSLo ~/.local/bin/airboss https://raw.githubusercontent.com/rutvikgulhane/airboss/main/airboss
chmod +x ~/.local/bin/airboss
mkdir -p ~/.airboss && echo '{"repo": "'$HOME'/myproject", "base": "main", "workflow": "ci.yml"}' > ~/.airboss/config.json

git -C ~/myproject worktree add ../wt-login -b feat/login
airboss launch login --agent claude --brief brief.md --dir ../wt-login   # start a delegate
airboss status                                                           # what's running, idle or done
airboss wait login                                                       # block until it finishes
airboss queue 42 43                                                      # merge PRs one by one after green CI
```

It doesn't orchestrate thinking. The briefs, the reviews and the decisions stay with you or your reviewer agent. It handles the bookkeeping that went wrong in practice:

| Problem seen in practice | What airboss does |
| --- | --- |
| Who is running what lived in one session's memory and `/tmp` scripts; a restart lost it | One JSON file per run in `~/.airboss/runs/`; `status` rebuilds the picture from PIDs, logs and `gh` |
| A waiter checked a CI run before the rerun registered, and reported a stale result | `queue` finds its own dispatched run by event, creation time and head SHA before waiting |
| Parallel branches each added "the next" Flyway migration, and the numbers collided | `queue` gives a branch's **new** migrations the next free numbers above the base's highest at merge time (placeholders like V90 are compacted, so there are no gaps), by exact file name, and moves test pins (`target("N")`) only in files the branch changed |
| A headless agent died on one refused shell command and still reported `SUCCESS` | `status` and `wait` show `denied` for Antigravity runs that ended on a refused command |
| Leftover test databases filled the disk and broke a deploy | `disk` lists stopped containers and unused volumes next to free space |
| A Codex account ran out of its weekly limit mid-slice | `usage` shows each Codex account's 5-hour and weekly %, and tokens per agent; `launch` refuses a Codex account at 80% or more of a live window (`--force` overrides) |
| A PR's head moved while CI ran | `queue` refuses to merge unless the head is the commit CI tested |
| Merges went one by one through `queue`, but deploys were batched by hand and nothing tracked "merged since the last deploy" | `deploy status` shows the last successful deploy, the PRs merged since, and "batch ready" at your batch size; `deploy` triggers the workflow, finds its own run and can `--wait` for it. `queue` never deploys |
| `status` printed every run ever recorded to show the two or three live ones | `status` shows running runs plus anything finished in the last 24 h, and says how many older ones are hidden (`--all` shows them) |
| Review rounds lived in naming conventions (`x`, `x-fix1`) and the verdicts in a separate notes file | `launch --fix-of PREV` records the round, `verdict NAME FIX\|REDO\|APPROVE` records the reviewer's call, and `status` groups the rounds under the first name |

## Agents included

| Agent | Notes |
| --- | --- |
| `codex` | Codex CLI, `codex exec … -s danger-full-access`. The brief goes on stdin. Add more accounts as more entries with a different `CODEX_HOME` (for example `codex2`). |
| `agy` | Antigravity CLI with `--dangerously-skip-permissions`. Prefix deny rules in its `settings.json` still apply. The result is parsed from the stream-json `result` event, and runs that ended on a refused command show as `denied`. |
| `claude` | Claude Code headless (`claude -p --permission-mode bypassPermissions`). `--home` sets `CLAUDE_CONFIG_DIR`, which picks the account, and so whose usage limit the run spends. |
| `cursor` | Cursor CLI (`cursor-agent -p --force --trust --sandbox disabled`). It auto-updates mid-run and replaces its own process, so a run counts as alive while **any** process holds its log. Restrict models with `allowed_models` (regexes), for example to models your plan doesn't bill as credits. |

`max_running` (default 2) caps how many delegates run at once. `launch --force` overrides it.

## Commands

```
airboss launch NAME --agent codex|agy|<custom> --brief BRIEF.md --dir WORKTREE [--model M] [--effort E] [--home H]
airboss adopt  NAME --agent A --pid PID --log LOG [--dir WORKTREE]   # track a run started some other way
airboss launch NAME … --fix-of PREV [--verdict FIX|REDO]            # next review round on the same branch (bookkeeping only)
airboss verdict NAME FIX|REDO|APPROVE [--note TEXT]                 # record the reviewer's verdict on a run
airboss status [--all|--active]                                    # running + last 24 h: name, agent, model, status, round, verdict, time, quiet time, branch, PR
airboss wait   NAME [--stall-minutes 30]                            # block until done; print the result (agy: status + denied actions)
airboss queue  PR [PR...]                                           # one at a time: merge base in, renumber, push, CI, merge
airboss deploy status                                               # last successful deploy, PRs merged since, batch ready?
airboss deploy [--force] [--wait]                                   # trigger the deploy workflow on `ref`; --wait prints the jobs' result
airboss disk                                                        # free space, stopped containers, unused volumes
airboss usage [--days 7]                                            # Codex limits per account and per run (% points of 5h/weekly used), tokens per agent
```

`queue` stops at the first problem: a merge conflict (it names the files), a red CI run (it prints the failing tests), or a moved head. Fix the problem and rerun it with the remaining PRs.

`status` hides runs that finished more than 24 hours ago and ends with a count of what it hid. `--all` shows every run, `--active` only the running ones. Runs that belong to a fix round are grouped under the first name, with their round and verdict (and the verdict note, if any) shown. Rounds and verdicts are bookkeeping in the run file; airboss takes no git action for them. `launch --fix-of PREV` numbers the new run (round 2, 3, …) and links it to `PREV`. Its verdict is `--verdict`, else the one already recorded on `PREV`, else `FIX`.

`deploy` is for teams that merge one PR at a time but deploy in batches through a manual workflow. It needs the `deploy` config section below; without it the command prints how to add one. `deploy status` finds the last successful run of the deploy workflow on `ref` and lists the PRs merged to `ref` since that run's head commit (from the first-parent history: merge commits and squash commits that carry a PR number). `deploy` refuses when nothing merged since the last deploy (`--force` overrides), triggers the workflow on `ref`, and finds its own run: a new `workflow_dispatch` run on `ref`, created after the request, not one that was already listed. `--wait` blocks until the run completes, prints each job's result and exits non-zero unless it succeeded.

## Config: `~/.airboss/config.json`

```json
{
  "repo": "/path/to/main/checkout",
  "base": "dev",
  "workflow": "ci.yml",
  "dispatch_inputs": {"pr_number": "{pr}", "head_sha": "{sha}"},
  "migration_dir": "backend/src/main/resources/db/migration",
  "migration_test_dir": "backend/src/test",
  "max_load": 8.0,
  "deploy": {"workflow": "deploy.yml", "ref": "main", "batch": 5},
  "agents": {
    "codex": {"defaults": {"model": "gpt-6.1-sol", "effort": "medium"}}
  }
}
```

- `queue` assumes CI is a `workflow_dispatch` workflow that takes the PR number and head SHA, run from the base branch. That keeps secrets and runner code on the trusted branch. Leave `migration_dir` empty to skip renumbering.
- `deploy` is optional. `workflow` is the manual (`workflow_dispatch`) deploy workflow file, `ref` the branch it deploys, `batch` (default 5) how many merged PRs make a deploy worthwhile. It is separate from the CI `workflow` above, and `queue` never triggers it.
- Agents are command templates. The placeholders are `{model}`, `{effort}`, `{home}`, `{dir}`, `{brief}` (a path) and `{brief_text}` (the contents). Set `stdin: "brief"` to pipe the brief to the agent.

## Safety notes

- airboss never kills processes and never force-pushes. It merges only through `gh pr merge` after a green run on the exact head.
- Agents run with whatever permissions their own CLI grants. For Antigravity, `--dangerously-skip-permissions` still applies the deny list in `settings.json`, but **only plain prefix rules work** (`command(git push origin dev)`). `command(regex:...)` rules never matched in our tests. Test each deny rule with a harmless probe.
- Branch protection on the base branch is the real backstop where your GitHub plan allows it.

## Tests

```
python3 -m unittest -v test_airboss
```

The tests cover renumbering (collisions, two files with the same prefix, already-higher numbers, test pins), the run registry (dead or live PIDs, Antigravity denials), `launch` with a dummy agent, the 24-hour `status` view, fix rounds and verdicts, and `deploy` (merged-since from a temp git repo, run lookup, refusal, `--wait`) with `gh` faked.

## Formerly agentctl

Existing setups keep working: airboss still reads `~/.agentctl` (when `~/.airboss` doesn't exist) and `AGENTCTL_HOME`.

## License

MIT. See [LICENSE](LICENSE). Use it, change it, ship it, no permission needed.
