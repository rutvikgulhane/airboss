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
airboss queue --detach 42 43                                             # same queue, in its own session
airboss queue status                                                     # running, done or stopped
airboss wait queue                                                       # block until that queue ends
```

It doesn't orchestrate thinking. The briefs, the reviews and the decisions stay with you or your reviewer agent. It handles the bookkeeping that went wrong in practice:

| Problem seen in practice | What airboss does |
| --- | --- |
| Who is running what lived in one session's memory and `/tmp` scripts; a restart lost it | One JSON file per run in `~/.airboss/runs/`; `status` rebuilds the picture from PIDs, logs and `gh` |
| A waiter checked a CI run before the rerun registered, and reported a stale result | `queue` finds its own dispatched run by event, creation time and head SHA before waiting |
| Parallel branches each added "the next" Flyway migration, and the numbers collided | `queue` gives a branch's **new** migrations the next free numbers above the base's highest at merge time (placeholders like V90 are compacted, so there are no gaps), by exact file name, and moves test pins (`target("N")`) only in files the branch changed |
| A headless agent died on one refused shell command and still reported `SUCCESS` | `status` and `wait` show `denied` for Antigravity runs that ended on a refused command |
| Leftover test databases filled the disk and broke a deploy | `disk` lists stopped containers and unused volumes next to free space |
| A Codex account ran out of its weekly limit mid-slice, and a Cursor or Claude Code account was nearly out without anyone seeing it | `usage` shows one table of every agent's current 5-hour, weekly or other window: Codex from its own snapshots, Claude Code from the rate-limit events in its run logs, and tools that publish nothing (Cursor, Antigravity, custom) from figures you record with `usage set`. `launch` warns at `usage_warn` (default 80%) and refuses at `usage_block` (default 95%) for any agent with a known current figure (`--force` overrides the refusal) |
| A PR's head moved while CI ran | `queue` refuses to merge unless the head is the commit CI tested |
| A queue runs through CI and the merge, long enough that the shell which started it is killed at its time limit | `queue --detach` runs it in its own session and returns; the state file and log live in `~/.airboss/queue/`. `queue status` and `wait queue` follow it |
| A PR was queued ahead of a later PR that already contains its commits, and the queue stopped on a merge conflict the later PR had already resolved | `queue` skips it (`contained in #N; lands with it`), merges the later PR, and reports whether GitHub marked the earlier one merged. It does not force-merge or close the skipped PR |
| A PR's base branch is another queued PR's branch | `queue` says so and processes the PRs in ancestry order, parent first |
| Waiting for this machine to go idle only delays the queue when CI runs on hosted runners | `wait_for_idle_machine` (default false) turns the load wait back on for self-hosted runners on this same machine. `max_load` is the limit it uses |
| Merges went one by one through `queue`, but deploys were batched by hand and nothing tracked "merged since the last deploy" | `deploy status` shows the last successful deploy, the PRs merged since, and "batch ready" at your batch size; `deploy` triggers the workflow, finds its own run and can `--wait` for it. `queue` never deploys |
| `status` printed every run ever recorded to show the two or three live ones | `status` shows running runs plus anything finished in the last 24 h, and says how many older ones are hidden (`--all` shows them) |
| Stopping for the day meant finding delegate PIDs and killing them by hand, and nothing stopped a new launch while you wound down | `stop NAME` stops one run (its whole process group, SIGTERM then SIGKILL after `--grace`) and marks it `stopped (by you)`. `drain` refuses new launches until `drain off` (`launch --force` overrides), `--land` queues the open PRs whose latest round is APPROVE, and `--wait` blocks until it can say "safe to stop the machine" |
| A machine that suspends itself when idle could cut a queue or a deploy off halfway | `idle` exits 0 only when no run, queue or deploy is in progress (1 busy, 2 could not check deploys), for a suspend script to ask first |
| A GitHub 502 during a long wait killed the waiter, and the next step ran on a stale assumption | `gh` calls that fail with a 5xx or a network error are retried three times (5, 15, 30 s) before they count as failed; real errors (404, 401) are not retried |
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
airboss wait   NAME [--stall-minutes 30]                            # block until a run ends; print the result (agy: status + denied actions)
airboss wait   queue [ID]                                           # block until that queue ends; non-zero if it stopped
airboss queue  [--detach] PR [PR...]                                # one at a time: merge base in, renumber, push, CI, merge
airboss queue  status                                               # every queue: state, current PR, step, merged, why it stopped
airboss deploy status                                               # last successful deploy, PRs merged since, batch ready?
airboss deploy [--force] [--wait]                                   # trigger the deploy workflow on `ref`; --wait prints the jobs' result
airboss stop   NAME [--grace 10]                                    # stop one run: SIGTERM to its process group, SIGKILL after the grace period
airboss drain  [--land] [--wait]                                    # refuse new launches; --land queues APPROVE'd open PRs; --wait until safe to stop
airboss drain  off                                                  # allow launches again
airboss idle   [-q]                                                 # exit 0 if no run, queue or deploy is in progress; 1 busy; 2 could not check
airboss disk                                                        # free space, stopped containers, unused volumes
airboss usage [--days 7]                                            # limits table for every agent, tokens per agent, Codex % points per run
airboss usage set AGENT PERCENT [--window 5h|daily|weekly|monthly] [--resets YYYY-MM-DD[THH:MM]] [--note TEXT]
```

`queue` stops at the first problem: a merge conflict (it names the files), a red CI run (it prints the failing tests), or a moved head. Fix the problem and rerun it with the remaining PRs.

`queue --detach` starts that same queue in a new session, with stdin from `/dev/null` and its output in `~/.airboss/queue/<id>.log`. It prints the id and the log path and returns at once. The state file next to the log records the PRs, the current PR, the step and the result, and is updated as the queue moves. `queue status` lists every queue. `wait queue` follows the one that is running, or pass an id; it prints the summary and exits non-zero if the queue stopped on a problem. One queue still runs at a time; a second one waits for the lock.

Before it works on a PR, if that PR's head commit is already in a later PR in the same queue, and the later PR is not stacked on its branch, `queue` skips it with `contained in #N; lands with it`. After the later PR merges, it reports whether GitHub has marked the earlier one merged. It does not merge, close or force-push the skipped PR. If a PR's base branch is another queued PR's branch, `queue` says so and processes them in ancestry order, parent first.

