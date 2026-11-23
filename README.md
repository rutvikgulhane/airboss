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
airboss status [--active]                                          # name, agent, model, status, time, quiet time, branch, PR
airboss wait   NAME [--stall-minutes 30]                            # block until done; print the result (agy: status + denied actions)
airboss queue  PR [PR...]                                           # one at a time: merge base in, renumber, push, CI, merge
airboss disk                                                        # free space, stopped containers, unused volumes
airboss usage [--days 7]                                            # Codex limits per account and per run (% points of 5h/weekly used), tokens per agent
```

`queue` stops at the first problem: a merge conflict (it names the files), a red CI run (it prints the failing tests), or a moved head. Fix the problem and rerun it with the remaining PRs.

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
  "agents": {
    "codex": {"defaults": {"model": "gpt-6.1-sol", "effort": "medium"}}
  }
}
```

- `queue` assumes CI is a `workflow_dispatch` workflow that takes the PR number and head SHA, run from the base branch. That keeps secrets and runner code on the trusted branch. Leave `migration_dir` empty to skip renumbering.
- Agents are command templates. The placeholders are `{model}`, `{effort}`, `{home}`, `{dir}`, `{brief}` (a path) and `{brief_text}` (the contents). Set `stdin: "brief"` to pipe the brief to the agent.

## Safety notes

- airboss never kills processes and never force-pushes. It merges only through `gh pr merge` after a green run on the exact head.
- Agents run with whatever permissions their own CLI grants. For Antigravity, `--dangerously-skip-permissions` still applies the deny list in `settings.json`, but **only plain prefix rules work** (`command(git push origin dev)`). `command(regex:...)` rules never matched in our tests. Test each deny rule with a harmless probe.
- Branch protection on the base branch is the real backstop where your GitHub plan allows it.

## Tests

```
python3 -m unittest -v test_airboss
```

The tests cover renumbering (collisions, two files with the same prefix, already-higher numbers, test pins), the run registry (dead or live PIDs, Antigravity denials) and `launch` with a dummy agent.

## Formerly agentctl

Existing setups keep working: airboss still reads `~/.agentctl` (when `~/.airboss` doesn't exist) and `AGENTCTL_HOME`.

## License

MIT. See [LICENSE](LICENSE). Use it, change it, ship it, no permission needed.
