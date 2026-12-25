"""探索中のプロンプトの原文を docs/prompts.md に書き出す。

    python scripts/dump_prompts.py [公式のリポジトリのフォルダ]
"""
import ast, sys, re
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
OFF = Path(sys.argv[1] if len(sys.argv) > 1 else '/home/user/junseokim0103/lies-we-can-see')
A = OFF / 'mineland/aria'
sys.path.insert(0, str(ROOT))
from mineland.aria import kill_memory, map_hint, room_memory, human_view

def const(rel, name):
    t = ast.parse((A / rel).read_text())
    for n in t.body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) == name:
            return n.value.value
    raise KeyError(name)

def src_lines(rel, start_pat, end_pat):
    lines = (A / rel).read_text().split('\n')
    i = next(k for k, l in enumerate(lines) if re.search(start_pat, l))
    j = next(k for k in range(i + 1, len(lines)) if re.search(end_pat, lines[k]))
    return '\n'.join(lines[i:j + 1])

out = []
def h(s): out.append(f'\n{s}\n')
def p(s): out.append(s + '\n')
def block(text, lang=''):
    fence = '````' if '```' in text else '```'
    out.append(f'{fence}{lang}\n{text.rstrip()}\n{fence}\n')

p('# 探索中に LLM へ送っているプロンプト（原文）')
p('')
p('公式（lies-we-can-see）のコードから文字列をそのまま抜き出したもの。`{...}` は実行時に埋まる部分。')
p('条件 parity（本筋）で私たちが足す・書き換える部分は「parity で足すもの」に、実際の出力の例で載せる。')
p('会議中の発言・投票は会議サーバー（brain/）が別に考えるので、ここには入れていない。')
p('')
p('実行時のオプション：`--planning-mode reactive --planning-policy llm --prompt-style minimal --module-policy vlm --state-mode privileged --memory-mode semantic`。')
p('画像は送っていない（llm_calls.jsonl の images=0）ので、VLM 用のプロンプトも文字だけで送られる。')

h('## 1. 今やることを決める（reactive_planner）')
p('`mineland/aria/planner/reactive_planner.py`。1 試合で 8 人合わせて約 160 回。')
h('### システム（インポスター）')
block(const('planner/reactive_planner.py', '_SYSTEM_PROMPT_IMPOSTER'))
h('### システム（クルー）')
block(const('planner/reactive_planner.py', '_SYSTEM_PROMPT_CREWMATE'))
h('### `{map_layout}` に入るもの')
block(const('planner/reactive_planner.py', '_MAP_LAYOUT'))
h('### `{style_guidance}` に入るもの（--prompt-style minimal）')
block(const('planner/reactive_planner.py', '_MINIMAL_GUIDANCE'))
h('### ユーザー側（組み立て方）')
block(src_lines('planner/reactive_planner.py', r'alive_line = self\._alive_targets_line', r'human_text \+= "\\n\\nDecide now\."'), 'python')
p('`{state_context}` は 2 の「状況の説明」、`{memory_context}` は semantic memory の要約、`alive_line` は次の形。')
block(src_lines('planner/reactive_planner.py', r'def _alive_targets_line', r'return "Alive non-self players \(pick'), 'python')

h('## 2. 状況の説明（state_context）')
p('`mineland/aria/state/base.py` と `state/privileged.py`。reactive_planner・move・mission・codegen など、ほぼ全部のモジュールに入る。')
block(src_lines('state/base.py', r'def _common_world_lines', r'^        return lines'), 'python')
h('### 公式の「Alive players:」（privileged）')
block(src_lines('state/privileged.py', r'def summarize_for_context', r'return "\\n"\.join\(lines\)'), 'python')
h('### 直近のチャットと過去の会議')
block(src_lines('state/base.py', r'def _chat_context_lines', r'^        return lines'), 'python')

h('## 3. parity で足すもの・書き換えるもの（実際の出力の例）')
h('### 3-1. Alive players の書き換え（② human_view）')
p('公式は全員の最後の座標を期限なしで並べる。それを人の記憶に寄せて、次の 4 通りに書き直す（例）。')
ex = [
    '  Martin: (117.0, 65.0, 115.1) [Lower Engine]  (in sight now, dist=3)',
    '  Steve: last seen 240t ago at (107.2, 65.0, 123.8) [Reactor]  (may have moved)',
    '  Jason: last seen 3100t ago in Storage  (current position unknown)',
    '  Ethan: last seen 900t ago in Medbay  (you are at that spot and do not see Ethan: not there anymore, current position unknown)',
    '  Michael: never seen',
]
block('Alive players:\n' + '\n'.join(ex))
p('書き方は `mineland/aria/human_view.py` の `player_line()`。')
h('### 3-2. タスクの進み具合（② インポスターには大まかな段階だけ）')
block('Crew mission progress: mid stage\n（late のときは次の行も）\nWarning: crew is close to winning.')
h('### 3-3. 地図（② map_hint。reactive_planner と move に足す）')
block(map_hint.map_text((118, 65, 112)))
h('### 3-4. 最近いた部屋（② room_memory。reactive_planner と move に足す）')
m = room_memory.RoomMemory()
for t, pos in [(0, (107, 65, 124)), (200, (104, 65, 114)), (600, (118, 65, 114)), (900, (118, 65, 112))]:
    m.update(t, pos, 0)
