"""Music quiz server: player UI, catalog, scores, Telegram announcements.

Run:  python3 quiz/server.py          (from ~/Music/Квиз)  → http://127.0.0.1:8777
The judge (Claude session with --channels) reads GET /api/state and calls POST /api/win.
Only sendMessage/sendPhoto/getChatMember go to Telegram from here; getUpdates belongs
to the channel plugin (two pollers on one token would steal each other's updates).
"""

import json
import re
import time
import urllib.parse
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread

ROOT = Path(__file__).resolve().parent.parent  # ~/Music/Квиз
STATE = ROOT / "state"
GAME = STATE / "game.json"
CONFIG = STATE / "config.json"
LOG = STATE / "log.jsonl"
SOURCES = ["Овощевоз", "Наше"]
POINTS = {0: 2, 1: 3, 2: 2, 3: 1}  # 0 = whole track (long player); fragments 2 s / 7 s / 20 s
FRAG_LEN = {1: 2, 2: 7, 3: 20}
PORT = 8777
ARTIST_WAIT = 15  # s after the question opened; then the first right artist wins
ARTIST_POINTS = 1
lock = Lock()


# ---------- catalog ----------
def song_key(name: str) -> tuple[str, int] | None:
    stem = re.sub(r"\.(mp3|wav|m4a)$", "", name, flags=re.I).strip()
    m = re.match(r"^(.*?)[\s_]*([123])$", stem)
    if not m:
        return None
    title = re.sub(r"(?<=[A-Za-z])39(?=[A-Za-z ]|$)", "'", m.group(1).strip())  # "Don39t" → "Don't"
    return title.replace("∕", "/"), int(m.group(2))