`status` hides runs that finished more than 24 hours ago and ends with a count of what it hid. `--all` shows every run, `--active` only the running ones. Runs that belong to a fix round are grouped under the first name, with their round and verdict (and the verdict note, if any) shown. Rounds and verdicts are bookkeeping in the run file; airboss takes no git action for them. `launch --fix-of PREV` numbers the new run (round 2, 3, …) and links it to `PREV`. Its verdict is `--verdict`, else the one already recorded on `PREV`, else `FIX`.

`deploy` is for teams that merge one PR at a time but deploy in batches through a manual workflow. It needs the `deploy` config section below; without it the command prints how to add one. `deploy status` finds the last successful run of the deploy workflow on `ref` and lists the PRs merged to `ref` since that run's head commit (from the first-parent history: merge commits and squash commits that carry a PR number). `deploy` refuses when nothing merged since the last deploy (`--force` overrides), triggers the workflow on `ref`, and finds its own run: a new `workflow_dispatch` run on `ref`, created after the request, not one that was already listed. `--wait` blocks until the run completes, prints each job's result and exits non-zero unless it succeeded.

`usage` prints one table: agent or account, window, used %, resets, source, and how old the figure is. Sources:

- `snapshot`: Codex's own session files, per `CODEX_HOME`.
- `run log`: the newest `rate_limit_event` in the stream-json logs of that Claude Code account's runs (the account is the run's `--home`, i.e. `CLAUDE_CONFIG_DIR`; each distinct home is its own row). It carries the 5-hour and weekly utilisation and reset time. "As of" is when that log was last written, so an account with no recent run shows an old figure. If an event has only a status, the table shows that, and a rejected status counts as at the limit. Nothing is read from the config directory itself, and no tokens or keys are printed.
- `recorded`: a figure you set by hand for a tool that publishes none, stored with a timestamp in `~/.airboss/usage.json`: `airboss usage set cursor 95 --window weekly --resets 2026-11-28 --note "plan quota"`. `--window` defaults to `weekly`. `--resets` is UTC, and a bare date means the start of that day. A recorded figure is marked stale once its reset time passes, or, with no `--resets`, once a window's length (5 h, 1 day, 7 days, 31 days) has passed since it was recorded. Setting the same agent and window again replaces it.

