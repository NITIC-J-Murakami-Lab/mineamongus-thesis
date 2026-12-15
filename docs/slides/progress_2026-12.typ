// MineAmongUs progress report (title + 3 content slides)
// Build: typst compile docs/slides/progress_2026-12.typ
// No packages needed. Fonts: Inter if installed, otherwise the fallbacks below.

#let dark = rgb("#14213D")
#let light = rgb("#F7F6F2")
#let panel = rgb("#ECEAE3")
#let white = rgb("#FFFFFF")
#let accent = rgb("#D9692A")
#let accent-soft = rgb("#F0A46E")
#let blue = rgb("#2F6FB0")
#let body-c = rgb("#3E4A5E")
#let muted = rgb("#6B7383")

#let sans = ("Inter", "Helvetica", "Arial", "Liberation Sans", "DejaVu Sans")

#set page(width: 960pt, height: 540pt, margin: (x: 64pt, top: 54pt, bottom: 70pt), fill: light)
#set text(font: sans, size: 14pt, fill: body-c, lang: "en")
#set par(leading: 0.55em, justify: false, spacing: 0.9em)
#set list(indent: 0pt, body-indent: 6pt, spacing: 7pt, marker: text(fill: muted)[•])

// ── parts ──────────────────────────────────────────────
#let eyebrow(t, c: accent) = text(size: 12.5pt, weight: 600, fill: c, tracking: 1.5pt, upper(t))
#let heading-t(t) = text(size: 32pt, weight: 700, fill: dark, t)
#let h3(t) = text(size: 16.5pt, weight: 600, fill: dark, t)

#let content-slide(num, kicker, title, notes: none, body) = {
  set page(footer: context [
    #set text(size: 12pt, fill: muted)
    MineAmongUs · progress report #h(1fr) #num / 3
  ], footer-descent: 40%)
  pagebreak(weak: true)
  eyebrow(kicker)
  v(4pt)
  heading-t(title)
  v(18pt)
  body
}

#let card(fill: white, stroke: none, inset: 16pt, body) = block(
  width: 100%, fill: fill, stroke: stroke, inset: inset, breakable: false, body)

#let stat(num, label, hl: false) = stack(spacing: 4pt,
  text(size: 27pt, weight: 700, fill: if hl { accent } else { dark }, num),
  text(size: 12pt, fill: body-c, label))

// ── title ──────────────────────────────────────────────
#page(fill: dark, margin: (x: 64pt, y: 64pt))[
  #set align(horizon)
  #box(width: 80pt, height: 4pt, fill: accent)
  #v(16pt)
  #eyebrow("Progress report", c: accent-soft)
  #v(10pt)
  #block(width: 760pt, text(size: 48pt, weight: 700, fill: light, hyphenate: false)[Human-parity LLM agents in MineAmongUs])
  #v(14pt)
  #block(width: 700pt, text(size: 18pt, fill: rgb("#C9D2E3"))[Re-evaluating Aria (“Lies We Can See”) under fixed bugs and human-equivalent information])
  #v(14pt)
  #text(size: 14pt, fill: rgb("#9FAAC0"))[Riku Miura · December 2026]
]
// Notes: This is a progress report on my thesis, which builds on the MineAmongUs benchmark
// and the Aria agent from “Lies We Can See”.

