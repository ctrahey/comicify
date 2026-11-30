"""3D blocking: crude mannequin scenes for staging, camera and light (code, free).

    plan = plan_panel(panel, composition, characters)   # → figures.yaml (data)
    clay, depth = render_blocking(plan)                  # → clay.png, depth.png

Look-independent and byte-reproducible: the same `figures.yaml` always renders
the same PNG bytes. See `poses.yaml` for the pose vocabulary.
"""

from __future__ import annotations

from .plan import (Blocking, BlockedFigure, blocked_pose, camera_of, plan_panel, portrait,
                   scene_for)
from .poses import PoseLibrary, PoseMatch, library, resolve, vocabulary
from .scene import Render, png_bytes, render


def render_blocking(b: Blocking) -> Render:
    return render(scene_for(b), camera_of(b), b.width, b.height, tuple(b.light))


def render_portrait(b: Blocking) -> Render:
    """A `portrait` blocking's clay: the figure alone on the paper, no floor or wall."""
    scene = scene_for(b)
    scene.floor, scene.wall_z = False, None
    return render(scene, camera_of(b), b.width, b.height, tuple(b.light))


__all__ = ["Blocking", "BlockedFigure", "PoseLibrary", "PoseMatch", "Render", "blocked_pose",
           "camera_of", "library", "plan_panel", "png_bytes", "portrait", "render",
           "render_blocking", "render_portrait", "resolve", "scene_for", "vocabulary"]
