# Kintel

Kintel is a Claude Code plugin that helps you catch up on a Kaggle competition you have joined. It reads the new forum threads, public notebooks and leaderboard through Kaggle's official API. Claude then tells you what has changed since your last session and what to look at first.

<img src="figures/session-overview.svg" alt="One Kintel session. Python collects from Kaggle into a store, a subagent extracts claims from new messages, Python writes the report, and Claude writes the synthesis" width="100%">

One session, numbered by step.

## Try it

You need [Claude Code](https://code.claude.com/docs), [uv](https://docs.astral.sh/uv/) and your own [Kaggle API token](https://www.kaggle.com/docs/api). Read [Terms and data](#terms-and-data) first.

```text
/plugin marketplace add MrCPJT/kintel
/plugin install kintel@kintel
/kintel:catchup <slug>
```

If the last command is missing, run `/reload-plugins` first.

`<slug>` is the part of the competition's URL after `/competitions/`. The first session covers the last three days, and each later one starts where the last finished one ended. Kintel makes about one request every two seconds, so a first session on a busy competition takes about ten minutes.

## What you get

Claude gives you a short summary with links. It is written from a report that you can open yourself, in `~/.local/share/kintel/reports/<slug>/`. The report starts with what to look at first. This list has invented names and scores.

```markdown
## Act

- Read 1 host post, message 4021.
- Read `nadia/forest-blend`. The best public notebook score went from 0.912 to 0.918.
- Read 2 notebooks new to the top 25, `nadia/forest-blend` (rank 1), `tomasz/lightgbm-folds` (rank 14).
- Read message 4035. Priya claims LB 0.921, which would place in the top 10% of 1,204 teams.
```

The two notebook lines compare with your last session, so a first report has neither. Below the list come the leaderboard, the top notebooks with their inputs, the claims people made, the techniques that several people report, and the new posts in full. With 1,000 teams or more, the leaderboard shows where the medal cut-offs would fall. The report also says how much of its code each notebook shares with an earlier one, so you can skip the near copies.

## How it works

1. **Collect.** Python reads the pinned threads and those active since your last session, the leaderboard, the top 100 notebooks by score and the 200 run most recently. It reads the code of at most 50 notebooks at a time, and keeps only a hash and a length of each block.
2. **Extract.** Haiku reads each new message and writes down what its author claims, with a short quote. Python rejects a claim whose quote or score is not in the message.
3. **Report.** Fixed rules write the report, so the same store always gives the same page.
4. **Synthesise.** Claude reads the report and tells you what it changes for you.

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

The store is one SQLite file, `kintel.db`, so you can also query it yourself. Its tables are listed in [`store.py`](src/kintel/store.py).

Test your copy with `uv run pytest`, which also checks that every command in the skill still parses. Some limits are repeated in a test or in the agent's prompt, so change them there too. Then load your copy.

```bash
claude --plugin-dir path/to/kintel
```

## Good to know

- Kintel has been run on one live competition, on macOS. A first session cost about $1 at API prices with Opus as the main model, and a quiet one about $0.30.
- A claim is a model's one-line summary of what someone said. Kintel checks that its quote and any score are in the message. It cannot tell whose score it is, or whether the claim is true.
- The Act rules are simple cut-offs. Neither they nor the claim extraction has been measured against a person's reading yet.
- The model may name one technique in several ways, so the number of authors beside a technique can be too low.
- Kintel takes the authors of pinned topics for hosts, so open a ruling on Kaggle before you rely on it.
- Kaggle gives only a display name with a reply (seen in December 2026), and anyone can take a name. Where a host label or leaderboard position rests on a name alone, the report says `name matches`.
- A notebook's score is its best over an unknown number of tries. The report marks any score it could not find.
- Any Kaggle user can write a post aimed at the model that reads it. The extraction agent has only the Read and Write tools, but your own session reads the report with whatever tools you gave it, so keep permission prompts on.

## Terms and data

- Kintel is not affiliated with Kaggle or endorsed by it. It uses only the official `kaggle` package and your own API token.
- Kaggle's [terms](https://www.kaggle.com/terms) allow personal, non-commercial use of its content. They bar scraping, and storing a significant portion of the content. Kintel does not check that you stay within them, so read the terms and the competition's rules yourself.
- The store is in `~/.local/share/kintel`, or in `KINTEL_HOME` if you set it. It holds other people's posts, names and scores, so do not republish it, and delete the folder when you are done.
- A session sends forum messages, names and leaderboard positions to Claude.

Released under the [MIT licence](LICENSE).
