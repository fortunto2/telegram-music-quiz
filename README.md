# Telegram music quiz with a Claude judge

A party music quiz for friends in one Telegram group. The host plays fragments
from a laptop; everyone types their guess in the group; a Claude Code session
reads the chat and scores the first right answer. No screen needed: the bot posts
everything to the chat.

```
 host's laptop                              Telegram group
┌───────────────────────────┐   sendMessage  ┌──────────────────┐
│ player.html  ──▶ server.py│ ─────────────▶ │ 🎵 Category · #3 │
│  (fragments,   (scores,   │                │ 2 s — 3 points   │
│   table, chat)  log.jsonl)│                │                  │
│        ▲            │     │   messages     │ «смус криминал»  │
│        │       Monitor    │ ◀───────────── │                  │
│        │            ▼     │  (channel)     │ ✅ Маша +3 👍    │
│  /api/win ◀── Claude judge│                └──────────────────┘
└───────────────────────────┘
```

## How a question goes
1. Host clicks **2 s** (3 points). The bot posts the category and «song N, write your answer».
2. No winner: **7 s** (2 points), then **20 s** (1 point).
3. The judge scores by the time the message was *sent*, so a slow judge never costs anyone points.
4. A win: crowd cheer, the full fragment, 👍 on the winner's message, the table updates.

Judging is lenient on purpose (it is a speed game): the start of a word, initials,
transliteration and typos all count. An artist alone counts only if nobody names the
song within 15 s, and never in a category that already names the artist. Hosts
override the judge with a reply («+», «нет») or a reaction.

## Pieces
| File | What it does |
|---|---|
| `quiz/server.py` | Catalog from the audio folders, game state, scoring, Telegram posts with retries, score ledger, member list |
| `quiz/player.html` | Host UI: categories, fragment buttons, long-track and bonus-mix players with seek and resume, ranked table with manual ✓/±/✕, live chat feed, sound effects |
| `CLAUDE.md` | Rules for the judge session (Russian) |
| `quiz/program.json` | The evening's program: tours → categories |
| `quiz/cut_sections.py` | Cuts 2/7/20 s fragments from full tracks (the loudest 20 s window, usually the chorus) |
| `quiz/members.py` | Lists group members and avatars through the host's own Telegram account (the Bot API cannot) |
| `quiz/telegram-plugin-quiz.patch` | Patch for the official Telegram channel plugin: reply context, reactions, a chat log |
| `start.sh` | Starts the server (auto-restart), keeps the Mac awake, opens the player, starts or resumes the judge |

## Setup
1. Audio is not in the repo. Put categories under `Овощевоз/` and `Наше/` (any depth); a
   song is three files `<Answer> 1.mp3`, `<Answer> 2.mp3`, `<Answer> 3.mp3`. A folder of whole
   tracks becomes a long-player category; a folder with one mix and pictures becomes a bonus round.
2. Create a bot with @BotFather, turn privacy off (`/setprivacy` → Disable), add it to the group,
   make it an admin if hosts should mark winners with reactions.
3. Install the channel plugin: `claude plugin install telegram@claude-plugins-official`, put the token in
   `~/.claude/channels/telegram/.env`, allow the group in `access.json` with `requireMention: false`,
   then apply the patch inside the plugin's cache folder: `patch -p0 < quiz/telegram-plugin-quiz.patch`.
4. Local files (git-ignored): `state/config.json` (`{"chat_id": <group id>}`), `CLAUDE.local.md`
   (group, bot, hosts' user ids), optionally `state/members.env` for the member list.
5. `./start.sh`, then open http://127.0.0.1:8777.

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), ffmpeg, Claude Code with channels.

## License
MIT
