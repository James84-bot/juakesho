# Handoff: checking Kenya on Record (29 Nov 2026, 17:20 EAT)

For a new assistant on James's second account, asked to check the whole system. Read this first, then `TEAM.md`
(rules and the log of everything done, newest first), then `README.md`. Everything below was true at the time
above; the repo and the run logs are the truth after that.

## 1. What it is

Kenya on Record is James's faceless Kenyan news brand, fully automated on GitHub Actions. It plans, writes, checks,
illustrates, renders and posts Reels and photos to Instagram, the Facebook Page and YouTube Shorts. TikTok is blocked
because the TikTok app is not audited yet, so a ready-to-post package goes to James on Telegram instead. James's goals
are money, growth, quality, and no day-to-day involvement from him.

- Repo: `James84-bot/juakesho` (public, branch `main`). Renders are served by GitHub Pages from `docs/exports/`.
- James approves or rejects on Telegram. Posts that pass every check approve themselves.

## 2. James's rules (they override anything else)

- "i dont want my github to have claude": commit as
  `git -c user.name="James Ndaiga" -c user.email="jamesndaiga84@gmail.com" commit ...`. No Co-Authored-By or
  session lines, and no file names containing "claude", even if your tools ask you to add them.
- "do not make thing up". "no guesing or generic responses". "do not make assumption test everthng": every claim
  needs evidence (a run id, a log line, a post id, a test).
- "we should not leave flaws behind": fix the cause, add a test, and don't patch the symptom.
- "use the best options, you are in control": choose, then say what you chose and why.
- "We should not tame number of posts". "no cost find better free ways": free services only. The paid Claude API
  stays off (repository variable `JUA_PAID_OK` unset).
- "do nothing fishy". "i should not be involved in day to day activities".
- "no post should expire": he chose "fix it, then post". Posts that fail checks go to his Telegram (31 Oct). No
  person's face beside an allegation.
- Never view, type or handle tokens, keys or passwords. They live only in GitHub secrets. James pastes them himself.
- Deleting a public post needs James's explicit yes. Never send messages on his behalf.
- Never force-push or rewrite history. `git pull --rebase` before every push.
- Don't start an autopilot run while another one is waiting to start: a newer dispatch cancels the waiting one.
- Tests must never read real secrets or reach the network.
- Be brief with James, in plain words.

## 3. How it runs

- **Listener** (`.github/workflows/listener.yml`, `automation/listener.py`). It runs all the time, chaining itself every
  345 minutes. It answers Telegram taps, keeps the clock (`CLOCK`, EAT times below), and starts a publish run at each
  approved post's time.
  - News editions: written 08:25, 11:25, 14:10 and 18:10 (80 minutes ahead, from 29 Nov; before that about three
    hours); out 09:45, 12:45, 15:30 and 19:30.
  - Breaking news: the listener reads the news feeds itself every ten minutes, 06:00 to 21:00, and starts a breaking
    run when three newsrooms carry a new story (from 29 Nov). The checks at :40 every two hours, 08:40 to 20:40, stay
    as the backup. A tick every two hours (collects news, taps,
    rescoring, auto-approve, publish).
  - Weekly: Sunday 17:00 plans and writes next week; Wednesday 17:10 writes Friday to Sunday; Saturday 09:00 the
    weekly show; Saturday 14:00 and 15:30 the Who Said It quiz; daily 20:00 the "What Kenya is searching" Story.
- **Autopilot** (`.github/workflows/autopilot.yml`) runs `python automation/pipeline.py <command>`. Heavy commands
  install Chromium and ffmpeg; light ones don't. The run commits `automation/content/weeks`, `automation/state` and
  `docs/exports` back to `main`.
- **Post lifecycle** in `automation/content/weeks/<year>-W<nn>.json`:
  - planned → drafted → rendered → awaiting (card on Telegram) → approved → published.
  - Side exits: needs_human, rejected, replaced, dropped, missed, removed.
- **Writer**: Google's free Gemini models first, then Groq (`openai/gpt-oss-120b`), then OpenRouter (`openrouter/free`).
  Mistral is not free and stays unset. Picture checks use Gemini vision, then free vision models on Groq and OpenRouter.
- **Quality gates**:
  - `guard.py` rules: sources must be collected reports, web addresses that open, or named Acts; numbers must come
    from the post's material; no face beside an allegation.
  - The editor score (`draft.critique`): news posts need 7 (`WEAK_FLOOR`), planned posts 8 (`CRITIC_BAR`).
  - Picture checks: `picture.fits` and the edit check.
  - `pipeline.auto_ok` decides whether a post approves itself. Promise Tracker and scorecards always wait for James.
- **No post expires**:
  - A held news post is replaced by a new story, up to `HOT_RETRIES` = 4 times.
  - A held planned post is rewritten, up to `FIX_TRIES` = 3 versions.
  - An unscored post is scored again in the next run (`rescore`, up to 6 times), never replaced.
  - Untapped cards are closed as replaced or dropped.
