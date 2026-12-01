# Comicify — Design

Status: draft, iterating. See `README.md` for the thesis and `prompts/` for the
human-authored prompts that drive development of this tool.

## Vocabulary

Three "products" are in play, so we name them carefully:

| Term | Meaning |
|---|---|
| **Comicify** | This tool (the CLI). |
| **Author** | Our user: a product developer who writes a comic prompt. |
| **Comic project** | One directory containing an author's `prompt.md` and everything derived from it. |
| **Subject product** | The product the comic depicts (e.g. the *Keeper-Asleeper Racer-Pacer 5000*). |
| **Intermediates** | The structured, VCS-tracked artifacts under `structured/`. **The source of truth.** |
| **Assets** | Frozen visual artifacts (SVG sheets, raster sprites, fonts) under `assets/`. |

## Guiding principles

1. **Intermediates are the source of truth.** `prompt.md` is the seed and history,
   not the spec. Renderers read only `structured/` + `assets/`.
2. **LLMs edit intermediates; renderers don't improvise.** Every generative step
   produces a file that gets committed. Re-rendering an unchanged project is
   byte-identical (for a given renderer version).
3. **Freeze generative art.** When an image model or LLM produces art, it lands in
   `assets/` with provenance and is reused forever until explicitly regenerated.
4. **Narrow context per inference.** Each stage declares exactly which inputs it
   reads. Smaller context → better repeatability, fewer tokens, cleaner caching.
5. **Abstraction is a feature** (Cheng, *See What I Mean*): simple, symbolic
   characters; detailed-enough settings; interfaces shown only as much as the story
   needs, drawn in the comic's style — never screenshots.
6. **Provider-agnostic.** Model access goes through Pydantic AI; provider/model
   per stage is configuration.

## Comic project layout

```
example-A-tortoise-hare/
  prompt.md                    # author-owned; never modified by the tool
  revisions/                   # author-written revision prompts (applied in order)
    001-hare-sunglasses.md
  sessions/                    # tool-written notes: clarification Q&A, chat edit sessions, reviews
    2026-11-19-01-clarify.md
  structured/                  # THE SOURCE OF TRUTH
    brief.yaml
    product.yaml               # the subject product: features, states, screens
    story.yaml                 # beats
    cast.yaml                  # who's in it (index)
    characters/{hare,tortoise}.yaml
    sets/meadow.yaml
    props.yaml                 # all props, incl. subject-product devices
    shotlist.yaml              # panels: full content minus page layout
    comic.yaml                 # pages, grids, panel placement, reading flow
    composition.yaml           # per panel: camera, figures, every letter's box/tail/break
    dialogue.yaml              # derived: conversations, turns, links, speaker sides
    direction.yaml             # chosen narrative / cinematography / art (+ why)
    packs/                     # vendored narrative + cinematography packs
    looks/<art>/art.yaml       # vendored art pack
    looks/<art>/style.yaml     # palettes and pens for this look
  assets/blocking/<panel>/     # 3D blocking (look-independent): figures.yaml, layout.yaml, clay/depth/lettered.png
  assets/<art>/                # frozen art per look; lineage in the manifest
    characters/hare/sheet.png              # generative looks: model sheet (+ .provenance.yaml)
    panels/<panel>.request.yaml            # generative looks: the compiled request
    panels/<panel>.check.yaml              # generative looks: render attempts, checks, final letters
    panels/<panel>.jpg                     # generative looks: the chosen take, registered
    panels/takes/<panel>-<n>.jpg           # every render attempt (+ -raw: before lettering removal)
    characters/hare/model.svg              # model-sheet reference (neutral pose)
    characters/hare/napping--sleeping.svg  # one file per (pose, expression) used
    sets/meadow.svg                        # wide backdrop
    props/watch.svg
    fonts/comic-neue/*.ttf + OFL.txt       # bundled, open-licensed
  .comicify/
    manifest.yaml              # digests & lineage (see "Staleness") — tracked
    usage.jsonl                # ledger of every paid call (LLM tokens, image/video cost) — tracked
    cache/                     # LLM response + image request cache — gitignored
  rendered/<art>/vN/           # pages (svg/png), comic.pdf, render.json
```

## Pipeline

```
prompt.md + revisions/ + sessions/
        │
   [evaluate] ──► [clarify ⟲ author Q&A] ──► sessions/*-clarify.md
        │
   [brief] ──► [direction] ──► [packs]
      │
      ├─► [product]
            ├─► [story] ──► [cast] ──► [character ×N]
            ├─► [style]
            └─► [sets/props]
                       │
                  [shotlist] ──► [layout → comic.yaml]
                       │
             [blocking]  (3D clay per panel, code)
                       │
             [asset generation]  (generative: sheets → panel renders; SVG methods: drawings)
                       │
                  [compose]  → resolved scene graph (deterministic)
                       │
            [backend: svg | png | pdf | html-slides]
                       │
                   [review]  (vision LLM critique → proposed revision file)
```

### Stages and their context

Each stage = one prompt directory (`src/comicify/prompts/<stage>/`) + one Pydantic
output model + a declared input list. Fan-out stages (one call per character,
per panel) keep context small.

