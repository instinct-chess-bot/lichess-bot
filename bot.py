#!/usr/bin/env python3
"""Lichess BOT account driver backed by Stockfish (UCI).

Plays only on the BOT account in the token file. Standard chess only.
Survives stream drops: every game stream and the event stream reconnect.
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = "https://lichess.org"
UA = "instinct-chess-bot/1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
_tok = os.environ.get("LICHESS_TOKEN")
if _tok:
    TOKEN = _tok.strip()
else:
    TOKEN = open(os.environ.get("LICHESS_TOKEN_FILE", "/workspace/lichess-token")).read().strip()
CFG = json.load(open(os.path.join(HERE, "config.json")))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(os.path.join(HERE, "bot.log")), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("bot")


class GameOver(Exception):
    pass


def api(method, path, data=None, timeout=30):
    req = urllib.request.Request(BASE + path, method=method, data=data)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("User-Agent", UA)
    if data is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
    return body


def stream(path, timeout=None):
    req = urllib.request.Request(BASE + path)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/x-ndjson")
    return urllib.request.urlopen(req, timeout=timeout)


SF_URL = "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-linux-x86-64-universal.tar.gz"


def ensure_engine(path):
    """Download Stockfish on first run so the bot bootstraps on any Python host."""
    if os.path.exists(path):
        return path
    import io
    import tarfile
    import urllib.request

    log.info("stockfish missing at %s, downloading", path)
    data = urllib.request.urlopen(SF_URL, timeout=600).read()
    tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    for m in tf.getmembers():
        if m.isfile() and m.name.endswith("stockfish-linux-x86-64-universal"):
            fh = tf.extractfile(m)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "wb") as out:
                out.write(fh.read())
            os.chmod(path, 0o755)
            log.info("stockfish ready at %s (%d bytes)", path, os.path.getsize(path))
            return path
    raise RuntimeError("stockfish binary not found in archive")


class Engine:
    """One Stockfish process. Not shared between threads."""

    def __init__(self, path, skill, threads, hash_mb):
        if not os.path.isabs(path):
            path = os.path.join(HERE, path)
        path = ensure_engine(path)
        self.p = subprocess.Popen(
            [path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )
        self.send("uci")
        self.wait_for("uciok")
        self.send("setoption name Threads value %d" % threads)
        self.send("setoption name Hash value %d" % hash_mb)
        self.send("setoption name Skill Level value %d" % skill)
        self.send("setoption name UCI_LimitStrength value false")
        self.sync()
        self.skill = skill

    def send(self, s):
        self.p.stdin.write(s + "\n")
        self.p.stdin.flush()

    def wait_for(self, prefix):
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("engine died")
            if line.startswith(prefix):
                return line.strip()

    def sync(self):
        self.send("isready")
        self.wait_for("readyok")

    def bestmove(self, initial_fen, moves, movetime):
        if initial_fen and initial_fen != "startpos":
            cmd = "position fen " + initial_fen
        else:
            cmd = "position startpos"
        if moves:
            cmd += " moves " + " ".join(moves)
        self.send(cmd)
        self.send("go movetime %d" % movetime)
        best = None
        depth = None
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("engine died mid-search")
            if line.startswith("info") and " depth " in line:
                try:
                    depth = int(line.split(" depth ")[1].split()[0])
                except Exception:
                    pass
            if line.startswith("bestmove"):
                parts = line.split()
                best = parts[1] if len(parts) > 1 else None
                break
        return best, depth

    def close(self):
        try:
            self.send("quit")
            self.p.wait(timeout=5)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass


class Bot:
    def __init__(self):
        self.me = json.loads(api("GET", "/api/account"))["id"]
        self.lock = threading.Lock()
        self.active = set()
        self.last_move_ply = {}
        log.info("bot id %s, engine %s skill %s movetime %sms",
                 self.me, CFG["engine"], CFG["skill_level"], CFG["movetime_ms"])

    # ---------- challenges ----------
    def on_challenge(self, ch):
        try:
            variant = ch.get("variant", {}).get("key")
            rated = ch.get("rated")
            speed = ch.get("speed")
            who = ch.get("challenger", {}).get("name")
            if ch.get("challenger", {}).get("id") == self.me:
                log.info("ignoring echo of our own outgoing challenge %s", ch["id"])
                return
            ok = variant == "standard" and (rated is False or CFG.get("accept_rated", False))
            if speed == "ultraBullet":
                ok = False
            if ok:
                api("POST", "/api/challenge/%s/accept" % ch["id"], b"")
                log.info("accepted challenge %s from %s (%s %s rated=%s)", ch["id"], who, variant, speed, rated)
            else:
                api("POST", "/api/challenge/%s/decline" % ch["id"],
                    b"reason=variant" if variant != "standard" else b"reason=casual")
                log.info("declined challenge %s from %s (variant=%s rated=%s speed=%s)", ch["id"], who, variant, rated, speed)
        except Exception as e:
            log.warning("challenge handling failed: %s", e)

    # ---------- games ----------
    def start_game(self, gid):
        with self.lock:
            if gid in self.active:
                return
            self.active.add(gid)
        t = threading.Thread(target=self.play_game, args=(gid,), daemon=True)
        t.start()

    def play_game(self, gid):
        backoff = 1
        try:
            while True:
                try:
                    self.game_stream_once(gid)
                    log.info("game %s stream ended", gid)
                    return
                except GameOver:
                    return
                except urllib.error.HTTPError as e:
                    if e.code in (404, 410):
                        log.info("game %s gone (%s)", gid, e.code)
                        return
                    log.warning("game %s stream HTTP %s, retry in %ss", gid, e.code, backoff)
                except Exception as e:
                    log.warning("game %s stream error %s, retry in %ss", gid, e, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 15)
        finally:
            with self.lock:
                self.active.discard(gid)

    def game_stream_once(self, gid):
        my_color = None
        initial_fen = "startpos"
        engine = None
        try:
            resp = stream("/api/bot/game/stream/" + gid)
            for raw in resp:
                if not raw.strip():
                    continue
                ev = json.loads(raw)
                t = ev.get("type")
                if t == "gameFull":
                    my_color = "white" if ev["white"].get("id") == self.me else "black"
                    initial_fen = ev.get("initialFen") or "startpos"
                    variant = (ev.get("variant") or {}).get("key") or ((ev.get("game") or {}).get("variant") or {}).get("key") or "standard"
                    speed = ev.get("speed") or (ev.get("game") or {}).get("speed")
                    log.info("game %s start as %s variant=%s speed=%s", gid, my_color, variant, speed)
                    if variant not in ("standard", "fromPosition"):
                        log.info("game %s non-standard variant, leaving it", gid)
                        return
                    if engine is None:
                        engine = Engine(CFG["engine"], CFG["skill_level"], CFG["threads"], CFG["hash_mb"])
                    self.on_state(gid, my_color, initial_fen, ev["state"], engine)
                elif t == "gameState":
                    if engine is None:
                        continue
                    self.on_state(gid, my_color, initial_fen, ev, engine)
                elif t == "chatLine":
                    continue
        finally:
            if engine:
                engine.close()

    def on_state(self, gid, my_color, initial_fen, state, engine):
        status = state.get("status")
        moves = state.get("moves", "").split()
        if status != "started":
            log.info("game %s status %s", gid, status)
            raise GameOver(status)
        my_turn = (len(moves) % 2 == 0) if my_color == "white" else (len(moves) % 2 == 1)
        if not my_turn:
            return
        if self.last_move_ply.get(gid) == len(moves):
            return
        wtime = state.get("wtime") or 0
        btime = state.get("btime") or 0
        left = wtime if my_color == "white" else btime
        movetime = CFG["movetime_ms"]
        if left:
            cap = max(CFG.get("min_movetime_ms", 60), int(left * CFG.get("time_fraction", 0.02)))
            movetime = min(movetime, cap)
        t0 = time.time()
        best, depth = engine.bestmove(initial_fen, moves, movetime)
        took = int((time.time() - t0) * 1000)
        if not best or best in ("(none)", "0000"):
            log.warning("game %s no move from engine", gid)
            return
        self.last_move_ply[gid] = len(moves)
        api("POST", "/api/bot/game/%s/move/%s" % (gid, best), b"")
        log.info("game %s ply %d played %s (depth %s, %dms, clock %sms)",
                 gid, len(moves) + 1, best, depth, took, left)

    # ---------- events ----------
    def event_loop(self):
        backoff = 1
        while True:
            try:
                resp = stream("/api/stream/event")
                log.info("event stream connected")
                backoff = 1
                for raw in resp:
                    if not raw.strip():
                        continue
                    ev = json.loads(raw)
                    t = ev.get("type")
                    log.info("event: %s", t)
                    if t == "challengeDeclined" or t == "challengeCanceled":
                        log.info("challenge %s %s: %s", ev.get("challenge",{}).get("id"), t, json.dumps(ev.get("challenge",{}).get("declineReason") or ev.get("reason")))
                    if t == "challenge":
                        threading.Thread(target=self.on_challenge, args=(ev["challenge"],), daemon=True).start()
                    elif t == "gameStart":
                        self.start_game(ev["game"]["id"])
                    elif t == "gameFinish":
                        log.info("game %s finished", ev["game"]["id"])
            except Exception as e:
                is429 = "429" in str(e)
                log.warning("event stream error %s, retry in %ss", e, backoff)
                if is429:
                    backoff = min(backoff * 2, 120)
                    time.sleep(backoff)
                    continue
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)

    def resume(self):
        try:
            data = json.loads(api("GET", "/api/account/playing"))
        except Exception as e:
            log.warning("could not list playing games: %s", e)
            return
        for g in data.get("nowPlaying", []):
            log.info("resuming game %s", g["gameId"])
            self.start_game(g["gameId"])

    def run(self):
        self.resume()
        self.event_loop()


def _start_health_server():
    """Tiny HTTP endpoint so container platforms see a healthy service."""
    import http.server
    import socketserver

    port = int(os.environ.get("PORT", "8080"))

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    class Server(socketserver.TCPServer):
        allow_reuse_address = True

    try:
        srv = Server(("", port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log.info("health endpoint on :%d", port)
    except Exception as e:
        log.warning("health server failed: %s", e)


if __name__ == "__main__":
    _start_health_server()
    Bot().run()