def clean_title(t: str) -> str:
    t = re.sub(r"(?<=[A-Za-z])39(?=[A-Za-z ]|$)", "'", t)
    t = re.sub(r"\[[^\]]*\]", "", t)          # [mp3crazy.me]
    t = re.sub(r"\s*\(\d?\)?\s*$", "", t)     # trailing (2) or a stray "("
    t = re.sub(r"\s*\($", "", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def build_catalog() -> list[dict]:
    sections = []
    for src in SOURCES:
        base = ROOT / src
        for d in sorted(p for p in base.rglob("*") if p.is_dir()):
            files = [f for f in d.iterdir() if f.is_file() and not f.name.startswith(".")]
            songs: dict[str, dict] = {}
            for f in files:
                k = song_key(f.name)
                if not k:
                    continue
                title, n = k
                songs.setdefault(title, {"answer": title, "frags": {}})["frags"][n] = (
                    "/media/" + urllib.parse.quote(str(f.relative_to(ROOT)))
                )
            images = sorted(
                "/media/" + urllib.parse.quote(str(f.relative_to(ROOT)))
                for f in files if f.suffix.lower() in (".jpg", ".png", ".jpeg")
            )
            extra = sorted(
                "/media/" + urllib.parse.quote(str(f.relative_to(ROOT)))
                for f in files if f.suffix.lower() == ".mp3" and not song_key(f.name)
            )
            if not songs and not images and not extra:
                continue
            # a folder of whole tracks (no 1/2/3 fragments, no pictures) = long-player category
            full = [] if (songs or images) else extra
            rel = d.relative_to(base)
            name = rel.parts[-1]
            sid = f"{src}/{rel}"
            sections.append({
                "id": sid,
                "source": src,
                "path": str(rel),
                "name": re.sub(r"^Я_ЗАПАС\s*\d*\s*", "", name).strip(),
                "reserve": name.startswith("Я_ЗАПАС"),
                "songs": [
                    {"id": f"{sid}#{t}", "answer": s["answer"],
                     "frags": [s["frags"].get(i) for i in (1, 2, 3)]}
                    for t, s in sorted(songs.items())
                ] + [
                    {"id": f"{sid}#{t}", "answer": t, "frags": [None, None, None], "full": u}
                    for u in full
                    for t in [clean_title(urllib.parse.unquote(u).rsplit("/", 1)[-1].rsplit(".", 1)[0])]
                ],
                "images": images,
                "extra_audio": [] if full else extra,
            })
    return sections


CATALOG = build_catalog()
SONGS = {s["id"]: (sec, s) for sec in CATALOG for s in sec["songs"]}


# ---------- state ----------
def load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(path)


def log(event: str, **kw) -> None:
    with LOG.open("a") as f:
        f.write(json.dumps({"t": time.time(), "event": event, **kw}, ensure_ascii=False) + "\n")


def ledger(name: str, delta: int, why: str, **kw) -> None:
    with (STATE / "scores.jsonl").open("a") as f:
        f.write(json.dumps({"t": time.strftime("%H:%M:%S"), "name": name, "delta": delta, "why": why, **kw},
                           ensure_ascii=False) + "\n")


def game() -> dict:
    return load(GAME, {"scores": {}, "names": {}, "current": None, "played": [], "tour": ""})


# ---------- telegram ----------
def token() -> str | None:
    env = Path.home() / ".claude/channels/telegram/.env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            return line.split("=", 1)[1].strip()
    return None


def tg_async(method: str, tries: int = 12, **params) -> None:
    """Fire-and-forget with retries (5 s apart): a dropped connection delays, never loses."""
    def run():
        for _ in range(tries):
            r = tg(method, **params)
            if r.get("ok") or "error_code" in r:  # error_code = Telegram said no; retrying won't help
                return
            time.sleep(5)
    Thread(target=run, daemon=True).start()


def tg(method: str, **params) -> dict:
    cfg = load(CONFIG, {})
    tok = token()
    if not tok or not cfg.get("chat_id"):
        return {"ok": False, "error": "no token or chat_id"}
    params.setdefault("chat_id", cfg["chat_id"])
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/{method}", data, timeout=8) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = json.loads(e.read() or b"{}")
        log("tg_error", method=method, error=body.get("description", str(e)))
        return body
    except Exception as e:  # noqa: BLE001 - announce failures must never break the game
        log("tg_error", method=method, error=str(e))
        return {"ok": False, "error": str(e)}


def tg_photo(path: Path, caption: str = "") -> dict:
    cfg = load(CONFIG, {})
    tok = token()
    if not tok or not cfg.get("chat_id"):
        return {"ok": False}
    boundary = "quizboundary7"
    parts = []
    for k, v in (("chat_id", str(cfg["chat_id"])), ("caption", caption)):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="p.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n".encode() + path.read_bytes() + b"\r\n"
    )
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/sendPhoto", body,
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def tg_album(paths: list[Path], caption: str = "") -> dict:
    """Up to 10 photos as one album, each numbered — the bonus round has no screen, only phones."""
    cfg = load(CONFIG, {})
    tok = token()
    if not tok or not cfg.get("chat_id"):
        return {"ok": False}
    boundary = "quizalbum7"
    media = [{"type": "photo", "media": f"attach://p{i}", "caption": (f"{caption}\n" if i == 0 and caption else "") + f"#{i + 1}"}
             for i in range(len(paths))]
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in (("chat_id", str(cfg["chat_id"])), ("media", json.dumps(media, ensure_ascii=False)))]
    for i, path in enumerate(paths):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="p{i}"; filename="p{i}.jpg"\r\n'
                     "Content-Type: image/jpeg\r\n\r\n".encode() + path.read_bytes() + b"\r\n")
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMediaGroup", body,
                                 {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    for _ in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            log("tg_error", method="sendMediaGroup", error=str(e))
            time.sleep(3)
    return {"ok": False}


def display_name(g: dict, user: str, user_id: str | None) -> str:
    if user_id and user_id in g["names"]:
        return g["names"][user_id]
    name = user
    if user_id:
        r = tg("getChatMember", user_id=user_id)
        u = r.get("result", {}).get("user", {}) if r.get("ok") else {}
        name = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or user
        g["names"][user_id] = name
    return name


def players(g: dict) -> list[dict]:
    """Everyone known: chat members we have names for, people who wrote, people with points."""
    names = dict(g.get("names", {}))
    f = Path.home() / ".claude/channels/telegram/chat.jsonl"
    for ln in f.read_text().splitlines() if f.exists() else []:
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        uid = r.get("user_id")
        if uid and uid not in names and r.get("kind") == "message":
            names[uid] = r.get("name") or r.get("user") or uid
    excluded = set(g.get("excluded", []))
    uid_of = {n: u for u, n in names.items()}
    seen, out = set(), []
    for name in list(names.values()) + list(g["scores"].keys()):
        if name in seen:
            continue
        seen.add(name)
        wins = sum(1 for p in g["played"] if p.get("winner") == name)
        uid = uid_of.get(name)
        un = g.get("usernames", {}).get(uid) if uid else None
        link = f"https://t.me/{un}" if un else (f"tg://user?id={uid}" if uid else None)
        av = f"/media/state/avatars/{uid}.jpg" if uid and (STATE / "avatars" / f"{uid}.jpg").exists() else None
        out.append({"name": name, "score": g["scores"].get(name, 0), "wins": wins, "excluded": name in excluded,
                    "user_id": uid, "username": un, "link": link, "avatar": av})
    out.sort(key=lambda r: (r["excluded"], -r["score"], r["name"]))
    return out


def scoreboard(g: dict) -> str:
    excluded = set(g.get("excluded", []))
    rows = sorted(((n, p) for n, p in g["scores"].items() if n not in excluded), key=lambda kv: -kv[1])
    if not rows:
        return "Пока ни у кого нет очков."
    medals = ["🥇", "🥈", "🥉"]
    return "\n".join(f"{medals[i] if i < 3 else f'{i + 1}.'} {n} — {p}" for i, (n, p) in enumerate(rows))


# ---------- actions ----------
def act_play(body: dict) -> dict:
    sec, song = SONGS[body["song_id"]]
    frag = int(body["frag"])
    with lock:
        g = game()
        cur = g["current"]
        now = time.time()
        new = not cur or cur["song_id"] != song["id"]
        if new:
            n = 1 + sum(1 for p in g["played"] if p.get("section") == sec["id"])
            cur = {"song_id": song["id"], "section": sec["id"], "category": sec["name"],
                   "answer": song["answer"], "n": n, "frag_times": {}, "open": True,
                   "winner": None, "started": now}
            g["current"] = cur
        cur["frag_times"][str(frag)] = now
        cur["frag"] = frag
        # category header goes out once, with its first song — browsing categories stays silent
        header = ""
        if new and g.get("tour") != sec["id"]:
            header = f"📂 Категория: {sec['name']}\n\n"
            g["tour"] = sec["id"]
        save(GAME, g)
    pts = POINTS[frag]
    if cur["open"]:
        if new:
            what = "Песня целиком" if frag == 0 else f"Фрагмент {frag} ({FRAG_LEN[frag]} сек)"
            text = header + (f"🎵 {cur['category']} · песня {cur['n']}\n"
                    f"{what} — {pts} очк{'а' if pts > 1 else 'о'}. Пишите ответ!")
        elif frag == 0:
            text = ""
        else:
            text = f"🔁 Ещё раз, фрагмент {frag} ({FRAG_LEN[frag]} сек) — теперь {pts} очк{'а' if pts > 1 else 'о'}"
        if text:
            tg_async("sendMessage", text=text)
    log("play", song=song["id"], frag=frag, category=cur["category"], answer=cur["answer"],
        n=cur["n"], open=cur["open"], new=new)
    return {"ok": True, "current": cur}


def act_win(body: dict) -> dict:
    with lock:
        g = game()
        cur = g["current"]
        if not cur or not cur["open"]:
            return {"ok": False, "reason": "closed", "winner": cur and cur.get("winner")}
        if body.get("song_id") and body["song_id"] != cur["song_id"]:
            return {"ok": False, "reason": "stale: another song is playing now", "now": cur["answer"]}
        ts = body.get("ts")
        if isinstance(ts, str):
            try:
                from datetime import datetime
                ts = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
        ts = float(ts) if ts else time.time()
        # fragment that was playing when the message was sent (Telegram ts has 1 s resolution)
        frag = 1
        for k, t in sorted(cur["frag_times"].items(), key=lambda kv: kv[1]):
            if ts + 1 >= t:
                frag = int(k)
        pts = int(body.get("points") or POINTS[frag])
        name = body.get("name") or display_name(g, body.get("user", "?"), body.get("user_id"))
        if name in g.get("excluded", []):
            return {"ok": False, "reason": f"{name} не играет (исключён ведущим)"}
        g["scores"][name] = g["scores"].get(name, 0) + pts
        ledger(name, pts, "win", song=cur["answer"], category=cur["category"], said=body.get("text", ""))
        cur["open"] = False
        cur["winner"] = {"name": name, "points": pts, "frag": frag, "text": body.get("text", ""),
                         "secs": max(0.0, round(ts - cur["started"], 1))}
        g["played"].append({"section": cur["section"], "song": cur["song_id"], "winner": name, "points": pts})
        save(GAME, g)
    if body.get("message_id"):
        tg_async("setMessageReaction", chat_id=body.get("chat_id") or load(CONFIG, {}).get("chat_id"),
                 message_id=body["message_id"], reaction=json.dumps([{"type": "emoji", "emoji": "👍"}]))
    tg_async("sendMessage", text=f"✅ {name} угадал(а) за {cur['winner']['secs']} с: «{cur['answer']}» +{pts}")
    log("win", **cur["winner"], song=cur["song_id"])
    return {"ok": True, "winner": cur["winner"]}


def act_artist(body: dict) -> dict:
    """Judge saw a correct ARTIST (not the song). Held as a candidate; the earliest one
    wins ARTIST_POINTS if nobody names the song within ARTIST_WAIT s of the question opening."""
    with lock:
        g = game()
        cur = g["current"]
        if not cur or not cur["open"]:
            return {"ok": False, "reason": "closed"}
        if body.get("song_id") and body["song_id"] != cur["song_id"]:
            return {"ok": False, "reason": "stale"}
        name = body.get("name") or display_name(g, body.get("user", "?"), body.get("user_id"))
        if name in g.get("excluded", []):
            return {"ok": False, "reason": "excluded"}
        ts = body.get("ts")
        try:
            from datetime import datetime
            ts = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp() if ts else time.time()
        except ValueError:
            ts = time.time()
        cands = cur.setdefault("artist_cands", [])
        if not any(c["name"] == name for c in cands):
            cands.append({"name": name, "ts": ts, "message_id": body.get("message_id"), "chat_id": body.get("chat_id"),
                          "text": body.get("text", "")})
            cands.sort(key=lambda c: c["ts"])
        save(GAME, g)
        due = cur["started"] + ARTIST_WAIT
    log("artist_candidate", name=name, song=cur["song_id"], due_in=round(due - time.time(), 1))
    return {"ok": True, "queued": True, "awarded_after_s": max(0, round(due - time.time(), 1))}


def refresh_members() -> dict:
    """Pull group members (via the host's Telegram session, quiz/members.py) into names; keeps names already set."""
    import subprocess
    try:
        r = subprocess.run(["uv", "run", "-q", str(ROOT / "quiz/members.py")], capture_output=True, text=True,
                           timeout=60, cwd=ROOT)
        members = json.loads(r.stdout or "{}")
    except Exception as e:  # noqa: BLE001 - members are a convenience, never break the game
        log("members_error", error=str(e))
        return {"ok": False, "error": str(e)}
    added = []
    with lock:
        g = game()
        users = g.setdefault("usernames", {})
        for uid, m in members.items():
            name = m["name"] if isinstance(m, dict) else m
            if isinstance(m, dict) and m.get("username"):
                users[uid] = m["username"]
            if uid not in g["names"]:
                g["names"][uid] = name
                added.append(name)
        save(GAME, g)
    return {"ok": True, "total": len(members), "added": added}


def members_watch() -> None:
    while True:
        refresh_members()
        time.sleep(60)


def artist_watch() -> None:
    while True:
        time.sleep(1)
        with lock:
            g = game()
            cur = g.get("current")
            if not cur or not cur.get("open") or not cur.get("artist_cands"):
                continue
            if time.time() < cur["started"] + ARTIST_WAIT:
                continue
            c = cur["artist_cands"][0]
            g["scores"][c["name"]] = g["scores"].get(c["name"], 0) + ARTIST_POINTS
            ledger(c["name"], ARTIST_POINTS, "artist", song=cur["answer"], category=cur["category"], said=c["text"])
            cur["open"] = False
            cur["winner"] = {"name": c["name"], "points": ARTIST_POINTS, "frag": cur.get("frag", 0), "text": c["text"],
                             "secs": max(0.0, round(c["ts"] - cur["started"], 1)), "artist_only": True}
            g["played"].append({"section": cur["section"], "song": cur["song_id"], "winner": c["name"], "points": ARTIST_POINTS})
            save(GAME, g)
        if c.get("message_id"):
            tg_async("setMessageReaction", chat_id=c.get("chat_id") or load(CONFIG, {}).get("chat_id"),
                     message_id=c["message_id"], reaction=json.dumps([{"type": "emoji", "emoji": "👍"}]))
        tg_async("sendMessage", text=f"🎤 Песню никто не назвал, а {c['name']} угадал(а) исполнителя: «{cur['answer']}» +{ARTIST_POINTS}")
        log("win", **cur["winner"], song=cur["song_id"])


def act_reveal(body: dict) -> dict:
    with lock:
        g = game()
        cur = g["current"]
        if not cur:
            return {"ok": False}
        if body.get("song_id") and body["song_id"] != cur["song_id"]:
            return {"ok": False, "reason": "this song is not the one playing"}
        was_open = cur["open"]
        cur["open"] = False
        if was_open:
            g["played"].append({"section": cur["section"], "song": cur["song_id"], "winner": None, "points": 0})
        save(GAME, g)
    if was_open:
        tg_async("sendMessage", text=f"🤷 Никто не угадал. Это «{cur['answer']}»")
    log("reveal", song=cur["song_id"], answer=cur["answer"])
    return {"ok": True}


def act_adjust(body: dict) -> dict:
    with lock:
        g = game()
        name = body["name"]
        g["scores"][name] = g["scores"].get(name, 0) + int(body["delta"])
        ledger(name, int(body["delta"]), "manual")
        if g["scores"][name] == 0 and body.get("drop"):
            del g["scores"][name]
        save(GAME, g)
    return {"ok": True, "scores": g["scores"]}


def act_exclude(body: dict) -> dict:
    with lock:
        g = game()
        ex = set(g.get("excluded", []))
        (ex.add if body.get("excluded", True) else ex.discard)(body["name"])
        g["excluded"] = sorted(ex)
        save(GAME, g)
    log("exclude", name=body["name"], excluded=body.get("excluded", True))
    return {"ok": True, "excluded": g["excluded"]}


def act_announce(body: dict) -> dict:
    text = body.get("text", "")
    if body.get("scores"):
        text = (text + "\n\n" if text else "🏆 Счёт:\n") + scoreboard(game())
    if body.get("section"):
        with lock:
            g = game()
            g["tour"] = body["section"]
            save(GAME, g)
    return tg("sendMessage", text=text)


def act_photo(body: dict) -> dict:
    rel = urllib.parse.unquote(body["url"].removeprefix("/media/"))
    p = (ROOT / rel).resolve()
    if ROOT not in p.parents:
        return {"ok": False}
    return tg_photo(p, body.get("caption", ""))


def act_album(body: dict) -> dict:
    paths = []
    for u in body["urls"][:10]:
        f = (ROOT / urllib.parse.unquote(u.removeprefix("/media/"))).resolve()
        if ROOT in f.parents and f.is_file():
            paths.append(f)
    return tg_album(paths, body.get("caption", ""))


def act_reset(body: dict) -> dict:
    with lock:
        g = game()
        if GAME.exists():
            GAME.rename(STATE / f"game-{int(time.time())}.json")
        fresh = {"scores": {}, "names": g.get("names", {}), "excluded": g.get("excluded", []),
                 "current": None, "played": [], "tour": ""}
        if body.get("keep_played"):
            fresh["played"] = g["played"]
        save(GAME, fresh)
    ledger("—", 0, "new game")
    return {"ok": True}


def act_config(body: dict) -> dict:
    cfg = load(CONFIG, {})
    cfg.update({k: v for k, v in body.items() if k in ("chat_id", "title")})
    save(CONFIG, cfg)
    return {"ok": True, "config": cfg}


ACTIONS = {"play": act_play, "win": act_win, "reveal": act_reveal, "adjust": act_adjust,
           "announce": act_announce, "exclude": act_exclude, "album": act_album, "artist": act_artist, "members": lambda _: refresh_members(), "photo": act_photo, "reset": act_reset, "config": act_config}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def send_json(self, data, code=200):
        b = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            b = (ROOT / "quiz/player.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b)
        elif u.path == "/api/catalog":
            self.send_json({"sections": CATALOG, "program": load(ROOT / "quiz/program.json", {})})
        elif u.path == "/api/chat":
            f = Path.home() / ".claude/channels/telegram/chat.jsonl"
            lines = f.read_text().splitlines()[-60:] if f.exists() else []
            g = game()
            out = []
            for ln in lines:
                try:
                    r = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                r["who"] = g["names"].get(r.get("user_id", ""), r.get("name") or r.get("user"))
                out.append(r)
            self.send_json(out)
        elif u.path == "/api/state":
            g = game()
            self.send_json({**g, "board": scoreboard(g), "players": players(g), "chat": load(CONFIG, {})})
        elif u.path.startswith("/media/"):
            p = (ROOT / urllib.parse.unquote(u.path.removeprefix("/media/"))).resolve()
            if ROOT not in p.parents or not p.is_file():
                return self.send_json({"error": "not found"}, 404)
            data = p.read_bytes()
            ctype = "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else (
                "audio/wav" if p.suffix.lower() == ".wav" else "audio/mpeg")
            # Range support: without 206 responses the browser cannot seek in audio
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                size = len(data)
                if m.group(1):
                    a = int(m.group(1))
                    b = int(m.group(2)) if m.group(2) else size - 1
                else:
                    a, b = size - int(m.group(2)), size - 1
                b = min(b, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
                data = data[a:b + 1]
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        name = urllib.parse.urlparse(self.path).path.removeprefix("/api/")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self.send_json({"error": "bad json"}, 400)
        if name not in ACTIONS:
            return self.send_json({"error": "unknown"}, 404)
        try:
            self.send_json(ACTIONS[name](body))
        except KeyError as e:
            self.send_json({"error": f"missing {e}"}, 400)


if __name__ == "__main__":
    STATE.mkdir(exist_ok=True)
    print(f"Квиз: {len(CATALOG)} категорий, {len(SONGS)} песен → http://127.0.0.1:{PORT}", flush=True)
    Thread(target=artist_watch, daemon=True).start()
    Thread(target=members_watch, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