| Stage | Reads | Writes | Notes |
|---|---|---|---|
| evaluate | prompt, revisions, *existing intermediates* | (in-memory) `Evaluation` | Coherence, arc sufficiency, sane cast/beat counts, gaps, comic intent. |
| clarify | evaluation, prompt, intermediates | `sessions/*-clarify.md` | Interactive. Questions are prioritised; author can skip / "you decide". |
| brief | prompt, clarifications | `brief.yaml` | Title, goal, audience, comic intent, length guidance, page format. |
| product | brief, prompt §technology | `product.yaml` | Features, rules, UI states/screens the story needs. |
| story | brief, product (summary) | `story.yaml` | Beats with purpose; which product feature each beat demonstrates. |
| cast | brief, story | `cast.yaml` | Character list + roles. |
| character | brief (style bits), one cast entry, author notes on that character | `characters/<id>.yaml` | No plot in context. Includes pose/expression *needs* derived from shotlist later. |
| style | brief, prompt §vibe | `style.yaml` | Palettes, pens, typography. |
| sets/props | brief, story (locations only), style | `sets/*.yaml`, `props/*.yaml` | Props include subject-product devices and their screens. |
| shotlist | story, cast, sets, props, product | `shotlist.yaml` | Per panel: beat, shot type, transition, set, characters (pose/expression/position/facing), balloons, props/screens. |
| layout | shotlist (sizes/weights), brief (format) | `comic.yaml` | Mostly deterministic algorithm; LLM only for emphasis hints. |
| assets | characters, props, sets, style, required poses | `assets/**` | Only for missing/stale assets. |
| compose + backends | `structured/`, `assets/` only | `rendered/vN/` | No LLM. |
| review | rendered PNGs, shotlist, brief | `revisions/NNN-review-proposed.md` | Author accepts/edits/deletes like any revision. |

### Storytelling vocabulary (borrowed, not invented)

- **Beats**: setup → inciting moment → rising action → climax → resolution, each
  beat tagged with the subject-product feature (if any) it demonstrates.
- **Comic intent** (on the brief): `pitch` | `cautionary` | `edge-case` |
  `before-after` | `explainer`. The tortoise & hare example is cautionary: the
  feature works, and an unrelated product decision (ads in notifications) sinks it.
- **Panel transitions** (McCloud): moment-to-moment, action-to-action,
  subject-to-subject, scene-to-scene, aspect-to-aspect, non-sequitur.
- **Shot types**: establishing, wide, medium, close-up, extreme close-up, insert
  (e.g. a watch screen), over-the-shoulder.
- **Text kinds**: speech, thought, whisper, shout, caption, sfx, **device**
  (notification / screen text in the subject product's UI style).

## Visual strategy ("block in 3D, paint once, freeze")

The art direction comes from the spike (`creativity-spike/ACTION-PLAN.md`): code
decides staging, an image model paints, code letters.

- **Blocking is code.** Every panel is staged as a crude 3D scene (capsule
  mannequins posed from a named pose library, boxes, a floor) from the shot list,
  composition and cast, then ray-marched to a gray **clay** render and a depth map
  (`assets/blocking/<panel>/`). Free, look-independent, byte-reproducible.
- **Characters are sheets.** Each look gets one model sheet per character
  (turnaround + expressions, text-to-image), frozen in
  `assets/<look>/characters/<id>/sheet.png`. Every panel that shows any part of a
  character passes that character's sheet to the panel render (identity holds
  only through the sheet).
- **Lettering comes first.** Every letter is placed against the blocking's
  projected heads before any art exists (zero planned face overlap and framing
  are hard constraints), so the lettering is reviewable for free.
- **Panels are painted from the lettered clay.** An edit model receives image 1 =
  the clay with our letters drawn at 88% (camera, framing, poses, scale, and where
  every balloon sits) and the sheets, plus a **compiled prompt**: every phrase
  traces to a field (shot, angle, pose, expression, action, set, light, the look's
  style phrase). Prompts are Jinja templates filled by a deterministic compiler,
  never hand-written. The model composes around the balloons (E13); one removal
  edit then takes its copies of the lettering out.
- **Lettering is ours.** Only our crisp vector letters reach the page, re-fitted
  to the art as drawn (tails re-aimed, SFX moved, a covering balloon nudged).
- **Subject-product UI** comes from `product.yaml`'s words only, and an insert's
  screen is copied in exactly by code (see "Product screens (Phase 4)").
- The SVG methods (`per-panel`, `composite`) still work until the generative path
  reaches parity (D5); a look picks its method in its art pack.

## Imaging layer (`src/comicify/imaging/`)

- **Models by name**: `imaging/models.yaml` maps a name (`seedream-5-flash-edit`,
  `flux-klein`, `nano-banana-edit`, …) to a provider endpoint, an estimated price
  per output, and the argument that takes input images. Art packs refer to names.
- **`ImageModel`** is the provider contract: run one request, return the media
  bytes, request id and seed. `FalImageModel` is the implementation (queue submit →
  result → download). Input images go **inline as data URIs** by default (D6), so
  product screens never sit in fal's public storage; `InputMode.UPLOAD` is the
  fallback. The key comes from `FAL_KEY` via the user config's `env_files`.
- **`Imaging.generate(model, args, images, out=…, stage=…)`** wraps every call:
  a content-addressed cache in `.comicify/cache/images/<key>/`, keyed by provider
  + endpoint + canonical args + the input images' sha256 digests in order (never
  paths or upload URLs). A hit makes no call and rewrites identical bytes.
- **Provenance**: each output gets `<name>.provenance.yaml` (model, endpoint, args,
  request id, seed, input digests, estimated cost, timestamp, output digest).
- **Usage**: each call goes to `.comicify/usage.jsonl` as `fal:<endpoint>` with
  `images`/`videos` and `est_cost_usd`; the returned `Usage` goes on the manifest
  entry like token usage. `comicify status` prints a spend line with image cost.
- `scripts/imaging_smoke.py` makes one real call (~$0.009) to re-verify data-URI
  inputs and the cache; it is not part of the test suite.

## Source of truth, staleness, and reconciliation

`.comicify/manifest.yaml` records for every intermediate and asset:

```yaml
structured/characters/hare.yaml:
  produced_by: character@v3          # stage + prompt version
  inputs:                            # digests of what it was generated from
    structured/brief.yaml: sha256:…
    structured/cast.yaml#hare: sha256:…
  output_digest: sha256:…            # digest at write time → detects hand edits
```