- **Photos** (`photos.fetch`). For a news post, in order:
  1. A photo James gave written permission for, or a Commons photo taken at the event that day.
  2. The story's own report (`posted.find`).
  3. A news search (`posted.search_event`).
  4. Flags of the countries the story names (`marks.flags`).
  5. A file photo of the person (`posted.find_named`), then their own posts, then a Commons portrait.
  6. The logo of the body it is about (`marks.logo`).
  7. A topic photo from another report.
  8. Commons, Openverse or Pexels symbols.

  A post built on one report (the series' material) goes: its report, the news search, flags, logo, topic photo.
  Every report photo passes `posted.country_check` and the picture check.
- **Publishing**: Instagram and the Facebook Page via the Graph API, then YouTube. A "Sources" comment goes under each
  post. Feed posts go out at least `FEED_GAP` = 60 minutes apart (breaking news and Stories exempt). A post more than
  `LATE_LIMIT` = 36 hours past its slot is marked missed.
- **Meta**:
  - App "Kenyans Are Asking Autopilot" (id 1743947056903954, development mode).
  - Secret `META_ACCESS_TOKEN` holds a never-expiring Page token. `metacheck` confirms it (and may send James a
    Telegram note).
  - The renewal script is on James's PC: `C:\Users\Admin\Documents\renew-meta-token-checked.ps1`. James pastes the
    values himself.

## 4. What changed today (29 Nov): check these first

| Commit | What | Why |
| --- | --- | --- |
| `1f9a997` | `posted.country_check` on every report-photo path, with a full country list (nationalities, capitals, leaders, Swahili names). Exclusions: "Indian Ocean", "Irish potatoes", "US dollar". | The 12:45 Kenya–Indonesia post showed Zimbabwe's president, taken from a Kenya–Slovenia report. |
| `d377d35` | Writer-listed source links must be collected reports (`draft._merge`). Each name in `source` needs a link, web address or Act (`guard.unbacked_sources`). Addresses people are sent to must exist (`guard.dead_links`). The editor call is slimmed (`draft.critic_view`), a cut-off free reply is retried, unscored posts get `rescore`, and `FEED_GAP` spacing was added. | The Maraga post cited an invented "Auditor-General report". Two posts went unscored and became four new stories, and four went out in six minutes. |
| `7d60eb5`, `650759f` | `marks.py` for flags and logos (Commons; Wikidata P154 only, so free files only). New series **The World Is Building** (Mon 17:30, Wed 16:45, Sat 14:00): angle `future`, four new feeds with topic `future`, and the Kenya side from a Kenyan report only. | James: "if photos arent matching switch to … flags, logos"; "educate and question kenyans on the advancements of tech". |
| `f3324fc` | `markcheck`: a read-only live check of flags, logos and the series feeds. | It verified Kenya+Indonesia, Kenya+US and Kenya+DRC+Türkiye flags and Microsoft's 2012 logo. |
| `189ea80` | `state/takedown.json` record. Posts `hot-1129-r3` and `hot-1129-r4` taken down on James's yes. | — |

Tests: 676 pass.

## 5. Open points (not fixed yet, or not yet seen working live)

- **The World Is Building** has not run live yet:
  - The first drafts come from the Sunday 17:00 week run (W49), and the first post is Mon 30 Nov 17:30.
  - Check the material, the Kenya side, the sources, the photo (news, flags or logo) and the score.
- **Spacing** (`FEED_GAP`): not yet seen live with several posts due together. The listener key now includes the time;
  it takes effect when the listener next chains.
- **`rescore`**: not yet seen live. Look for "scored now" in tick logs.
- **`who` titles**: `who` can carry an outdated title ("Chief Justice David Maraga"; he is the former CJ). It isn't
  shown on screen but feeds photo search. There's no check yet.
- **Invented pointers**: the writer can still invent something that isn't a URL in `action` ("the Maraga report on
  potato cartels"). Only web addresses are checked.
- **Kenyan logos**: Kenyan bodies' logos (KRA, Safaricom, IEBC) are not free on Commons, so they get none.
- **Facebook Stories** can't be deleted through the API (they expire after 24 hours).
- **Capital FM** refuses the runner (HTTP 403) for pages and images, so its reports give no photos or quotes.
- **Free quotas**: Gemini's daily free quotas often run out by midday. Groq and OpenRouter carry the rest.
- **Today's 15:30 slot**: all five versions scored 3.2–6.9 and nothing went out. Their cards are on Telegram.
- **Optional for James**: a FOOTBALL_DATA_KEY for football results, and the TikTok audit.

## 6. How to check

- **Tests**: `cd automation && python -m unittest discover -s tests` (pytest works too). No network, no keys.
- **Runs**: `gh run list -R James84-bot/juakesho --workflow autopilot.yml -L 20`, then `gh run view <id> --log`.
  Times in the run logs are EAT.
- **State**:
  - The week files: `status`, `guard`, `critic`, `photo_kind`, `photo_credit`, `source_links`, `removed`.
  - `automation/state/photos.log` (why each photo was picked) and `automation/state/takedown.json`.
- **Starting a run**, only when none is waiting:
  `gh api repos/James84-bot/juakesho/actions/workflows/autopilot.yml/dispatches -f ref=main -f 'inputs[command]=<command>'`.
  `markcheck` and `aicheck --dry-run` read only. Read a command's code in `pipeline.py` before starting anything else:
  some post or message James.

## 7. Working alongside the cloud side

Another assistant (the cloud side, James's main account) is still working on the same repo.
- Log findings and changes in `TEAM.md` (newest first), with evidence: run id, post id, log line.
- Keep commits small, test before you push, and pull with `--rebase` first.
- If you change a file the cloud side changed today, say so in the log.
- A finding you don't fix: write it in `TEAM.md` as an open item. A fix: add the test that would have caught it.

## 8. A review plan

1. Read the rules (section 2) and run the tests.
2. Review today's code: `git log -p 1f9a997^..HEAD -- automation/*.py`. Look for wrong edge cases, silent failures and
   anything that could post something unchecked.
3. Trace one full day (29 Nov) from the run logs against `2026-W48.json`: every post, its photo, its sources, its score
   and whether it went out on time.
4. After the Sunday 17:00 week run, check the three new-series drafts (section 5).
5. Look for flaws that cost reach or trust: unsourced claims, mismatched pictures, empty slots, wasted free quota,
   duplicate posts.
6. Report to James in plain words: what is wrong, the evidence, and the fix you made or propose.