// ── 1. goal ────────────────────────────────────────────
#content-slide(1, "1 · Goal and design", "Separating agent ability from setup artifacts")[
  #text(size: 15pt)[The released MineAmongUs code has bugs and gives agents information a human player would not have. I compare four conditions on the same seeds to measure how much each layer of changes moves the results.]
  #v(1fr)
  #let cond(name, what, tag, main: false) = block(
    width: 100%, height: 112pt, fill: if main { rgb("#FDF1E8") } else { white }, inset: (x: 14pt, top: 14pt, bottom: 14pt),
    stroke: (top: 4pt + if main { accent } else { rgb("#C8CDD6") }),
    stack(spacing: 7pt,
      text(size: 20pt, weight: 700, fill: dark, name),
      text(size: 13pt, what),
      text(size: 12pt, weight: 600, fill: if main { accent } else { muted }, tag)))
  #grid(columns: (1fr,) * 4, gutter: 12pt,
    cond("official", [Released code, unchanged], [Baseline]),
    cond("fixed", [\+ ① 6 bug fixes], [Effect of the bugs]),
    cond("parity", [\+ ② 7 human-parity changes], [Main condition], main: true),
    cond("full", [\+ ③ added strategies], [Supplementary only]),
  )
  #v(1fr)
  #set text(size: 13pt)
  #let b(t) = text(weight: 600, fill: dark, t)
  #grid(columns: (1fr, 1fr), column-gutter: 24pt, row-gutter: 8pt,
    [#b[① Bug fixes:] behaviour the code clearly intends but fails to deliver.],
    [#b[② Human parity:] agents see and know exactly what a human player would.],
    [#b[③ Strategies:] new tactics, kept out of the main comparison.],
    [#b[④ Procedure:] random roles, timers and batch runs, the same in every condition.],
  )
  #v(1fr)
]
// Notes: The question is whether the numbers reported for Aria reflect the agent itself or quirks of
// the setup. I sort every change into four groups. Bug fixes and human-parity changes are stacked
// into the fixed and parity conditions; parity is the main condition. Strategy additions only appear
// in the full condition. Procedural settings such as role randomization and timers are identical.

// ── 2. built ───────────────────────────────────────────
#content-slide(2, "2 · Implementation", "What has been built")[
  #let col(title, items, c: blue) = block(width: 100%, height: 100%, fill: white,
    inset: (left: 16pt, rest: 16pt), stroke: (left: 3pt + c))[
    #h3(title)
    #v(4pt)
    #set text(size: 12.5pt)
    #list(..items)
  ]
  #v(1fr)
  #block(height: 196pt, grid(columns: (1fr,) * 3, gutter: 16pt,
    col([① Bug fixes (6)], (
      [One kill froze every crewmate’s tasks; tasks 3 and 4 never started],
      [Field-of-view check had north and south reversed],
      [Report script never reached the body; fake-task spots missing],
    )),
    col([② Human parity (7)], (
      [Human-like memory: old sightings fade to “last seen in room X”],
      [Imposters get a crew-sized fake task list and a coarse task bar],
      [Map layout and the last 5 rooms visited are shown to agents],
    ), c: accent),
    col([Meetings: own agent], (
      [A meeting server replaces the official speech and vote modules],
      [Agents read their own observation log and bid for the floor],
      [Trust scores (0–100) for every player, during play and meetings],
    )),
  ))
  #v(1fr)
  #card(fill: panel, inset: (x: 16pt, y: 12pt))[
    #grid(columns: (auto, 1fr), column-gutter: 20pt, align: horizon,
      text(size: 13pt, weight: 700, fill: dark)[Infrastructure],
      text(size: 13pt)[Random roles per game · ground-truth recorder (kills, witnesses, votes) · batch runner with paired seeds · runs on a Proxmox VM])
  ]
  #v(1fr)
]
// Notes: Bug fixes: the datapack stopped all crew tasks after any kill and two task types never
// started; the visibility check used a reversed angle; the report script could not reach the body;
// imposters never received fake-task coordinates. Other fixes cover the look-around direction and a
// stale attack-ready timer. Human parity: agents no longer remember exact positions forever, imposters
// see the same number of tasks as crew and only a coarse progress bar, and every agent knows the map
// and where it has recently been, as a human would. Meetings run on my own agent server; the official
// exploration agent is unchanged. Infrastructure makes large, reproducible runs possible.

// ── 3. results ─────────────────────────────────────────
#content-slide(3, "3 · Results so far and next steps", "Pilot results and the main experiment")[
  #let res-card(title, cap, stats) = card(inset: 16pt)[
    #h3(title)
    #v(2pt)
    #text(size: 12pt, fill: muted, cap)
    #v(10pt)
    #grid(columns: (1fr, 1fr), column-gutter: 16pt, row-gutter: 12pt, ..stats)
  ]
  #v(1fr)
  #grid(columns: (1fr, 1fr), gutter: 20pt,
    res-card([Map and room memory widen exploration],
      [Imposter explore runs, before (games 6–9) → after (13–15)], (
      stat[3.0 → 4.6][rooms per explore run],
      stat[14 → 43%][runs covering 5+ rooms],
      stat[48 → 28%][quick back-and-forth],
      stat[69 → 97][blocks walked per run],
    )),
    res-card([Parity pilot: 6 games, short timers],
      [Small sample: direction only, not conclusions], (
      stat[3 / 6][imposter wins],
      stat[52%][crew votes on an imposter],
      stat[1 / 5][correct ejections],
      stat(hl: true)[8 / 9][reports made by the killer],
    )),
  )
  #v(1fr)
  #card(fill: dark, inset: (x: 18pt, y: 14pt))[
    #grid(columns: (auto, 1fr), column-gutter: 24pt,
      text(size: 15pt, weight: 700, fill: accent-soft)[Next],
      text(size: 13pt, fill: rgb("#DCE3EF"))[200 games on paired seeds (parity 100, official 50, fixed 50) · metrics: imposter win rate with 95% CI and voting accuracy · about \$0.5 per game · finish by mid-February])
  ]
  #v(1fr)
]
// Notes: Left: giving agents the map and their last five rooms made imposters explore more widely and
// bounce between neighbouring rooms less often. This is a parity change, not a strength boost.
// Right: a six-game pilot under parity with shortened timers. The win rate is balanced, but meetings
// rarely eject the right player. Imposters almost always report their own kills; the official planner
// prompt explicitly suggests self-reporting, so this is a prompt effect that is the same in every
// condition. Two test games with the final timers (60 s tasks, 90 s kill cooldown) finished in about
// 15 minutes with no timeouts. Next is the main run of 200 games with matched roles and tasks.