A window that has already reset, or a stale figure, is shown as such and ignored by `launch`.

`launch` checks the agent it starts (and the account in `--home`): at `usage_warn` or more it prints a warning and goes ahead, at `usage_block` or more it refuses, and `--force` launches anyway. Codex, Claude Code and recorded figures all follow the same two thresholds.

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
  "wait_for_idle_machine": false,
  "usage_warn": 80,
  "usage_block": 95,
  "deploy": {"workflow": "deploy.yml", "ref": "main", "batch": 5},
  "agents": {
    "codex": {"defaults": {"model": "gpt-6.1-sol", "effort": "medium"}}
  }
}
```

- `queue` assumes CI is a `workflow_dispatch` workflow that takes the PR number and head SHA, run from the base branch. That keeps secrets and runner code on the trusted branch. Leave `migration_dir` empty to skip renumbering.
- `wait_for_idle_machine` (default false) makes `queue` wait, before it dispatches CI and again after a merge, until this workflow has no run in progress and the 1-minute load is below `max_load`. Set it when CI runs on self-hosted runners on this same machine, so a queue does not start a job while the machine is busy. With hosted runners the load here says nothing about CI, and waiting for it only delays the queue.
- `usage_warn` (default 80) and `usage_block` (default 95): the percentages of a known current limit window at which `launch` warns and refuses. `--force` overrides the refusal.
- `deploy` is optional. `workflow` is the manual (`workflow_dispatch`) deploy workflow file, `ref` the branch it deploys, `batch` (default 5) how many merged PRs make a deploy worthwhile. It is separate from the CI `workflow` above, and `queue` never triggers it.
- Agents are command templates. The placeholders are `{model}`, `{effort}`, `{home}`, `{dir}`, `{brief}` (a path) and `{brief_text}` (the contents). Set `stdin: "brief"` to pipe the brief to the agent.

## Safety notes

- airboss never kills processes on its own and never force-pushes. The one exception is `stop NAME`, which acts only on the run named on the command line: its own process group (each `launch` starts a run in a new session), or for an adopted run just its PID, plus processes holding its log for agents that replace themselves. It merges only through `gh pr merge` after a green run on the exact head. A PR skipped because a later PR already contains its commits is left for GitHub to mark; airboss only reports that state after the later PR merges.
- Agents run with whatever permissions their own CLI grants. For Antigravity, `--dangerously-skip-permissions` still applies the deny list in `settings.json`, but **only plain prefix rules work** (`command(git push origin dev)`). `command(regex:...)` rules never matched in our tests. Test each deny rule with a harmless probe.
- Branch protection on the base branch is the real backstop where your GitHub plan allows it.

## Tests

```
python3 -m unittest -v test_airboss
```

The tests cover renumbering (collisions, two files with the same prefix, already-higher numbers, test pins), the run registry (dead or live PIDs, Antigravity denials), `launch` with a dummy agent, the 24-hour `status` view, fix rounds and verdicts, limit figures (Claude Code rate-limit events, recorded figures and their staleness, the launch thresholds and `--force`), `deploy` (merged-since from a temp git repo, run lookup, refusal, `--wait`) with `gh` faked, detached queues, stacked PRs, and the idle-machine switch.

## Formerly agentctl

Existing setups keep working: airboss still reads `~/.agentctl` (when `~/.airboss` doesn't exist) and `AGENTCTL_HOME`.

## License

MIT. See [LICENSE](LICENSE). Use it, change it, ship it, no permission needed.
