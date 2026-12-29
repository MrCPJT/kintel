# Kintel

Kintel helps you catch up on a Kaggle competition you have joined. It is a Claude Code plugin that reads recent forum threads, public notebooks and the leaderboard through Kaggle's official API. Claude then tells you what has changed since your last session and what to look at first.

<img src="figures/session-overview.svg" alt="One Kintel session. Python collects from Kaggle into a store, a subagent extracts claims from new messages, Python writes the report, and Claude writes the synthesis" width="100%">

One session, numbered by step.

## Use

You need [Claude Code](https://code.claude.com/docs), [uv](https://docs.astral.sh/uv/) and your own [Kaggle API token](https://www.kaggle.com/docs/api). Read [Terms and data](#terms-and-data) first.

```text
/plugin marketplace add MrCPJT/kintel
/plugin install kintel@kintel
/kintel:catchup <slug>
```

The slug is the part of the competition's URL after `/competitions/`. The first session covers the last three days, and each later one starts where the last finished one ended. Kintel makes about one request every two seconds, so a first session on a busy competition takes about ten minutes.

## How it works

1. **Collect.** Python reads the pinned threads and those active since your last session, the leaderboard, the top 100 notebooks by score and the 200 run most recently. It reads the code of at most 50 notebooks a run, and keeps only a hash and a length of each block.
2. **Extract.** Haiku reads each new message and writes down what its author claims, with a short quote. Python rejects a claim whose quote or score is not in the message.
3. **Report.** Fixed rules write the report, so the same store gives the same page. Its Act list names a better top notebook score, a notebook new to the top 25, a post by a host, and a claimed score that would place in the top 10%. Below that come the leaderboard, the notebooks, the claims and the posts in full.
4. **Synthesise.** Claude reads the report and tells you what it changes for you, with links.

The report also says which notebooks share code, so you can read one of a group and skip the rest. A notebook's parent is the earlier notebook that shares the most of its code, boilerplate aside, if that is at least half.

## Limits

- Nobody has evaluated the Act rules or the claim extraction. A claim is what someone said, and Kintel does not check that it is true.
- Kintel takes the authors of pinned topics for hosts. Open a ruling on Kaggle before you rely on it.
- Kaggle gives only a display name with a reply (seen in December 2026), and display names are not unique. The host label or leaderboard position beside a reply can be wrong.
- A notebook's score is its best over an unknown number of tries. The report marks any score it could not find.
- Any Kaggle user can write a post aimed at the model that reads it. The extraction agent has only the Read and Write tools, but your own session reads the report with whatever tools you gave it. Keep permission prompts on.

## Terms and data

- Kintel is not affiliated with Kaggle or endorsed by it. It uses only the official `kaggle` package and your own API token.
- Kaggle's [terms](https://www.kaggle.com/terms) allow personal, non-commercial use of its content. They bar scraping, and storing a significant portion of the content. Kintel does not check that you stay within them, so read the terms and the competition's rules yourself.
- The store is in `~/.local/share/kintel`, or in `KINTEL_HOME` if you set it. It holds other people's posts, names and scores, so do not republish it, and delete the folder when you are done.
- A session sends forum messages, names and leaderboard positions to Claude.

Run the tests with `uv run pytest`. Released under the [MIT licence](LICENSE).
