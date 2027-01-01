# Kintel

Kintel is a Claude Code plugin that helps you catch up on a Kaggle competition you have joined. It reads the new forum threads, public notebooks and leaderboard through Kaggle's official API. Claude then tells you what has changed since your last session and what to look at first.

<img src="figures/session-overview.svg" alt="One Kintel session. Python collects from Kaggle into a store, a subagent extracts claims from new messages, Python writes the report, and Claude writes the synthesis" width="100%">

One session, numbered by step.

## Try it

You need macOS or Linux, [Claude Code](https://code.claude.com/docs), [uv](https://docs.astral.sh/uv/) and your own [Kaggle API token](https://www.kaggle.com/docs/api). Read [Terms and data](#terms-and-data) first.

```text
/plugin marketplace add MrCPJT/kintel
/plugin install kintel@kintel
/kintel:catchup <slug>
```

If the last command is missing, run `/reload-plugins` first.

`<slug>` is the part of the competition's URL after `/competitions/`. The first session covers the last three days, and each later one starts where the last finished one ended. Kintel makes about one request every two seconds, so a first session on a busy competition takes about 12 minutes.

## What you get

Claude gives you a summary with links. It is written from a report that you can open yourself, in `~/.local/share/kintel/reports/<slug>/`. The report starts with the Act list, which says what to look at first. The names and scores in this one are invented.

```markdown
## Act

- Read 1 host post, message 4021 (topic 388).
- Read `nadia/forest-blend`. The best public notebook score went from 0.912 to 0.918.
- Read 2 notebooks new to the top 25, `nadia/forest-blend` (rank 1), `tomasz/lightgbm-folds` (rank 14).
- Read message 4035 (topic 391). Its author claims LB 0.921, which would place in the top 10% of 1,204 teams.
```

The two notebook lines compare with your last session, so a first report has neither. A claimed score is listed only if it also beats the best public score that Kintel found, because many posts quote a public notebook's own score. A public score that beats first place does not count, because it may come from another competition. Below the list come the leaderboard, the top 25 notebooks with their inputs, the other notebooks that are new or changed, the claims people made, the techniques that several people report, and the new posts in full. With 1,000 teams or more, the leaderboard shows where the medal cut-offs would fall. The report also says how much of its code each notebook shares with an earlier one, so you can skip the near copies.

## Evidence

On 31 December 2026 four separate first sessions, two of them on a slightly earlier prompt, read the same 187 posts from one live competition. These are the project's own tests.

| Measure | Result |
|---|---|
| Agreement | On average two sessions shared 95% of the posts with a claim, 80% of the leaderboard scores, 72% of the cross-validation scores and 30% of the technique names |
| Quotes | In a test the day before, 406 of 409 claims had a quote that is in the post. The code refused the other three |
| Cost and time | Each of the four read about 200 new posts in 11 to 13 minutes, and cost $1.11 to $1.36 at API prices with Claude Opus 5.5 as the main model. A session with nothing new cost $0.30 |

## How it works

1. **Collect.** Python reads the pinned threads and those active since your last session, the leaderboard, the top 100 notebooks by score and the 200 run most recently. It reads the code of at most 50 notebooks each time, and keeps only a hash and a length of each block.
2. **Extract.** Haiku reads each new message and writes down what its author claims, with a short quote. Python rejects a claim whose quote or score is not in the message.
3. **Report.** Fixed rules write the report from what was collected, so the same data always gives the same report.
4. **Synthesise.** Claude reads the report, tells you what it changes for you, and closes the session so that the next one starts from there.

## Change it

Kintel is two prompts and eight small Python modules. Clone the repository and edit your copy.

| To change | Edit |
|---|---|
| What goes in the Act list and the report | [`report.py`](src/kintel/report.py), with its cut-offs at the top |
| What counts as a claim | [`claim-extractor.md`](agents/claim-extractor.md) |
| What a claim must pass | [`claims.py`](src/kintel/claims.py) |
| How many notebooks are read | the limits at the top of [`collect.py`](src/kintel/collect.py) |
| How far back the first session goes | `FIRST_WINDOW_DAYS` in [`store.py`](src/kintel/store.py) |
| How Claude sums up | [`SKILL.md`](skills/catchup/SKILL.md) |

Everything Kintel collects goes into one SQLite file, the store (`kintel.db`), so you can also query it yourself. Its tables are listed in [`store.py`](src/kintel/store.py).

Test your copy with `uv run pytest`, which also checks that every command in the skill still parses. Some limits are repeated in a test or a prompt, so change them there too. Then load your copy.

```bash
claude --plugin-dir path/to/kintel
```

## Good to know

- Kintel has been run in full on one live competition, and its Python steps on four others, all on macOS. Linux has had only the unit tests, and Windows is untested.
- A claim is a model's one-line summary of what someone said. Kintel checks that its quote and any score are in the message. It cannot tell whose score it is, or whether the claim is true.
- The Act rules are simple cut-offs. Neither they nor the claim extraction has been measured against a person's reading yet.
- The model often names one technique in several ways, so the list of techniques can miss one or count too few of its authors.
- Kintel takes the authors of pinned threads for hosts, which can be wrong, so open a host's post on Kaggle before you rely on it.
- Kaggle gives only a display name with a reply (seen in December 2026), and anyone can take a name. Where a host label or leaderboard position rests on a name alone, the report says `name matches`.
- Kintel reads a thread again only after a new comment, so it can miss an edit to an older post, even a host's.
- A notebook's score is its best over an unknown number of tries, and Kaggle does not say which competition it comes from. The report marks a score that beats first place, and one it could not find.
- Any Kaggle user can write a post aimed at the model that reads it. The extraction agent has only the Read and Write tools, but Claude itself reads the report with whatever tools you gave it. Keep permission prompts on, and refuse any read or write outside Kintel's folder.

## Terms and data

- Kintel is not affiliated with Kaggle or endorsed by it. It uses only the official `kaggle` package and your own API token.
- Kaggle's [terms](https://www.kaggle.com/terms) allow personal, non-commercial use of its content. They bar scraping, and storing a significant portion of the content. Kintel does not check that you stay within them, so read the terms and the competition's rules yourself.
- The store is in `~/.local/share/kintel`, or in `KINTEL_HOME` if you set it. It holds other people's posts, names and scores, so do not republish it, and delete the folder when you are done.
- A session sends to Claude what the report holds, and the start of any older comment that a new post answers. That is forum posts, names, leaderboard positions, and the titles, inputs and scores of notebooks. Claude Code keeps its own record of each session, so deleting the store does not delete that.

Released under the [MIT licence](LICENSE).
