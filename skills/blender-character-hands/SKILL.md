---
name: blender-character-hands
description: Fix, rig, bake, weapon-fit, and verify 3D character hands in headless Blender for real-time games (Three.js, Unity, Unreal, Godot). Covers 16-bone Dual-Quaternion hand rigs, HighPoly-to-LowPoly 3mm cage baking, planar cuff sealing, per-finger 3D BVH contact curl solving, and a 360° 5-check BVH verifier with 10× macro proofs. Use when 3D character hands look blobby, clip into weapons or sleeves, have floating wrists, or fail to grasp irregular handles like bows, staves, or daggers.
---

# Blender 3D Character Hands Pipeline

A battle-tested, headless Blender 5.x pipeline for turning blobby or AI-generated 3D character hands into clean, anatomical, weapon-gripping game hands — verified mathematically in 3D before they ever hit your engine.

## What fails (skip these dead ends)

Before using this pipeline, avoid the common traps that waste days:

- **Curling AI-generated hands with Mixamo LBS:** Linear Blend Skinning collapses knuckles into flat Play-Doh ribbons at 70–90° weapon curl.
- **Analytical cylinder IK on bad base geo:** Stops mathematical pass-through, but melted fingers still look melted.
- **Static hand-pack swaps + normal inflation:** Static poses rarely match female/male proportions or weapon diameters; inflating along normals turns tapered fingers into uneven sausages.
- **Deleting old hands by skin color:** Color thresholds shred leather bracers, cuffs, and gold trim.
- **Wide HighPoly → LowPoly bake cages (`15–25 mm`):** Rays jump across the `~12 mm` gap between fingers and bake dark smudges onto neighboring fingers.
- **Single-axis (`+F`) collision checks:** Checking only knuckle-front normals misses curled fingertips and pinky side-piercing on curved handles like bows.

## The 6-stage pipeline

### 1. Build a 16-bone Dual-Quaternion hand rig
- Start from clean male and female sculpted base meshes with separate fingernail geometry (`~2.5k` quads + `~260` nail quads).
- Sink nail plates `-0.8 mm` along vertex normal into the fingertip bed before joining so nails sit flush with zero overhang.
- Unwrap with `bpy.ops.uv.smart_project(angle_limit=radians(82), island_margin=0.05)` **before** posing or baking so fingers stay unbroken.
- Rig with **16 bones** (`Wrist` + 3 phalanges × 4 fingers + 3 thumb bones, with thumb `align_roll(+Z)`), transfer nearest-fingertip skin weights onto nail vertices (zero nail drift), and enable **Dual-Quaternion volume preservation** (`mod.use_deform_preserve_volume = True`).
- Keep a **10 cm tapered wrist/forearm stub** below `z = 0.0`, and always center the hand origin at the anatomical wrist joint (`z = 0.0`), never at the open forearm rim.

### 2. Bake HighPoly micro-detail with a tight 3 mm cage
- When baking a HighPoly sculpt (`500k+` polys) onto your `2.5k` LowPoly hand (`use_selected_to_active = True`), set:
  - `cage_extrusion = 0.003` (`3 mm`)
  - `max_ray_distance = 0.008` (`8 mm`)
  - `margin = 24`, texture `extension = 'EXTEND'`
- Pack Curvature (`R`), tight Micro-AO (`G`), and Top-Light (`B`) into a single 1024px Non-Color detail map.
- Sample the character's own median front-facing cheek/nose sRGB for base skin color, and shade crevices with **warm colored subsurface AO** (`pow(albedo, 1.35) * (0.62, 0.42, 0.36)`) instead of gray/black multiply.
- Always include `os.getpid()` in `/tmp/` bake paths so parallel Blender jobs never overwrite each other.

### 3. Fit fingers to the exact weapon mesh (Per-Finger BVH Contact Curl)
Generic cylinder poses fail on flat/curved handles (bows, thick staves, oval dagger hilts): they either pierce the pinky or leave an air gap.

