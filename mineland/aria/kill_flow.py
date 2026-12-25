"""キルの流れ：尾行の後に探索へ変えない（--official-kill-flow で公式のまま）。

公式の Aria は、KillModule の結果が vlm_stalk（尾行）・vlm_deferred（目撃者がいてやめた）・
kill_defer_far_target（遠すぎ）のどれかだと、次の1回は planner が kill を選んでも explore に変える
（aria_agent の _vlm_kill_deferred）。尾行で相手に近づいた直後に探索で別の方向へ歩き、その次の kill で
また戻ってくるので、CT が明けた後に同じ場所を往復していた。

ここでは、尾行の結果の名前を vlm_stalk_continue に変えて、探索への切り替えの対象から外す。
次も kill を選べば、そのまま近づいて VLM の確認（後ろ → 前）に入れる。
目撃者がいてやめた・遠すぎたときは、公式どおり探索に変える。
--human-view で、相手が「最後に見た場所に来たのにいない」「位置がわからない」とき（human_view.memory_of）は、
同じ場所への尾行が空回りしないよう、公式どおり探索に変える。
"""

from __future__ import annotations

from typing import Any, List, Sequence

CONTINUE = "vlm_stalk_continue"


def _target_lost(agent: Any, target: Any) -> bool:
    if not target:
        return False
    try:
        from mineland.aria import human_view
    except Exception:
        return False
    sb = getattr(agent, "state_builder", None)
    if sb is None or getattr(getattr(sb, "summarize_for_context", None), "_human_view", False) is False:
        return False   # --human-view が入っていない
    return human_view.memory_of(sb, target)["kind"] in ("gone", "old", "never")


def _wrap(agent: Any) -> None:
    km = agent.kill_module
    if getattr(km.run, "_kill_flow", False):
        return
    orig = km.run
    name = getattr(agent, "bot_name", "?")

    def run(*args, **kwargs):
        res = orig(*args, **kwargs)
        try:
            meta = (res or {}).get("metadata")
            if isinstance(meta, dict) and meta.get("action") == "vlm_stalk":
                target = meta.get("target") or getattr(km, "_current_target", None)
                if _target_lost(agent, target):
                    print(f"[KillFlow] {name}: {target} を見失っているので、次は探索に変える（公式どおり）")
                else:
                    meta["action"] = CONTINUE
                    print(f"[KillFlow] {name}: {target or '相手'} への尾行を続ける（次も kill を選べば探索に変えない）")
        except Exception:
            pass
        return res

    run._kill_flow = True  # type: ignore[attr-defined]
    km.run = run


def install(agents: Sequence[Any]) -> List[str]:
    done = []
    for a in agents:
        if getattr(a, "role", None) == "imposter" and getattr(a, "kill_module", None) is not None:
            _wrap(a)
            done.append(getattr(a, "bot_name", "?"))
    return done
