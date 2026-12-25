"""Aria の会議・投票を、会議サーバー（brain/meeting_server.py）に任せる。

Aria の meeting_module と vote_module を、会議サーバーに問い合わせる版に差し替える。
探索（プランナー・キル・タスクなど）は Aria のまま。会議のエージェントは、記録係が書いた自分のフォルダ
（history/agents/<名前>/）を読んで発言する。

組み込み（公式の試合スクリプトで、RecordingEnv を作ったあとに）:

    from mineland.aria.brain_meeting import install_brain
    bridge = install_brain(agents[:active_agents], url="http://127.0.0.1:8765",
                           run_id=os.path.basename(log_base_dir.rstrip("/")),
                           history_root=history_dir, recording_env=mland)

- モデルは、各エージェントの Aria の会議用・投票用の LLM（ChatOpenAI）から、モデル名・呼び出し先・温度などを
  取り出して、そのまま会議サーバーに渡す（探索と会議で同じモデルになる）
- 会議サーバーにつながらない・時間内に答えない・サーバーの中のエラー（API キーがないなど）で発言や票が
  決まらなかったときは、そのターンだけ Aria の元のモジュールで発言・投票する（試合は止めない）
- API キーは渡さない。会議サーバーは自分で .env を読む（scripts/.env があれば自動で読む）
- 公式スクリプトが直接読み書きする属性（meeting_module._speech_count、vote_module._has_voted /
  _last_vote_target）は、差し替えた版も同じ名前で持つ
- 投票の結果は、RecordingEnv から受け取って会議サーバーの会議の記録に書き足す
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable, Optional

MAX_TURNS_PER_MEETING = 5    # 公式の MeetingModule と同じ
CHAT_MAX_CHARS = 250         # Minecraft のチャットは1回 256 文字まで。長い発言は数回に分けて流す
CHAT_HARD_MAX = 600          # これを超える極端に長い発言だけ切る（会議サーバーの SPEECH_HARD_MAX と同じ値）
_CHAT_RE = re.compile(r"^<([A-Za-z0-9_]+)>\s*(.*)$")
_ROLE_JA = {"crewmate": "クルー", "imposter": "インポスター"}


def _log(msg: str) -> None:
    print(f"[Brain] {msg}")


class _Adapter:
    """公式の AmongUsEnvAdapter の JS を作る関数（テストでは差し替える）"""

    @staticmethod
    def build_chat_js(text: str) -> str:
        from mineland.aria.env_adapter import AmongUsEnvAdapter
        return AmongUsEnvAdapter.build_chat_js(text)

    @staticmethod
    def build_vote_js(target: str, player_id_map: dict) -> str:
        from mineland.aria.env_adapter import AmongUsEnvAdapter
        return AmongUsEnvAdapter.build_vote_js(target, player_id_map)


# ──────────────────────────────────────────────
# 会議サーバーとのやりとり
# ──────────────────────────────────────────────
class BrainClient:
    def __init__(self, url: str, run_id: str, timeout_speak: float = 90.0, timeout_vote: float = 90.0):
        self.url = url.rstrip("/")
        self.run_id = run_id
        self.timeout_speak = timeout_speak
        self.timeout_vote = timeout_vote

    def _post(self, path: str, payload: dict, timeout: float) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.loads(res.read().decode("utf-8"))

    def health(self, timeout: float = 3.0) -> bool:
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=timeout) as res:
                return bool(json.loads(res.read().decode("utf-8")).get("ok"))
        except Exception:
            return False

    def start(self, history_root: str, players: list[dict], model: Optional[dict], options: Optional[dict]) -> dict:
        payload = {"run_id": self.run_id, "history_root": history_root, "players": players}
        if model:
            payload["model"] = model
        if options:
            payload["options"] = options
        return self._post("/game/start", payload, 30.0)

    def speak(self, state: dict) -> dict:
        return self._post("/meeting/speak", dict(state, run_id=self.run_id), self.timeout_speak)

    def vote(self, state: dict) -> dict:
        return self._post("/meeting/vote", dict(state, run_id=self.run_id), self.timeout_vote)

    def floor(self, state: dict) -> dict:
        """挙手制：会議サーバーが全員の話したい度を聞いて話す人を選び、その人の発言を返す（話したい度を聞く分だけ長く待つ）"""
        return self._post("/meeting/floor", dict(state, run_id=self.run_id, agent=""), self.timeout_speak + 60.0)

    def free(self, state: dict, timeout: float = 15.0) -> dict:
        """自由発言：毎 step 呼ぶ（すぐ返る）。できあがった発言（messages）と、議論が終わったか（done）"""
        return self._post("/meeting/free", dict(state, run_id=self.run_id, agent=""), timeout)

    def result(self, text: str, meeting: Optional[int] = None) -> dict:
        return self._post("/meeting/result", {"run_id": self.run_id, "meeting": meeting, "text": text}, 10.0)


def model_spec_from(module: Any) -> Optional[dict]:
    """Aria のモジュールの LLM（module._chain.first。ChatOpenAI）から、会議サーバーに渡すモデルの設定を取り出す。
    response_format・max_tokens は渡さない（会議サーバーはツールを呼ぶので、JSON 固定や短い上限は合わない）"""
    llm = getattr(getattr(module, "_chain", None), "first", None)
    name = getattr(llm, "model_name", None) or getattr(llm, "model", None)
    if not name:
        return None
    spec = {"provider": "openai", "name": name,
            "base_url": getattr(llm, "openai_api_base", None),
            "temperature": getattr(llm, "temperature", None),
            "effort": getattr(llm, "reasoning_effort", None),
            "extra_body": getattr(llm, "extra_body", None)}
    return {k: v for k, v in spec.items() if v is not None}


def chat_from(state_builder: Any, players: Optional[Iterable[str]] = None) -> list[dict]:
    """state_builder.meeting_log（この会議のチャット。"<名前> 発言" の形）から、プレイヤーの発言だけを取り出す。

    - players を渡したら、その名前の発言だけを残す（"<Server>" などのサーバーの文を除く）
    - チャットの知らせが2重に届いて、同じ人の同じ発言がすぐ続いたら1つにする
    - 長い発言を数回に分けて流した分（同じ人の発言が続いたもの）は1つにつなぐ
    """
    keep = set(players) if players else None
    out: list[dict] = []
    last = None
    for line in list(getattr(state_builder, "meeting_log", []) or []):
        m = _CHAT_RE.match(str(line).strip())
        if not m or not m.group(2).strip():
            continue
        who, msg = m.group(1), " ".join(m.group(2).split())
        if keep is not None and who not in keep:
            continue
        if (who, msg) == last:
            continue  # 同じ知らせが2重に届いた
        last = (who, msg)
        if out and out[-1]["speaker"] == who:
            out[-1]["message"] += msg
        else:
            out.append({"speaker": who, "message": msg})
    return out


def clean_chat(text: str) -> str:
    """チャットに流せる形にする（改行・バックスラッシュを除く）。極端に長いときだけ CHAT_HARD_MAX で切る"""
    text = " ".join(str(text or "").replace("\\", " ").split())
    return text if len(text) <= CHAT_HARD_MAX else text[:CHAT_HARD_MAX - 1] + "…"


def split_chat(text: str, size: int = CHAT_MAX_CHARS) -> list[str]:
    """1回のチャットに収まるように分ける。なるべく文の終わり（。！？ など）か空白で区切る"""
    parts = []
    while len(text) > size:
        head = text[:size]
        cut = max(head.rfind(c) for c in "。！？!?．") + 1
        if cut <= size // 3:
            cut = head.rfind(" ") + 1
        if cut <= size // 3:
            cut = size
        parts.append(text[:cut])
        text = text[cut:]
    if text:
        parts.append(text)
    return parts


def chat_js(adapter: Any, text: str) -> str:
    """発言をチャットに流す JS。1回に収まれば公式と同じ形、長ければ少し間をあけて数回に分けて流す"""
    parts = split_chat(text)
    if len(parts) <= 1:
        return adapter.build_chat_js(text)
    body = "\n  await bot.waitForTicks(10);\n".join(
        "  bot.chat('" + p.replace("'", "\\'") + "');" for p in parts)
    return f"async function talkInMeeting(bot) {{\n{body}\n}}\nawait talkInMeeting(bot);"


# ──────────────────────────────────────────────
# 差し替えるモジュール
# ──────────────────────────────────────────────
class BrainMeetingModule:
    """Aria の MeetingModule の代わり。発言は会議サーバーに決めさせる"""

    def __init__(self, original: Any, bridge: "BrainBridge"):
        self.original = original
        self.bridge = bridge
        self.bot_name = original.bot_name
        self.role = getattr(original, "role", None)
        self.model = model_spec_from(original)
        self._speech_count = 0         # 公式スクリプトが会議の終わりに 0 に戻す
        self._last_meeting_count = 0

    def run(self, state_builder: Any, memory: Any, verbose: bool = False) -> Optional[dict]:
        if not getattr(state_builder, "can_talk", False):
            return None
        cur = getattr(state_builder, "_meeting_count", 0)
        if cur != self._last_meeting_count:
            self._speech_count = 0
            self._last_meeting_count = cur
        r = self.bridge.prefetched.pop(self.bot_name, None)  # 挙手制：会議サーバーがもう発言を作ってある
        if r is None and self._speech_count >= MAX_TURNS_PER_MEETING:
            return None
        st = self.bridge.state_for(self.bot_name, state_builder, model=self.model)
        try:
            if r is None:
                r = self.bridge.client.speak(st)
        except Exception as e:  # noqa: BLE001  つながらない・時間切れ → このターンだけ Aria の元のモジュール
            _log(f"{self.bot_name}: 会議サーバーに聞けなかったので、Aria の会議モジュールで発言する（{type(e).__name__}: {e}）")
            self.bridge.fell_back("speak")
            res = self.original.run(state_builder, memory, verbose)
            self._speech_count = getattr(self.original, "_speech_count", self._speech_count + 1)
            return res
        text = clean_chat(r.get("message", ""))
        if r.get("error") and not text:
            # 会議サーバーの中でエラー（API キーがない・モデル名の誤りなど）→ このターンだけ Aria の元のモジュール
            _log(f"{self.bot_name}: 会議サーバーのエラーなので、Aria の会議モジュールで発言する（{r['error']}）")
            self.bridge.fell_back("speak")
            res = self.original.run(state_builder, memory, verbose)
            self._speech_count = getattr(self.original, "_speech_count", self._speech_count + 1)
            return res
        if r.get("error"):
            _log(f"{self.bot_name}: 会議サーバーのエラー（{r['error']}）")
        self._speech_count += 1
        if hasattr(state_builder, "speech_counts"):
            state_builder.speech_counts[self.bot_name] = self._speech_count
        _log(f"{self.bot_name}: {text or '（発言なし）'}（{r.get('elapsed_sec')} 秒、LLM {r.get('calls')} 回）")
        if not text:
            return None
        state_builder.chat_log.append(f"{self.bot_name}: {text}")
        memory.add_module_entry("meeting", {
            "tick": state_builder.get_tick(), "said": text, "blamed": "none", "source": "brain",
            "summary": f'said:"{text[:60]}" (brain)',
        })
        return {"code": chat_js(self.bridge.adapter, text), "metadata": {"said": text, "brain": True}}


class BrainVoteModule:
    """Aria の VoteModule の代わり。票は会議サーバーに決めさせる"""

    def __init__(self, original: Any, bridge: "BrainBridge"):
        self.original = original
        self.bridge = bridge
        self.bot_name = original.bot_name
        self.role = getattr(original, "role", None)
        self.player_id_map = getattr(original, "player_id_map", {}) or {}
        self.model = model_spec_from(original)
        self._has_voted = False            # 公式スクリプトが読み書きする
        self._last_vote_target: Optional[str] = None
        self._last_meeting_count = 0

    def run(self, game_state: Any, state_builder: Any, memory: Any, verbose: bool = False) -> Optional[dict]:
        cur = getattr(state_builder, "_meeting_count", 0)
        if cur != self._last_meeting_count:
            self._has_voted = False
            self._last_vote_target = None
            self._last_meeting_count = cur
        if self._has_voted:
            return None
        votable = list(getattr(game_state, "alive_votable_players", None) or []) or state_builder.alive_player_names()
        alive = sorted(set(votable) | {self.bot_name})
        st = self.bridge.state_for(self.bot_name, state_builder, model=self.model, alive=alive)
        try:
            r = self.bridge.client.vote(st)
        except Exception as e:  # noqa: BLE001
            _log(f"{self.bot_name}: 会議サーバーに聞けなかったので、Aria の投票モジュールで投票する（{type(e).__name__}: {e}）")
            self.bridge.fell_back("vote")
            res = self.original.run(game_state, state_builder, memory, verbose)
            self._has_voted = getattr(self.original, "_has_voted", True)
            self._last_vote_target = getattr(self.original, "_last_vote_target", None)
            return res
        if r.get("error") and not r.get("reason"):
            # 投票しないまま終わった（会議サーバーの中でエラーなど）→ Aria の元のモジュールで投票する
            _log(f"{self.bot_name}: 会議サーバーで票が決まらなかったので、Aria の投票モジュールで投票する（{r['error']}）")
            self.bridge.fell_back("vote")
            res = self.original.run(game_state, state_builder, memory, verbose)
            self._has_voted = getattr(self.original, "_has_voted", True)
            self._last_vote_target = getattr(self.original, "_last_vote_target", None)
            return res
        target = r.get("vote") or "skip"
        if target != "skip" and target not in alive:
            target = "skip"
        memory.add_module_entry("vote", {
            "tick": state_builder.get_tick(), "voted_for": target, "reasoning": r.get("reason", ""),
            "source": "brain", "summary": f"voted→{target} (brain)",
        })
        self._has_voted = True
        self._last_vote_target = target
        _log(f"{self.bot_name}: VOTE → {target}（{r.get('elapsed_sec')} 秒）")
        return {"code": self.bridge.adapter.build_vote_js(target, self.player_id_map),
                "metadata": {"voted_for": target, "brain": True}}


# ──────────────────────────────────────────────
# まとめ役
# ──────────────────────────────────────────────
class BrainBridge:
    def __init__(self, client: BrainClient, adapter: Any = _Adapter, players: Optional[Iterable[str]] = None):
        self.client = client
        self.adapter = adapter
        self.players = list(players or [])  # 会議の記録に残すのは、この名前の発言だけ
        self.prefetched: dict[str, dict] = {}  # 挙手制：会議サーバーが選んだ話し手 → その発言（BrainMeetingModule が使う）
        self.ejected: dict[str, str] = {}   # 追放された人 → 役職
        self.fallbacks = 0
        # Aria に戻った回数の内訳（試合の result.json の brain に残す。speak・vote は Aria の会議モジュールが発言・投票した回数、
        # floor は挙手制・自由発言をやめて決まった順番に戻した回数。順番に戻しても発言は会議サーバーが作る）
        self.fallback_kinds: dict[str, int] = {"speak": 0, "vote": 0, "floor": 0}
        # 自由発言の発言を流すときに呼ぶ（meeting_log がつなぐ）。自由発言は会議モジュールを通らないので、
        # これがないと試合側の会議の記録（system/meetings.md）に発言が残らなかった（game6・game8）
        self.on_speech: Optional[Callable[[str, str], None]] = None

    def fell_back(self, kind: str) -> None:
        self.fallbacks += 1
        self.fallback_kinds[kind] = self.fallback_kinds.get(kind, 0) + 1

    def state_for(self, name: str, state_builder: Any, model: Optional[dict] = None,
                  alive: Optional[list[str]] = None) -> dict:
        dead = [p for p in (state_builder.get_dead_player_names() or []) if p not in self.ejected]
        if alive is None:
            alive = sorted(set(state_builder.alive_player_names()) | {name})
        st = {
            "agent": name,
            "meeting": getattr(state_builder, "_meeting_count", 0) or None,
            "tick": state_builder.get_tick(),
            "alive": [p for p in alive if p not in self.ejected],
            "dead": dead,
            "ejected": dict(self.ejected),
            "reporter": getattr(state_builder, "current_meeting_reporter", None),
            "body": getattr(state_builder, "current_meeting_victim", None),
            "chat": chat_from(state_builder, self.players or None),
        }
        if model:
            st["model"] = model
        return st

    def floor_next(self, state_builder: Any, requester: str) -> Optional[dict]:
        """挙手制の次の発言を会議サーバーに聞く。{"done", "speaker", "message", "nominated", ...}。
        聞けなかったら None（試合側は、この会議を今までの順番どおりの形に戻す）"""
        st = self.state_for(requester, state_builder)
        try:
            r = self.client.floor(st)
        except Exception as e:  # noqa: BLE001
            _log(f"挙手制の次の発言を会議サーバーに聞けなかった（{type(e).__name__}: {e}）。この会議は順番どおりに話す")
            self.fell_back("floor")
            return None
        if r.get("done"):
            _log(f"挙手制：議論を終える（{r.get('reason')}）")
            return r
        if r.get("speaker") not in self.players:
            _log(f"挙手制：会議サーバーが知らない話し手を返した（{r.get('speaker')}）。この会議は順番どおりに話す")
            return None
        self.prefetched[r["speaker"]] = r
        bids = r.get("bids") or {}
        if bids:
            _log("挙手：" + "、".join(f"{n} {b.get('want')}" for n, b in bids.items()) + f" → {r['speaker']}")
        if r.get("nominated"):
            _log(f"{r['speaker']} → {r['nominated']} を指名")
        return r

    def free_poll(self, state_builder: Any, requester: str) -> Optional[dict]:
        """自由発言：今のチャットと tick を送り、流す発言を受け取る。聞けなかったら None
        （試合側は、この会議を決まった順番の形に戻す）"""
        st = self.state_for(requester, state_builder)
        try:
            r = self.client.free(st)
        except Exception as e:  # noqa: BLE001
            _log(f"自由発言を会議サーバーに聞けなかった（{type(e).__name__}: {e}）。この会議は順番どおりに話す")
            self.fell_back("floor")
            return None
        msgs = [m for m in (r.get("messages") or []) if m.get("speaker") in self.players and m.get("message")]
        for m in msgs:
            _log(f"{m['speaker']}: {m['message']}")
        r["messages"] = msgs
        if r.get("done"):
            _log(f"自由発言：議論を終える（{r.get('reason')}）")
        return r

    def qa_poll(self, state_builder: Any, requester: str) -> Optional[dict]:
        """質疑型：次の発言を 1 つ作ってもらい、自由発言（free_poll）と同じ形で返す。聞けなかったら None。
        会議モジュールを通さないのは、答えた分も 1 回と数えられ、総括の前に「全員が話し終えた」とみなされるのを防ぐため"""
        st = self.state_for(requester, state_builder)
        try:
            r = self.client.floor(st)
        except Exception as e:  # noqa: BLE001
            _log(f"質疑型の次の発言を会議サーバーに聞けなかった（{type(e).__name__}: {e}）。この会議は順番どおりに話す")
            self.fell_back("floor")
            return None
        who, text = r.get("speaker"), r.get("message")
        if r.get("done"):
            _log(f"質疑型：議論を終える（{r.get('reason')}）")
        elif who in self.players and text:
            _log(f"{who}（{r.get('reason')}）: {text}")
        return {"messages": [{"speaker": who, "message": text}] if who in self.players and text else [],
                "done": bool(r.get("done")), "reason": r.get("reason", "")}

    def free_speech_code(self, agent: Any, text: str) -> str:
        """自由発言：会議サーバーが作った発言を、その人のボットにチャットさせる JS。本人の記録にも残す
        （BrainMeetingModule が発言したときと同じ）"""
        text = clean_chat(text)
        if self.on_speech is not None:
            try:
                self.on_speech(agent.bot_name, text)
            except Exception as e:  # noqa: BLE001  記録の失敗で会議を止めない
                _log(f"自由発言の記録に失敗した（{type(e).__name__}: {e}）")
        sb = getattr(agent, "state_builder", None)
        if sb is not None and hasattr(sb, "chat_log"):
            sb.chat_log.append(f"{agent.bot_name}: {text}")
        mem = getattr(agent, "memory", None)
        if mem is not None and hasattr(mem, "add_module_entry"):
            try:
                tick = sb.get_tick() if sb is not None else 0
            except Exception:  # noqa: BLE001
                tick = 0
            mem.add_module_entry("meeting", {"tick": tick, "said": text, "blamed": "none", "source": "brain",
                                             "summary": f'said:"{text[:60]}" (brain, free)'})
        return chat_js(self.adapter, text)

    def on_vote(self, v: dict) -> None:
        """RecordingEnv から投票の結果を受け取り、会議サーバーの会議の記録に書き足す"""
        if v.get("skipped") or not v.get("ejected"):
            text = "誰も追放されなかった"
        else:
            self.ejected[v["ejected"]] = v.get("role") or ""
            text = f"{v['ejected']} が追放された（{_ROLE_JA.get((v.get('role') or '').lower(), '役職不明')}だった）"
        try:
            self.client.result(text)
        except Exception as e:  # noqa: BLE001
            _log(f"投票の結果を会議サーバーに送れなかった（{type(e).__name__}: {e}）")


def install_brain(agents: list, url: str, run_id: str, history_root: str, recording_env: Any = None,
                  options: Optional[dict] = None, timeout_speak: float = 90.0, timeout_vote: float = 90.0,
                  adapter: Any = _Adapter, humans: Optional[list] = None) -> Optional[BrainBridge]:
    """agents の会議・投票を会議サーバーに任せる。サーバーにつながらなければ何もしない（Aria のまま）。
    humans（[{"name", "role"}]）は人間のプレイヤー（--human-name）。会議サーバーはプレイヤーとして数え、
    チャットの発言は記録に入れるが、代わりに話したり投票したりはしない（options.humans）"""
    client = BrainClient(url, run_id, timeout_speak, timeout_vote)
    if not client.health():
        _log(f"会議サーバー（{url}）につながらないので、会議は Aria のまま行う")
        return None
    players = [{"name": a.bot_name, "role": a.role} for a in agents]
    humans = [dict(h) for h in (humans or [])]
    if humans:
        players += humans
        options = dict(options or {}, humans=[h["name"] for h in humans])
    model = model_spec_from(getattr(agents[0], "meeting_module", None)) if agents else None
    client.start(history_root, players, model, options)
    bridge = BrainBridge(client, adapter, players=[p["name"] for p in players])
    for a in agents:
        a.meeting_module = BrainMeetingModule(a.meeting_module, bridge)
        a.vote_module = BrainVoteModule(a.vote_module, bridge)
    if recording_env is not None and hasattr(recording_env, "add_vote_listener"):
        recording_env.add_vote_listener(bridge.on_vote)
    _log(f"会議を会議サーバー（{url}、run_id={run_id}、モデル {model.get('name') if model else '指定なし'}）に任せる")
    return bridge