Instead, run `scripts/fit-hand-to-weapon.py` against the **actual mounted weapon mesh**:
1. Transform the mounted weapon into canonical hand space (matching your engine's exact socket bone, scale, and pivot).
2. Binary-search each phalanx sequentially (`Index → Middle → Ring → Pinky`, `Bone1 → Bone2 → Bone3`) using **unsigned** `BVHTree.find_nearest(p)` (100% immune to inverted or open weapon normals).
3. Exclude the palm-web base of `Bone1` and `Thumb1` from the stop check so proximal joints curl into a natural C-arc.
4. Stop each phalanx at `+0.8 mm` clearance from the weapon surface, and enforce `>= 2.5 mm` clearance between `Thumb` and `Index`.

### 4. Seal wrists and cuffs cleanly
- **Leather bracers / fitted sleeves:** Use exact planar `bmesh.ops.bisect_plane` at the cuff rim, then extrude a folded inward 3D cuff lip (`~0.42×` radius) so zero hollow shell is visible from any angle.
- **Wide bell sleeves:** Build a 32-sector adaptive inner dark cuff baffle matching the sleeve interior color.
- **Weight blending:** Use 3-zone `Hand → ForeArm` weight blending across the wrist stub (`lz >= 0` → 100% Hand, `lz <= -blend_len` → 100% ForeArm, linear ramp between) so wrists never detach during combat clips.

### 5. Run the 360° 5-Check BVH Verifier + 10× Macro Sheet
Never trust full-body screenshots alone. Run `scripts/verify-hand-grip.py` on the **actual compressed game GLB + actual weapon GLB** in its `Idle` pose:

```bash
blender --background --python scripts/verify-hand-grip.py -- \
  --hero path/to/hero.glb \
  --weapon path/to/weapon.glb \
  --socket WeaponSocketName \
  --side Right \
  --scale 1.0 \
  --pivot=0,0,0 \
  --out path/to/verify-sheet.png
```

It enforces **5 hard geometric checks** and exits non-zero on failure:
1. **BVH overlap count** between hand and weapon triangles.
2. **360° radial outer-surface piercing:** For every overlapping hand face, compare its normal against the outward radial vector from the weapon shaft centerline (`normal · radial_out > 0.25`). Inner grip pads point inward (`< 0`, allowed); weapon poking out the front, side, **or curled fingertip** points outward (`> 0.25`, **hard FAIL**).
3. **Fingers vs. cloth/sleeve clipping** (`0` intersecting finger faces).
4. **Weapon vs. sleeve/cape clipping** (`0` intersecting weapon faces within 42 cm).
5. **Hand self-intersection:** Isolates the main connected skin shell (excluding sunk nail plates) and checks BVH self-overlap for face pairs `> 3` topological hops apart (`0` pairs — catches thumb-vs-index and finger-vs-finger collisions).

It also renders a **4-angle 10× macro proof sheet** (front fingers, fingertips/nails, back of hand, bottom-up pinky view) with automatic torso-occlusion clipping.

### 6. Pack losslessly and review blind
- Compress with meshopt + WebP **without** geometry decimation so sculpted faces and fingernails stay crisp:
  ```bash
  npx @gltf-transform/cli optimize raw.glb final.glb \
    --simplify false --compress meshopt --texture-compress webp
  ```
- Review the 4-angle macro sheet and a 360° turntable with an independent critic (or fresh eyes) before calling the asset done.

## Bundled scripts

- `scripts/verify-hand-grip.py` — Standalone 360° 5-check BVH hand-grip verifier + 4-angle 10× macro sheet renderer (requires Blender 4.x/5.x + `ffmpeg`).
- `scripts/fit-hand-to-weapon.py` — Standalone per-finger 3D BVH contact curl solver for 16-bone Dual-Quaternion hand rigs.