block(m.text())
h('### 3-4b. 自分のしたキル（② kill_memory。インポスターだけ。計画・移動・タスク・通報・振り返りに足す）')
block(kill_memory.kills_text([{'kind': 'kill', 'tick': 1000, 'data': {'victim': 'Steve', 'place': 'Weapons'}}], 2900, 'Noah'))
h('### 3-5. 移動の JS を書かせるときに足す指示（② human_view。codegen の plan に足す）')
block(human_view.CODEGEN_RULE + '\nSteve was last seen 240 ticks ago at (107.2, 65.0, 123.8) [Reactor]: go to GoalNear(107.2, 65.0, 123.8, 2).')

h('## 4. どこへ行くか（move_module）')
p('`mineland/aria/modules/move_module.py`。システムは `prompt_template/minimal/explore_<役職>.txt` に personal message を足したもの。')
for role in ('imposter', 'crewmate'):
    h(f'### システム（{role}）')
    block((A / f'prompt_template/minimal/explore_{role}.txt').read_text())
h('### 組み立て方')
block(src_lines('modules/move_module.py', r'state_ctx = state_builder\.summarize_for_context\("move"\)', r'human_content = f"Context'), 'python')
p('返事の `target_player`（人の名前か wander）が決まると、`Navigate toward \'<target>\' safely. <理由>` を 6 の codegen に渡して JS を書かせる。')

h('## 5. どのタスクに行くか（mission_module）')
block(src_lines('modules/mission_module.py', r'state_ctx = state_builder\.summarize_for_context\("mission"\)', r'human_text = f"'), 'python')

h('## 6. JS を書く（codegen）')
p('`mineland/aria/action/codegen.py`。')
block(const('action/codegen.py', '_SYSTEM_PROMPT'))
h('### インポスターのときに足すもの')
block(const('action/codegen.py', '_IMPOSTER_NARRATION_ADDENDUM'))

h('## 7. 見張り（surveillance_module）')
p('動きが終わるたびに、周りを見回して判断する（1 試合で約 180 回）。画像なしのときは TEXT、ありのときは VLM の方。')
for nm in ('_TEXT_SCAN_CREWMATE', '_TEXT_SCAN_IMPOSTER', '_VLM_SCAN_CREWMATE', '_VLM_SCAN_IMPOSTER'):
    h(f'### {nm}')
    block(const('modules/surveillance_module.py', nm))

h('## 8. 通報（report_module）')
for nm in ('_VLM_SYSTEM_CREWMATE', '_VLM_SYSTEM_IMPOSTER'):
    h(f'### {nm}')
    block(const('modules/report_module.py', nm))

h('## 9. 緊急会議を呼ぶか（emergency_module）')
for nm in ('_VLM_SYSTEM_CREWMATE', '_VLM_SYSTEM_IMPOSTER'):
    h(f'### {nm}')
    block(const('modules/emergency_module.py', nm))

h('## 10. キル（kill_module、インポスターだけ）')
for nm in ('_VLM_SCAN_BEHIND', '_VLM_SCAN_FORWARD', '_TEXT_KILL_PROMPT'):
    h(f'### {nm}')
    block(const('modules/kill_module.py', nm))

h('## 11. 記憶の更新（semantic_memory）')
block(const('memory/semantic_memory.py', '_BELIEF_PROMPT'))

h('## 12. 会議の前後のふり返り（meeting_reflector）')
for nm in ('_SYSTEM_PROMPT_MEETING_START', '_SYSTEM_PROMPT_MEETING_END'):
    h(f'### {nm}')
    block(const('reflection/meeting_reflector.py', nm))

h('## 13. personal message（move・mission のシステムの最後に `[PERSONAL_MESSAGE]:` として足す）')
p('試合ごとのくじで、役職に合わせて名前・相方・色・タスクを差し替える（`mineland/aria/roles.py`）。下は公式の元の文面。')
d = OFF / 'scripts/personal_messages/amongus_2_imposter_6_crewmates'
for nm in ('James', 'Steve'):
    h(f'### {nm}.txt（{"インポスター" if nm == "James" else "クルー"}）')
    block((d / f'{nm}.txt').read_text())

(ROOT / 'docs/prompts.md').write_text(''.join(out), encoding='utf-8')
print('ok', len(''.join(out)))
