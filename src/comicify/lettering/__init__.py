"""Layout-first lettering (Phase 3, `creativity-spike/research/04`–`07`).

    dialogue.py  shot list → dialogue model (conversations, turns, links, sides)
    layout.py    the dialogue letterer: tiers, connectors, tails, device badges, captions, SFX
    search.py    camera move × letterer variant until no letter covers a planned face
    shapes.py    letter geometry → raster (lettered input, coverage mask); SVG reuses it
    postart.py   after the art: register, aim tails, move SFX, face test, balloon re-placement
"""