- **Hand edits are detected** (current digest ≠ `output_digest`) and those
  artifacts are treated as *pinned*: the tool proposes changes but never silently
  overwrites them.
- **Prompt changes** (`prompt.md` digest ≠ recorded) re-trigger evaluate + clarify
  in **reconcile mode**: the LLM sees the prompt diff *and* the current
  intermediates, asks only questions raised by the change, and produces a change
  plan ("update story beat 4, character hare: add sunglasses; no other changes").
  The plan is shown as a diff and applied on confirmation.
- **Downstream invalidation** follows the input digests, `make`-style: only stages
  whose inputs changed re-run.

## Editing

All edits change intermediates. Two entry points, one mechanism:

- **Revision files**: the author drops `revisions/NNN-*.md`. `comicify revise`
  applies unapplied revisions in order (manifest tracks which are applied).
- **Chat**: `comicify chat` is an interactive session where the LLM has tools to
  read intermediates and propose edits. On exit, a summary is written to
  `sessions/<date>-NN-chat.md` (decisions, changes made, open questions).

Both produce a *change plan* → per-artifact structured edits → diff → confirm →
write + manifest update → downstream invalidation.

## Rendering: pluggable backends

1. **Compose** (deterministic core): `structured/` + `assets/` → a fully resolved
   scene graph per page — absolute geometry, resolved colors, z-order, text already
   shaped and line-broken against real font metrics (HarfBuzz via `uharfbuzz`),
   balloon shapes and tails computed.
2. **Backends** consume the scene graph through a small interface:
   - `svg` — one SVG per page (the reference output)
   - `png` — rasterize SVG (resvg) → folder of page PNGs
   - `pdf` — landscape multi-page PDF
   - `html` — self-contained slideshow (one page per slide, arrow keys)

**Default page format is 16:9 landscape**, since the common case is presenting on a
call. A comic "page" is a slide. Portrait/print is a `brief.yaml` option.

### Fonts are a first-class concern

- Fonts are declared in `style.yaml` and **bundled** in `assets/fonts/`
  (open-licensed by default; license recorded).
- Text layout always uses the bundled font's metrics, so line breaks are identical
  everywhere.
- Output font modes:
  - `outline` (default): glyphs converted to paths — fully portable, deterministic.
  - `embed`: fonts embedded (PDF) or inlined as `@font-face` (SVG/HTML); text stays selectable.
  - `system`: reference fonts by name only. Requires `--local-fonts-ok` to
    acknowledge it only renders correctly on machines with those fonts installed.

## CLI sketch

```
comicify author  <project>/prompt.md   # evaluate → clarify → generate intermediates
comicify status  <project>             # stale / pinned / pending revisions
comicify revise  <project>             # apply pending revisions/
comicify chat    <project>             # interactive editing session
comicify assets  <project>             # generate missing/stale assets only
comicify render  <project> [--backend svg,png,pdf,html] [--fonts outline|embed|system] [--page 2] [--panel 5]
comicify render  <project> --force panel-render:<panel>   # re-roll one painted panel (a new take)
comicify take    <panel> [n] [-C <project>]               # list a panel's takes, or pick one back (free)
comicify review  <project>             # vision critique → proposed revision file
```

## Direction: mix-and-match style layers

Three independent axes, each a typed **pack** (`src/comicify/styles/<axis>/<id>.yaml`,
or a project's own `styles/<axis>/<id>.yaml`). Packs are data the code enforces,
plus prompt fragments for specific stages — not just system prompts.

| Axis | Shapes | Enforced by code |
|---|---|---|
| **narrative** (10: three-act, kishōtenketsu, story spine, PAS, BAB, rule of three, in medias res, story circle, yonkoma, Freytag) | story beats | every beat has a `slot`; slots filled in order (story integrity check) |
| **cinematography** (8: newspaper strip, nine-panel grid, manga dynamic, planimetric, film noir, widescreen, diagrammatic, documentary) | shot list, page grid, camera | grid policy and gutters (layout), Dutch-tilt limit (shot-list check), tilt and low/high angle framing (compose) |
| **art** (13: clean cartoon, pop art, Opie minimal, superhero, Sunday funnies, Rockwell-inspired, ligne claire, manga screentone, xkcd, Risograph, corporate flat, mid-century, sketchnote) | style, drawings, render | lettering faces and balloon shapes, panel borders and paper, color-count limits (style check), render effects: halftone, grain, misregistration, monochrome, posterize, wobble |

**Direction is an intermediate, not configuration.** Clarification sees the
catalogue: the evaluator states what the author's input decides or implies on
each axis, an unchosen art style is a major concern, and the author is asked
(with fitting catalogue options) about anything open. The `direction` stage
records the choices, with rationale, in `structured/direction.yaml`; the
chosen packs are **vendored** into `structured/packs/` and
`structured/looks/<art>/`, so the intermediates alone reproduce the comic. To
change the art style, edit `direction.yaml` (or add a revision) and re-render;
there are deliberately no CLI flags or config keys for it. A hand-edited
vendored pack is pinned like any other intermediate.

When the clarification prompts change (e.g. new things to resolve), `author`
notices the session's protocol version is outdated and re-clarifies, asking
only what's open.

**Art is a late, per-look layer.** The storyboard (brief → shot list → layout)
is art-agnostic: characters describe colors in words, sets describe mood. Each
look gets its own `style.yaml` (palettes and pens derived from the art pack)
and `assets/<look>/`, and renders go to `rendered/<look>/vN/`. Trying another
art style never regenerates the story, and switching back costs nothing.

Pack traits come from a research pass (see each pack's `sources`); numeric
traits (shot mixes, line weights, hex anchors) are informed estimates, meant
to be tuned.

## Composition and lettering

Lettering is planned with the staging, not fitted into leftovers. Three layers
each own one kind of decision, so a change request lands in exactly one place:

| Layer | Owns | Examples of PM edits |
|---|---|---|
| **shot list** (what) | the words and their intent: `emphasis` (bold words), sfx `intensity` 1–3 and `speaker` (its source), `stance` per figure | "stress *still*", "make BZZZT the loudest moment" |
| **cinematography** `lettering` (where/how much) | zone (top-band, edges, corners, free), speakers left-to-right, words per balloon (enforced on the shot list), headroom, frame breaks, caption placement | "let sound effects break the frame", "tighter dialogue" |
| **art** `lettering` (how it looks) | balloon shape and tail style, caption treatment (box, bar, plain), emphasis weight, sfx styling (fill, outline, halo, extrusion, rotation limit) | "pop-art sound effects", "no balloons, xkcd lines" |

The **composition** stage (`pipeline/composition.py`, code) solves each panel
into `structured/composition.yaml` — art-style independent, panel-normalized,
editable: camera framing; figures (restaged so the first speaker is on the
left, lowered or pulled back to make headroom); and every letter's box, tail
target, chaining (consecutive balloons from one speaker connect), rotation,
and whether it breaks the frame. Placement is a cost search in reading order:
near the speaker, Z-path order, never over another letter or a device screen,
never over a figure's upper silhouette unless there's truly no air (and then
it's noted). Balloon *shape* is a variable: the solver may wrap wider or
narrower to fit the air. Every non-obvious decision is written to `notes`.

**Layout is lettering-aware:** panels carrying heavy text are widened before
packing. Insert shots arrange device and lettering by panel aspect.

The renderer's **letterer** (`render/lettering.py`) draws the plan in the
look's style; balloon shapes take the art's hand-drawn effects (wobble,
misregistration) while text stays crisp; frame-breaking letters render on a
page layer above all panels and gutters. Figure geometry is shared by solver
and renderer (`render/geometry.py`), using structured facts: `stance` and the
character's silhouette `width_ratio`.

## Structure, fidelity, and proofs

**Acts and scenes** are part of the story (`acts`, `scenes`, and each beat's
`act`/`scene`). The author's own acts are mirrored; each act has a learning
`objective`. Layout starts each act on a new page under its title and each
scene on a new row (cinematography `grid.act_break` / `scene_break`).

**Fidelity is a dial**, so iteration is cheap and finals are paid for once:

| Fidelity | How | Cost |
|---|---|---|
| thumbnails (`render --thumbnails`) | code only: silhouettes from stance/height/width (generative looks: the 3D clay and the final lettered layout), horizon, props, real screens and lettering, panel numbers with shot/angle | free, seconds to a minute |
| proof (`proof`) | finished art for a few representative panels (greedy coverage of sets, characters, shot scale), the rest as thumbnails, in context | a few panels |
| final (`render`) | every panel | full |

**Per-panel art, generative** (art pack `method: generative`, e.g. `ink-flat`):

```
dialogue         (code)  structured/dialogue.yaml                    conversations, turns, links, sides
blocking         (code)  assets/blocking/<panel>/figures.yaml        camera, figures, screen boxes, notes
                         assets/blocking/<panel>/layout.yaml         the lettered layout (one solve)
blocking-render  (code)  assets/blocking/<panel>/{clay,depth}.png
lettered         (code)  assets/blocking/<panel>/lettered.png        clay + letters at 88%: image 1
character-sheet  (paid)  assets/<look>/characters/<id>/sheet.png     one per character, frozen
panel-request    (code)  assets/<look>/panels/<panel>.request.yaml   model, args (compiled prompt), inputs
panel-render     (paid)  assets/<look>/panels/<panel>.check.yaml     attempts, checks, final letters
                         assets/<look>/panels/takes/<panel>-<n>[-raw].jpg   every take + provenance
panel-art-crop   (code)  assets/<look>/panels/<panel>.jpg            the chosen take, registered
```

- **Pose vocabulary**: `blocking/poses.yaml`. The shot-list prompt is given the
  library; a free-text pose maps by keyword (`sprinting-while-tapping-watch` →
  `running`), an unknown one falls back to its stance's default and is noted in
  `figures.yaml`. Body plans: bipeds, quadrupeds (by species or a wide
  silhouette) and groups (a cluster of small mannequins), each with a build read
  from its visual description (Phase 6, below).
- **Camera**: shot size and angle set distance, height and field of view, scaled
  to the subject (a close-up of a tortoise is closer than of a hare). The
  lettered-layout search then picks a camera move (below). Dutch tilt is applied
  by compose, not in the clay.
- **Granularity**: `figures.yaml`, `layout.yaml` and the request files are cheap
  code outputs re-derived on any shot-list edit, but their bytes change only for
  the panels whose staging, words or prompt changed, so only those clays and paid
  renders re-run. Behind that, the imaging cache keys on the exact request and the
  vision cache on the image's content, so an unchanged re-render makes zero
  provider calls and is byte-identical.
- `comicify proof` runs blocking, sheets for the proofed panels' characters,
  and the proofed panels' renders; `comicify render` paints every panel;
  `render --thumbnails` runs the free stages and shows clay + final lettering.
- Screen inserts are painted too (generative looks; the SVG methods keep drawing them
  in code); a panel that fails to render shows as a thumbnail (or its lettered clay,
  or, for a screen insert, the code-drawn device) and is retried by the next run.

### Layout-first lettering (Phase 3)

Research: `creativity-spike/research/04`–`07` (E13–E17b). Code: `src/comicify/lettering/`,
`pipeline/{dialogue,blocking,render_loop,vision}.py`, `render/dialogue.py`.

- **Dialogue intermediate** (`structured/dialogue.yaml`, code from the shot list):
  conversations per scene; each participant keeps one **side** for the whole
  conversation; a device voice (`via` on a shot-list line, or a prop that speaks)
  takes the side opposite whoever holds the device; **turns** are runs of one
  speaker; **links** join one speaker's lines within a panel (A–B–A stacks);
  `source` follows the shot list: a listed speaker is `on-panel` even when cropped
  (`visible: partial`), `off-panel` means not in the panel at all.
- **Letterer** (`lettering/layout.py`): stacked tiers in reading order, replies
  stepping to the speaker's side or sharing the row; balanced ~3.4:1 wrapping;
  breathing room (24 px to the border, 22 px between speakers, 30 px between
  linked balloons); linked balloons merged by connectors down the speaker's outer
  edge; one tail per chain, on the balloon nearest the speaker; tail styles
  (wedge, curved, lightning for a device, bubbles for thought, off-panel);
  device badges when a tail to the real device would mislead; captions in the
  upper-left corner; SFX clear of faces and inside the panel. Text is measured
  with reference lettering (Comic Neue 27 px at 1080p); final letters are set in
  the look's families at that size, so the planned boxes hold.
- **Search** (`lettering/search.py`): camera rise × pull-back × sideways move ×
  wrap/step/stack anchor, cheapest first, projecting heads without rendering.
  Framing is hard (every listed face in frame, else the speakers'; inserts and
  ECUs exempt); zero planned face overlap and no spill are the goal; the least
  overlap is kept and noted when nothing is clear.
- **Render loop** (`pipeline/render_loop.py`), per attempt: render from the
  lettered layout → removal edit → register (balloon-shape IoU picks the crop,
  recorded as layout adherence) → `vision-faces` on the cleaned art (faces far
  from the plan are asked again once; still far fails) → tails re-aimed at the
  faces as drawn, curved tails that would cross a face drawn straight, SFX moved
  off screens and faces → **geometric face test** (our final lettering
  rasterized exactly, against each face box shrunk 15%; >10% fails; vision
  decides only for a cast member with no detected face) → a covering balloon or
  chain moved ≤15% when that clears every face in reading order → `vision-verify`
  on the finished panel (cast once each, extra people, ghosts, stray lettering,
  tails; told the linked groups). Failure → a new sample (salted cache key), up to
  3 renders; then the panel is **flagged** with a note (the best attempt is
  shown; `render`/`proof` print it). A provider refusal counts as a failed attempt.
- **Vision calls** go through `LLM.vision` (cached by image content; usage in the
  ledger as `vision-faces` / `vision-verify`; models per stage in
  `comicify.toml`, e.g. a Sonnet-class model).
- **Compose** embeds the registered crop and draws `check.yaml`'s final letters
  (`render/dialogue.py`, the same geometry as `lettering/shapes.py`).
- Rules added in the live run: each planned head keeps 1.8 radii of headroom clear
  above it (`HEAD_UP`; the model draws heads larger and higher); a framed face stays
  ≥8% of the width from the side edges; shared rows must pass `order_ok`; a face
  detected far from the plan fails only if a second look disagrees (two agreeing
  looks mean the art drifted, which is normal); a tail tip never sits under its own
  balloon. Groups (crowds) are judged by vision, not the geometric test. Verify sees
  a raster composite (reference fonts), not the final SVG.

### Every frame drawn (Phase 2)

Code: `budget.py`, `pipeline/render_loop.py` (takes), `compiler.py` + art pack
`generative`, `lettering/postart.py`.

- **`render` paints every panel**, `[render] workers` (comicify.toml; `--workers`
  overrides) at a time. A panel that fails to draw no longer stops the later stages:
  the other panels still crop and compose, and the failed one shows as a thumbnail.
- **Spend cap per run** (`[render] spend_cap_usd`, run config, not a creative flag).
  Every paid call — image, vision, LLM — reserves room first (images at their table
  price, vision $0.02, LLM $0.10, settled to the real cost on return). The first call
  that would pass the cap is refused and the run **stops starting paid calls**; jobs
  that needed one fail with `SpendCapReached` (no check written, so the next run picks
  up there), cache hits keep replaying free, and the command prints what was left.
  Every `render`/`proof`/`assets` run appends its spend (images / vision / LLM, calls,
  cap reached, panels left) to `.comicify/runs.jsonl` and prints it.
- **Re-roll**: `--force` accepts a stage or one job (`render --force panel-render:p07`).
  A forced panel (or one whose image request changed) starts a new **roll**: roll *r*'s
  takes are numbered *3r+1…3r+3* with their own salts, so nothing earlier is
  overwritten and roll 0 keeps its original cache keys. `check.yaml` keeps this roll's
  attempts plus `earlier` takes (art, window, letters, checks); each take's files keep
  their provenance sidecars; the manifest entry records the chosen take (`take:`).
  `comicify take <panel>` lists takes; `comicify take <panel> <n>` picks one back for
  free (rewrites the check and its manifest entry, so it stays fresh, not pinned).
- **Refusals**: a content-policy refusal (not billed) is asked again, twice, within
  the attempt; only a repeated refusal costs an attempt.
- **Backgrounds are art-pack data** (`generative.backgrounds`, keyed by shot size):
  establishing = the full set, wide = simplified, medium/close = a few strokes or a
  flat wash, ECU/insert = a plain wash. The set is named in every prompt.
- **Compiler rules**: placeholder boxes named from the set's landmarks (a backrest in
  the nap-tree set is "the big shady oak"); `foreground` phrased as the element nearest
  the camera, cropped by the edge; each character's expression spelled out as a face
  (`prompts/panel-render/expressions.yaml`, keyword-matched like poses); a group's
  stated size (from its character file: "a row of five to six") in the panel prompt
  and the group's sheet; "full bleed: no white margin, no drawn border".
- **Editorial lint**: a character wearing one expression in 3+ consecutive appearances
  (lasting states such as asleep, and partial views, don't count).
- **Post-art polish**: tails aim at the lower middle of the face box (toward the mouth)
  and stop short of it, uncapped in length; a group's line aims at its nearest drawn
  member (vision-faces boxes group members); SFX keep off tails, bubbles, badges and
  connectors as well as faces and screens; the model's own inset frame (a near-white
  margin closed by a thin full-width dark line, at most 2% of the side) is detected and
  the crop kept inside it (dark art running to the edge is no frame: reading it as one
  cropped 12% a side and drew every dark insert's device ~1.7× its planned size);
  verify reports how many group members were drawn and a large overshoot (>1.5× the
  stated size + 1) is a warning, never a failure.
- **Poses**: reclining and lying keep the hands low; `reclining-wrist` raises one wrist
  beside the chin, mirrored so the raised arm is on the far side; a medium shot of a
  reclining or lying subject aims at the face from slightly above.

**Per-panel art, SVG** (`method: per-panel`): each panel is drawn whole by an LLM
from its **guide** (`structured/guides/<panel>.svg`, the thumbnail with lettering
zones marked) plus the reference drawings of its characters; the drawing carries
`data-head-<id>`/`data-hand-<id>` anchors for tails. `method: composite` keeps
the older pose-sprite compositing. Both are retired after Phase 3 (D5).

### Product screens (Phase 4)

Code: `product_ui.py` (the rule, words, comparison, lints), `render/screens.py`
(code-drawn screens, the device plate, the screen raster), `pipeline/blocking.py`
(the plate in the clay), `pipeline/render_loop.py` (composite, screen check).

- **product.yaml screens hold only on-screen words.** `title` (title bar), elements'
  `label`/`content` (literal text), `note` per element for anything that isn't on the
  screen (a trailing two-word parenthetical like "12 Elm St (only open)" is moved to
  `note` on load), `purpose` (an author note), and an optional `reference_image`
  (D4: copied exactly). Only the words, each with its role ("'Pay' as a highlighted
  button", "a bar labelled 'Hare @ max' with the value '0:58'"), reach the image model;
  `purpose`, notes, the device's parenthetical and screen ids in a description never do.
- **The rule: composite vs drawn.** A screen is **composited** (code-drawn, or the
  reference image, filled into the painted art) in every `insert` or `extreme-close-up`
  of a product device, and whenever it has a `reference_image`. Everywhere else the
  model **draws** it from its words. Why: in an insert the screen *is* the panel and
  every word must be exact; a model spells short UI strings wrong often enough (E17b,
  and this phase's p7/p9 takes: "WANE UA", "Stop tow") that it can't carry an insert.
  In medium, wide and over-the-shoulder shots the device is part of the action (at an
  angle, in a paw, partly covered), where a flat composite would look pasted on and
  the words matter less than the gesture.
- **How a composite is painted.** The blocking stage draws a flat device plate over
  the clay where compose draws a code-drawn insert's device (`insert_screen`): for a
  watch, the wearer's forearm (clay gray, reaching in from the bottom edge), a short
  strap, the body and a **key-magenta glass** (`figures.yaml` `device`). The lettering
  search keeps every letter off the device (a fixed keep-clear box the camera can't
  move); if the letters don't fit beside it, the device is fitted under them. The
  prompt asks for the device "exactly where it is in image 1", worn by its holder,
  with a perfectly flat magenta screen, and drops the description's screen words
  (everything after the first quote or colon). After the removal edit and
  registration, code finds the key pixels near the planned glass (the screen's box is
  the span of rows and columns dense with key pixels, so magenta dots in a circuit
  backdrop don't stretch it and push the centered words off the glass), renders the screen
  at that box's size (larger type than a code-drawn insert: it's read at page size)
  and pastes it through the key mask, dilated over the antialiased fringe, so a paw
  across the screen stays on top. The composited take is `takes/<panel>-<n>-screen.*`
  and is the panel's `art`. No key color found → the screen is pasted where planned
  (so the page still carries the exact words) and the take fails.
- **Legibility.** A screen must be readable in inserts, ECUs, close-ups,
  over-the-shoulder shots, and wherever the shot list scales the device up
  (`placement.scale` ≥ 1.5); the prompt then asks for it "large and legible".
- **Verify reads the screen** in the same call (no extra call; `CheckScreen`,
  `screen_text`, `screen_text_wrong`, `screen_legible`), cast or not. A drawn screen is
  transcribed **blind** (vision isn't given the listed words: it reads what it expects
  and corrected misspellings in E17b); a composite's words are given. Author notes are
  given, labelled as notes. **Code then compares** the reading with product.yaml:
  misspellings (fuzzy match ≥ 0.72), missing required fields (on a screen that must be
  legible), a field read twice, another screen's words, an author note on the screen,
  plus whatever vision called implausible. A field wrapped over two lines still
  matches. Any of these fails the take; a wrong screen earns **one** re-roll, then the
  panel is flagged.
- **Lints** (`product_ui.screen_findings`, `feature_findings`; in the editorial
  `lint` too): a description that names a screen other than its prop's (by id, by a
  button the prop's screen lacks, or by quoting another screen's words), or a prop
  showing a screen product.yaml or the prop doesn't have, **blocks** `render`, `proof`
  and `assets` (thumbnails only warn): the fix goes upstream, never a guess. A beat
  that lists a feature but shows none of that feature's screens is a warning and a
  high-priority editorial note (show the screen, or drop the feature from the beat).
- **Versions**: the plate (`PLATE_VERSION`) and the screen check (`SCREEN_VERSION`)
  are versioned per panel, so only screen panels re-run when they change; non-screen
  prompts and verify prompts are byte-identical to Phase 3, so their caches hold.

### Character dossiers (Phase 5)

Code: `render/dossier.py`, `blocking/plan.py` (`portrait`, `blocked_pose`),
`blocking.render_portrait`. `render --appendix` puts one page per speaking cast member
before the source listings.

- **Who gets a page**: every cast member named as `speaker` of a non-SFX text element,
  in cast order. Props that speak (a watch) are not cast and get none. A speaker who
  never appears in a panel is **voice-only**: a page with a "Voice only" card in place
  of art and no pose strip. A **speaking group** (a chorus) gets a full page whose
  role line says "a group of N" and whose strip shows the group's mannequins; a silent
  group gets no page.
- **Bio from existing fields, no new stage output.** The bio is `cast.yaml`'s
  `summary` (already one or two sentences per member); role, product use and species
  come from `cast.yaml`, the product's name from `product.yaml`, and personality,
  motivation, voice style and up to three sample lines from `characters/<id>.yaml`. So
  no schema change, no prompt-version bump and no re-authoring.
- **Art**: the look's generative `sheet.png` if present, else the SVG look's
  `model.svg`, else a "no character art for this look yet" card (never a paid call).
  A raster is fitted to its own aspect, never cropped. A wide sheet (≥ 1.4:1) takes
  half the page with the pose strip under it; a tall model takes a third, with the
  strip under the text.
- **Pose strip**: the shot list's poses for the character, mapped exactly as the
  blocking stages them (`blocked_pose`: the pose library's keyword/stance mapping;
  quadrupeds stand, walk, run, sit, lie or raise a paw), grouped by the library pose (each tile's caption
  lists the shot-list slugs it stands for), the four most used, in first-use order.
  Each tile is a `portrait` blocking (one figure, a fixed three-quarter camera that
  frames it head to toe, seat/backrest boxes for seated poses, no floor or wall),
  ray-marched at 320×360 and cached in `.comicify/cache/dossier/` under a digest of
  its blocking data (free to rebuild; byte-reproducible). Live run: 0.25 s a tile.
- **Determinism**: nothing on the page depends on time or order beyond the
  intermediates, so an unchanged re-render is byte-identical (PNG and PDF) with zero
  paid calls.

### Blocking quality (Phase 6)

Code: `blocking/bodies.py` (builds, quadruped poses), `blocking/furniture.py` (set
furniture), `blocking/plan.py` (camera rules, staging), `blocking/scene.py` (a dome
primitive and turned boxes), `lettering/search.py` (wider camera moves, a "main"
framing pass). `figures.yaml` stays the only input of the clay; `VERSION` 4.

- **Builds, not rigs.** `build_for(character)` reads `visual.species`, `silhouette` and
  `proportions` and returns a `Build` (stored per figure in `figures.yaml`; None = the
  default adult mannequin, byte-identical to Phase 1–5): head size from "3.5 heads
  tall" / "head about one third of the height" / "big head" / a child; the body below the
  neck shrinks so the figure keeps its height; "tall/lanky" narrows and thins the limbs,
  "stocky/stout" widens and thickens them; long-eared species (hare, rabbit, donkey…) get
  ears along the head's own up (a lying hare's ears lie flat), pointed-eared ones short
  ears. Why: the image model draws a cartoon animal with its sheet's proportions, so the
  human-sized mannequin head planned faces too small and too high, and balloons landed
  on them (Phase 1 p1/p3, this phase's baseline p3: the hare's face 100% covered).
  The projected head radius follows the build, so the lettering keeps a cartoon head's
  real size clear. MPFB rigs stay unneeded: the named poses plus builds cover a fable.
- **Quadrupeds pose.** A library pose maps to a quadruped pose (`quadruped_pose`):
  lying/reclining lie, walks walk, runs run, seated/crouched poses sit, a raised arm
  (waving, cheering, pointing, a watch) raises the far front paw, the rest stand. A
  shell build (tortoise, turtle) is a dome cut flat underneath on stubby legs with a
  head on a short neck; lying or sitting it settles with its legs tucked. Other
  quadrupeds keep Phase 1's body (byte-identical when standing or lying) with new leg
  layouts for the new poses. The dossier strip follows (`blocked_pose`), so the
  tortoise shows walking/waving tiles instead of one generic tile.
- **Set furniture.** `sets/<id>.yaml` may list `furniture` (`name`, `kind`: bench,
  chair, stool, sofa, log, stump, rock, ledge, wall, tree, post, desk, counter, vehicle;
  optional `size` in metres). Optional: without it the set's landmarks are read for
  furniture words in the compiler's placeholder order ("the big shady oak beside the
  path" → a tree), so existing projects get furniture with no re-authoring. A seated
  biped sits on the set's seat, a reclining one leans on its backrest (a tree is an
  upright trunk, a rock a dome, a wall/bench a turned box), a typing or desk/counter
  pose gets the surface in front, a seated figure in a vehicle set gets a dashboard box.
  Each box carries the furniture's `name`, which the panel prompt uses for the gray
  shape. With neither furniture nor a matching landmark, Phase 1's generic boxes stay.
- **Camera rules.** Inserts, and extreme close-ups about a hand or a prop (hand/prop
  words and held props outweigh eye/face words in the description, action and pose),
  aim at the holder's hand at its own depth, not the head. Over-the-shoulder: the
  character facing away or in the foreground (else the second listed) is restaged near
  the camera at a frame edge, its back to us and turned to the subject, who turns
  toward it; the camera aims past it at the subject's face from the shoulder's head
  height; the lettering search doesn't require the shoulder's face in frame and the
  prompt says "seen from behind in the near foreground". Alone, the camera looks over
  the character's shoulder at their hands. Angle checks: a high angle looks down at
  least 20°, a low angle up at least 8° from at least 6 cm (scaled) above the floor
  (a low camera on a tortoise had gone under the floor); eye level is untouched.
- **Search.** Bigger heads need more room: rises up to .6 frame heights and pulls to
  ×2. Between "every listed face" and "the speakers' faces", a "main" pass keeps the
  first listed character framed (the rebuilt p8: a big foreground head no move could
  frame with the rest fell out of the panel because the panel has no speakers).
- `render --thumbnails` already shows the clay with the final lettering (Phase 3), so
  all of this is reviewable for free before any paid call.

## Creative discipline: the script editor

Generating a storyboard is transcription; editing makes it teach. After the
storyboard is generated, `author` runs a **script-editor round** (and `edit`
runs more):

1. **Lints** (code) catch what rules can: a line that points at something the
   reader never sees ("like this one!" with no insert), a scene that opens
   without an establishing view, a panel carrying too many words.
2. **Review** (LLM) reads the brief, the story (acts with learning
   objectives), and the panel-by-panel script against a rubric from
   multimedia-learning research and comics craft (`prompts/_shared/craft.md`):
   show don't tell, one idea per panel, coherence, signaling, redundancy,
   contiguity, segmenting, pre-training, dialogue economy, staging, pacing.
   At most 10 concrete notes, each with targets, problem, and proposal.
3. **The author decides** each note: accept, reject, or rewrite it.
   Decisions are recorded in `sessions/<date>-NN-editorial.md`.
4. Accepted directions become inputs to the story and shot-list stages, which
   regenerate with them. Rejected notes are settled and not re-proposed.

The same rubric is in the story and shot-list prompts, so fewer problems are
made in the first place.

## Depth and looks

**Depth is staged, not hoped for.** Characters have a depth `plane`
(foreground / midground / background); panels can name a `foreground`
framing element and a `light` cue. The composition solver places planes
between the horizon and the frame bottom and scales them; the camera angle
moves the horizon. Guides draw it: perspective floor to a vanishing point,
dark cropped foreground framing, figures shaded by depth, Dutch tilt. The
panel-art prompt builds three planes, perspective, light, and acting on it.

**Scenes can change look.** A scene's `look` (in `story.yaml`) overrides the
comic's art style — e.g. `data-space` (holographic: glowing wireframe,
bloom via the `glow` effect) for "inside the software" scenes. Each look has
its own style, references, panel art, and lettering; look stages run once per
look, scoped to its scenes.

## Implementation notes (from the first tracer pass)

- **Stage framework** (`pipeline/core.py`): a stage expands into jobs; each job
  writes one file from declared inputs. The runner decides run / fresh / pinned
  / untracked per job from the manifest, runs a stage's jobs concurrently, and
  records lineage. LLM stages are declarative (`pipeline/llmstage.py`); layout
  and fonts are code stages with the same contract.
- **Integrity checks**: each LLM stage can declare cross-reference checks
  (unknown cast ids, palette colors, screens, ...). Problems go back to the
  model as a retry, so what reaches disk is schema-valid *and* referentially valid.
- **LLM-facing schemas use lists of records, never open maps** (`dict[str, X]`):
  constrained decoding can't express arbitrary keys and yields `{}`. Enforced by
  `tests/test_schemas.py`.
- **Character art = model sheet + per-pose drawings**: a neutral reference is
  drawn first; each (pose, expression) the shot list uses is drawn against it,
  as its own file and job — so a new pose costs one small call.
- **Assets are standalone SVG on fixed canvases** (`svg.py`), validated (no
  text, scripts, external refs) and inlined as namespaced `<symbol>`s.
- **Rendering** = compose (`render/compose.py`, all layout decisions) → scene
  graph (`render/scene.py`) → backends (`render/backends/`, registry). Missing
  assets render as labeled placeholders, so `render --skip-assets` gives a
  blocking pass. Screens are drawn deterministically from `product.yaml` (composited
  into painted inserts since Phase 4).

## Implementation choices

- Python 3.12+, `uv`, Typer + Rich (interactive CLI, progress), Pydantic v2 models,
  Pydantic AI for LLM calls with structured output, ruamel.yaml (round-trip,
  comment-preserving, so hand edits survive), Jinja2 for prompt templates.
- Runtime prompts live in the package: `src/comicify/prompts/<stage>/{system.md,user.md.j2}`,
  versioned (bumping a stage's prompt version invalidates its outputs).
  The top-level `prompts/` directory stays as the *development* prompts for building Comicify.
- Shared "what makes a good product comic" guidance lives in one include
  (`prompts/_shared/product-comics.md`) used by the relevant system prompts.

## Proposed build order

1. Pydantic models for all intermediates + manifest/digest machinery.
2. evaluate + clarify (incl. reconcile mode stub) — try on tortoise & hare.
3. Intermediate generation stages through `shotlist.yaml`.
4. Compose + `svg` backend with placeholder ("blocking") art: labeled character
   silhouettes, FPO balloons with real text layout, fonts → outlines.
5. Layout stage → multi-page; `png`, `pdf`, `html` backends.
6. Asset generation: character SVG sheets, then raster sets/props.
7. revise / chat / review.

## Open questions

- Character rig depth: whole-pose symbols only, or articulated parts (limbs) for
  reuse across poses? Start with whole poses + expression layers.
- Should `rendered/` be committed by default? (Leaning: no, but `rendered/` gets a
  manifest so a render is reproducible from a commit.)
- Image-model provider abstraction is less standardized than chat LLMs — answered
  with a thin interface of our own (see "Imaging layer").
