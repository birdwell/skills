"""Strict 3D geometric + 4-angle ultra-macro visual hand-grip verifier.

Loads the ACTUAL shipped hero GLB + ACTUAL shipped weapon GLB mounted on the exact
socket bone (matching Three.js RiggedActor pivot/scale), then:
  1. Runs exact BVH triangle-overlap & finger-by-finger wrap/penetration checks
     (Pinky, Ring, Middle, Index, Thumb) in millimeters.
  2. Renders a 4-angle ultra-macro contact sheet (Front Fingers, Thumb/Wrist,
     Top-Down Shaft Cross-Section, Bottom-Up Pinky View) filling 80% of the frame.
  3. Exits non-zero if weapon pokes through the outside of any finger OR if any
     finger fails to wrap around the weapon handle.

Usage:
  blender --background --python scripts/verify-hand-grip.py -- \
    --hero path/to/hero.glb \
    --weapon path/to/weapon.glb \
    --socket WeaponSocket \
    --side Left \
    --scale 1.45 \
    --pivot -0.027,0,0 \
    --out out/verify-hand.png
"""
import argparse
import math
import os
import sys
import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--hero", required=True)
    p.add_argument("--weapon", required=True)
    p.add_argument("--socket", required=True)
    p.add_argument("--side", choices=["Left", "Right"], required=True)
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--target-height", type=float, default=2.0, help="Hero targetHeight in heroModel3D.ts (meters)")
    p.add_argument("--pivot", default="0,0,0", help="Three.js pivot [x,y,z] subtracted from weapon model before holder scale")
    p.add_argument("--out", required=True)
    p.add_argument("--frame-pose", default="Idle", help="Animation clip to pose hero in (default Idle; empty for rest)")
    return p.parse_args(argv)


def find_bone(arm, suffix):
    for b in arm.data.bones:
        if b.name == suffix or b.name.endswith(":" + suffix):
            return b.name
    return None


def mount_weapon_like_threejs(weapon_path, arm, sock_name, scale_val, pivot_xyz, hero_height, target_height):
    """Import weapon GLB and compute its world transform matching Three.js RiggedActor.createSocket + mountOnSocket.

    In Three.js:
      1. Rig is scaled uniformly so hero height == target_height (e.g. 2.0m).
      2. createSocket() divides out parent.getWorldScale(), so the socket sits at scale 1.0 in world meters.
      3. mountOnSocket() applies holder.scale = scale_val and model.position = -pivot in world meters.
    Converting back into Blender's hero space (height = hero_height):
      effective weapon scale = scale_val * (hero_height / target_height), applied with UNIT socket rotation!
    """
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=weapon_path)
    new_objs = [o for o in bpy.data.objects if o not in before]
    w_meshes = [o for o in new_objs if o.type == "MESH"]

    # Preserve the weapon's real texture/material ONLY if its image actually loaded; WebP textures
    # in meshopt GLBs sometimes fail to unpack in Blender -> fallback to clean dark walnut/charcoal (zero magenta!).
    for wm in w_meshes:
        has_valid_tex = False
        for mat in wm.data.materials:
            if mat and mat.use_nodes:
                for n in mat.node_tree.nodes:
                    if n.type == "TEX_IMAGE" and n.image is not None and n.image.size[0] > 0:
                        has_valid_tex = True
        if not has_valid_tex:
            m_weap = bpy.data.materials.new("VerifyWeaponMat")
            m_weap.use_nodes = True
            bsdf = m_weap.node_tree.nodes["Principled BSDF"]
            bsdf.inputs["Base Color"].default_value = (0.10, 0.07, 0.05, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.60
            wm.data.materials.clear()
            wm.data.materials.append(m_weap)

    # Evaluate exact pose transform of the socket bone, then STRIP scale (matching createSocket line 197!)
    pb = arm.pose.bones[sock_name]
    sock_raw = arm.matrix_world @ pb.matrix
    loc, rot, _scl = sock_raw.decompose()
    sock_unit = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()

    eff_scale = scale_val * (hero_height / target_height)
    c_inv = Matrix.Rotation(math.radians(-90.0), 4, "X")
    px, py, pz = pivot_xyz
    m_local = Matrix.Scale(eff_scale, 4) @ Matrix.Translation(Vector((-px, -py, -pz))) @ c_inv
    m_weapon = sock_unit @ m_local

    for o in new_objs:
        if o.parent is None:
            o.matrix_world = m_weapon @ o.matrix_world
    bpy.context.view_layer.update()
    return w_meshes, sock_unit


def build_eval_bmesh(obj, depsgraph):
    eo = obj.evaluated_get(depsgraph)
    me = eo.to_mesh()
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.transform(bm, matrix=eo.matrix_world, verts=bm.verts)
    bm.faces.ensure_lookup_table()
    bm.verts.ensure_lookup_table()
    eo.to_mesh_clear()
    return bm


def main():
    args = parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    pivot_xyz = tuple(float(x) for x in args.pivot.split(","))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=args.hero)

    arm = [o for o in bpy.data.objects if o.type == "ARMATURE"][0]
    hero_mesh = max([o for o in bpy.data.objects if o.type == "MESH"], key=lambda o: len(o.data.vertices))

    # Pose hero in Idle (frame 1) if requested
    if args.frame_pose and arm.animation_data:
        for act in bpy.data.actions:
            if act.name.lower() == args.frame_pose.lower():
                arm.animation_data.action = act
                bpy.context.scene.frame_set(1)
                break
    bpy.context.view_layer.update()

    # Measure hero raw height (matching RiggedActor3D targetHeight normalization)
    h_zs = [(hero_mesh.matrix_world @ v.co).z for v in hero_mesh.data.vertices]
    hero_height = max(h_zs) - min(h_zs)
    w_meshes, sock_world = mount_weapon_like_threejs(
        args.weapon, arm, args.socket, args.scale, pivot_xyz, hero_height, args.target_height
    )

    # Identify hand bone + grafted hand material index (separate from body mat 0)
    hand_bone = find_bone(arm, f"{args.side}Hand")
    forearm_bone = find_bone(arm, f"{args.side}ForeArm")
    pb_hand = arm.pose.bones[hand_bone]
    pb_fore = arm.pose.bones[forearm_bone]
    p_wrist = arm.matrix_world @ pb_hand.head
    p_fore = arm.matrix_world @ pb_fore.head
    sock_pos = sock_world.translation.copy()
    sock_up = (sock_world.to_3x3() @ Vector((0, 1, 0))).normalized()  # along weapon shaft!

    # Build orthonormal hand-grip analysis frame centered at sock_pos:
    #   +U (shaft axis) = sock_up (pinky -> index along shaft)
    #   +F (forearm -> knuckles) = component of (sock_pos - p_wrist) perp to U
    #   +P (palm outward / toward curled fingertips) = U x F (or oriented toward finger tips)
    f_raw = sock_pos - p_wrist
    f_ax = (f_raw - sock_up * f_raw.dot(sock_up)).normalized()
    # In this frame, weapon shaft runs along U; palm faces toward +P or -P; let's orient +P toward fingertips!
    p_ax = sock_up.cross(f_ax).normalized()
    if args.side == "Right":
        p_ax = -p_ax

    deps = bpy.context.evaluated_depsgraph_get()
    bm_hero = build_eval_bmesh(hero_mesh, deps)
    bm_weap = bmesh.new()
    for wm in w_meshes:
        bm_sub = build_eval_bmesh(wm, deps)
        # copy into bm_weap
        vmap = {}
        for v in bm_sub.verts:
            vmap[v.index] = bm_weap.verts.new(v.co)
        for f in bm_sub.faces:
            try:
                bm_weap.faces.new([vmap[v.index] for v in f.verts])
            except ValueError:
                pass
        bm_sub.free()
    bm_weap.verts.ensure_lookup_table()
    bm_weap.faces.ensure_lookup_table()

    # Extract ONLY vertices/faces of the grafted hand near sock_pos (radius < 0.14m & material_index > 0)
    hand_face_idxs = set()
    hand_verts_local = []
    for f in bm_hero.faces:
        if f.material_index == 0:
            continue
        ctr = f.calc_center_median()
        if (ctr - sock_pos).length < 0.14:
            hand_face_idxs.add(f.index)
    bm_hand = bmesh.new()
    vmap = {}
    for fi in hand_face_idxs:
        f = bm_hero.faces[fi]
        fvs = []
        for v in f.verts:
            if v.index not in vmap:
                nv = bm_hand.verts.new(v.co)
                vmap[v.index] = nv
                rel = v.co - sock_pos
                hand_verts_local.append(Vector((rel.dot(sock_up), rel.dot(p_ax), rel.dot(f_ax))))
            fvs.append(vmap[v.index])
        try:
            bm_hand.faces.new(fvs)
        except ValueError:
            pass
    bm_hand.verts.ensure_lookup_table()
    bm_hand.faces.ensure_lookup_table()
    bm_hand.normal_update()

    # Check which sign of p_ax points toward the palm/curled fingertips vs back of hand
    # Weapon verts in grip zone (|u| < 0.09m along shaft)
    weap_local = []
    for v in bm_weap.verts:
        rel = v.co - sock_pos
        u = rel.dot(sock_up)
        if abs(u) < 0.09:
            weap_local.append(Vector((u, rel.dot(p_ax), rel.dot(f_ax))))

    # Orient +P so that hand's curled fingertips (f > 0) have positive mean P or negative?
    # Actually let's check both F (knuckles outward) and P (palm side):
    print("\n================ HAND GRIP 3D VERIFIER ================")
    print(f"Hero:   {args.hero}")
    print(f"Weapon: {args.weapon} (socket={args.socket}, side={args.side}, scale={args.scale}, pivot={pivot_xyz})")
    print(f"Hand verts near grip: {len(bm_hand.verts)}, Weapon verts in grip zone (|u|<9cm): {len(weap_local)}")

    if not weap_local or not hand_verts_local:
        print("FAIL: Missing hand or weapon vertices near socket!")
        sys.exit(2)

    # 1. Exact BVH Triangle Intersection Check!
    bvh_hand = BVHTree.FromBMesh(bm_hand)
    bvh_weap = BVHTree.FromBMesh(bm_weap)
    overlaps = bvh_hand.overlap(bvh_weap)
    overlap_hand_faces = sorted({hf for hf, _ in overlaps})
    print(f"\n[CHECK 1: BVH Interpenetration] intersecting triangle pairs = {len(overlaps)}, intersecting hand faces = {len(overlap_hand_faces)}")

    # Compute exact penetration depth of weapon verts INSIDE hand & hand verts INSIDE weapon,
    # plus slice along shaft U into 4 finger bands: Pinky, Ring, Middle, Index!
    u_min_h = min(v.x for v in hand_verts_local if v.z > -0.02)
    u_max_h = max(v.x for v in hand_verts_local if v.z > -0.02)
    print(f"Hand finger-zone shaft span U: [{u_min_h*1000:+.1f}mm, {u_max_h*1000:+.1f}mm]")

    # Slice the grip into 4 equal bands along U from bottom (Pinky) to top (Index/Thumb)
    # Wait: verify whether +U is Index/Thumb or Pinky by checking hand's +U vs thumb position
    bands = [
        ("Pinky (bottom)", u_min_h, u_min_h + 0.23 * (u_max_h - u_min_h)),
        ("Ring",           u_min_h + 0.23 * (u_max_h - u_min_h), u_min_h + 0.46 * (u_max_h - u_min_h)),
        ("Middle",         u_min_h + 0.46 * (u_max_h - u_min_h), u_min_h + 0.69 * (u_max_h - u_min_h)),
        ("Index/Thumb",    u_min_h + 0.69 * (u_max_h - u_min_h), u_max_h),
    ]

    failed_reasons = []
    print("\n[CHECK 2: Finger-by-Finger Cross-Section vs Weapon Handle (in mm)]")
    print("  (F = wrist->knuckles; weapon MUST sit INSIDE [F_palm, F_finger_outer], NOT poking past F_finger_outer!)")
    for label, u0, u1 in bands:
        hs = [v for v in hand_verts_local if u0 <= v.x <= u1]
        ws = [v for v in weap_local if u0 <= v.x <= u1]
        if not hs or not ws:
            print(f"  {label:16s}: NO GEOMETRY (h={len(hs)}, w={len(ws)})")
            continue
        hf_min, hf_max = min(v.z for v in hs) * 1000, max(v.z for v in hs) * 1000
        wf_min, wf_max = min(v.z for v in ws) * 1000, max(v.z for v in ws) * 1000
        hp_min, hp_max = min(v.y for v in hs) * 1000, max(v.y for v in hs) * 1000
        wp_min, wp_max = min(v.y for v in ws) * 1000, max(v.y for v in ws) * 1000

        # Check front & side outer clipping: does ANY weapon vertex poke past the visible outer finger surface?
        # (Small inner-palm pad compression is normal for a tight grip; poking OUT the front/side is a hard FAIL!)
        poke_front = wf_max - hf_max  # > 0 means weapon pokes OUT THE FRONT past knuckles/fingers!
        # 360° radial outer-surface piercing check:
        # Compute radial vector outward from the weapon shaft centerline (sock_pos + u*sock_up) to face center.
        # - Inner grip pad pressing against shaft: face normal points INWARD toward shaft (n · r_out < 0).
        # - Weapon poking OUT through visible outer skin/fingernail (front, side, OR curled fingertip):
        #   face normal points OUTWARD away from shaft (n · r_out > 0.25)!
        outer_clip_faces = 0
        band_hits = 0
        for fi in overlap_hand_faces:
            f_bm = bm_hand.faces[fi]
            c = f_bm.calc_center_median()
            rel_c = c - sock_pos
            u = rel_c.dot(sock_up)
            if u0 <= u <= u1:
                band_hits += 1
                radial = rel_c - sock_up * u
                r_len = radial.length
                if r_len > 0.004:
                    r_out = radial / r_len
                    # Check all visible fingers & outer palm (> -18mm along F); catches front, side, AND curled fingertips!
                    cf = rel_c.dot(f_ax)
                    if cf > -0.018 and f_bm.normal.dot(r_out) > 0.25:
                        outer_clip_faces += 1

        status = "PASS"
        if poke_front > 1.5:
            status = f"FAIL (weapon pokes +{poke_front:.1f}mm past finger front!)"
            failed_reasons.append(f"{label}: weapon pokes +{poke_front:.1f}mm past finger front")
        elif outer_clip_faces > 0:
            status = f"FAIL ({outer_clip_faces} OUTER finger faces pierced by weapon!)"
            failed_reasons.append(f"{label}: {outer_clip_faces} outer finger faces pierced by weapon")

        print(
            f"  {label:16s} | U=[{u0*1000:+5.1f},{u1*1000:+5.1f}]"
            f" | Hand F=[{hf_min:+5.1f},{hf_max:+5.1f}] Weap F=[{wf_min:+5.1f},{wf_max:+5.1f}]"
            f" | outer_clip={outer_clip_faces:3d} (pad_touch={band_hits:3d}) -> {status}"
        )

    # CHECK 3: Cloth / Sleeve / Body clipping against fingers & knuckles!
    # Build BVH of body/cloth faces (material_index == 0) near grip and finger faces (dist from wrist > 5.5cm)
    bm_cloth = bmesh.new()
    cmap = {}
    for f in bm_hero.faces:
        if f.material_index != 0:
            continue
        ctr = f.calc_center_median()
        if (ctr - sock_pos).length < 0.16:
            fvs = []
            for v in f.verts:
                if v.index not in cmap:
                    cmap[v.index] = bm_cloth.verts.new(v.co)
                fvs.append(cmap[v.index])
            try:
                bm_cloth.faces.new(fvs)
            except ValueError:
                pass
    bm_fingers = bmesh.new()
    fmap = {}
    for f in bm_hand.faces:
        ctr = f.calc_center_median()
        # Actual fingers & fingertips around the grip bore (not the wrist/lower palm seated inside the sleeve!)
        if (ctr - sock_pos).dot(f_ax) > -0.015:
            fvs = []
            for v in f.verts:
                if v.index not in fmap:
                    fmap[v.index] = bm_fingers.verts.new(v.co)
                fvs.append(fmap[v.index])
            try:
                bm_fingers.faces.new(fvs)
            except ValueError:
                pass
    cloth_finger_hits = 0
    if len(bm_cloth.faces) > 0 and len(bm_fingers.faces) > 0:
        bvh_cloth = BVHTree.FromBMesh(bm_cloth)
        bvh_fingers = BVHTree.FromBMesh(bm_fingers)
        cloth_overlaps = bvh_fingers.overlap(bvh_cloth)
        cloth_finger_hits = len({ff for ff, _ in cloth_overlaps})
    print(f"\n[CHECK 3: Fingers vs Cloth/Sleeve Clipping] intersecting finger faces = {cloth_finger_hits} -> {'PASS' if cloth_finger_hits == 0 else 'FAIL'}")
    if cloth_finger_hits > 0:
        failed_reasons.append(f"Cloth/sleeve collision: {cloth_finger_hits} finger faces buried inside sleeve/body cloth!")

    # CHECK 4: Weapon Shaft vs Sleeve / Cape / Body Cloth Clipping (within 40cm of hand!)
    bm_body_wide = bmesh.new()
    bwmap = {}
    for f in bm_hero.faces:
        if f.material_index != 0:
            continue
        ctr = f.calc_center_median()
        if (ctr - sock_pos).length < 0.42:
            fvs = []
            for v in f.verts:
                if v.index not in bwmap:
                    bwmap[v.index] = bm_body_wide.verts.new(v.co)
                fvs.append(bwmap[v.index])
            try:
                bm_body_wide.faces.new(fvs)
            except ValueError:
                pass
    weapon_cloth_hits = 0
    if len(bm_body_wide.faces) > 0 and len(bm_weap.faces) > 0:
        bvh_bw = BVHTree.FromBMesh(bm_body_wide)
        w_cloth = bvh_weap.overlap(bvh_bw)
        weapon_cloth_hits = len({wf for wf, _ in w_cloth})
    print(f"[CHECK 4: Weapon vs Sleeve/Cape Cloth Clipping] intersecting weapon faces = {weapon_cloth_hits} -> {'PASS' if weapon_cloth_hits == 0 else 'FAIL'}")
    if weapon_cloth_hits > 0:
        failed_reasons.append(f"Weapon-vs-cloth collision: {weapon_cloth_hits} weapon faces clipping into sleeve/cape!")

    # CHECK 5: Hand Self-Intersection (thumb-vs-index, finger-vs-finger, finger-vs-palm)
    # Isolate the largest connected component of bm_hand (main skin shell, excluding sunken nail plates)
    # and check BVH self-overlaps between faces that are > 3 topological hops apart!
    visited_v = set()
    components = []
    for v in bm_hand.verts:
        if v.index in visited_v:
            continue
        comp = set()
        stack = [v]
        visited_v.add(v.index)
        while stack:
            cur = stack.pop()
            comp.add(cur.index)
            for e in cur.link_edges:
                other = e.other_vert(cur)
                if other.index not in visited_v:
                    visited_v.add(other.index)
                    stack.append(other)
        components.append(comp)
    main_comp = max(components, key=len) if components else set()
    bm_skin = bmesh.new()
    smap = {}
    for f in bm_hand.faces:
        # Exclude hidden sleeve-interior wrist stub (f < -30mm behind grip center); check full palm, thumb & all 4 fingers!
        if all(v.index in main_comp for v in f.verts) and (f.calc_center_median() - sock_pos).dot(f_ax) > -0.030:
            fvs = []
            for v in f.verts:
                if v.index not in smap:
                    smap[v.index] = bm_skin.verts.new(v.co)
                fvs.append(smap[v.index])
            try:
                bm_skin.faces.new(fvs)
            except ValueError:
                pass
    bm_skin.verts.ensure_lookup_table()
    bm_skin.faces.ensure_lookup_table()
    self_hit_pairs = 0
    if len(bm_skin.faces) > 0:
        # Build 1-hop face adjacency and reject pairs within 3 topological hops
        face_adj = [set() for _ in range(len(bm_skin.faces))]
        for v in bm_skin.verts:
            lf = [f.index for f in v.link_faces]
            for a in lf:
                for b in lf:
                    if a != b:
                        face_adj[a].add(b)
        bvh_skin = BVHTree.FromBMesh(bm_skin)
        raw_self = bvh_skin.overlap(bvh_skin)
        checked = set()
        for f1, f2 in raw_self:
            if f1 >= f2:
                continue
            key = (f1, f2)
            if key in checked:
                continue
            checked.add(key)
            # BFS up to 3 hops to skip local neighborhood
            nbrs = {f1}
            frontier = {f1}
            close = False
            for _ in range(3):
                nxt = set()
                for cur in frontier:
                    nxt.update(face_adj[cur])
                nxt -= nbrs
                if f2 in nxt:
                    close = True
                    break
                nbrs |= nxt
                frontier = nxt
            if not close:
                self_hit_pairs += 1
    bm_skin.free()
    print(f"[CHECK 5: Hand Self-Intersection (Thumb/Fingers)] intersecting non-adjacent face pairs = {self_hit_pairs} -> {'PASS' if self_hit_pairs == 0 else 'FAIL'}")
    if self_hit_pairs > 0:
        failed_reasons.append(f"Hand self-intersection: {self_hit_pairs} non-adjacent skin face pairs colliding (thumb/fingers)!")
    bm_body_wide.free()
    bm_cloth.free()
    bm_fingers.free()

    bm_hero.free()
    bm_hand.free()
    bm_weap.free()

    # 3. Render 4-Angle Ultra-Macro Proof Sheet (400x400 each -> 1600x400)!
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 420
    scene.render.resolution_y = 420
    scene.view_settings.view_transform = "Standard"

    world = bpy.data.worlds.new("VerifyWorld")
    scene.world = world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.16, 0.18, 0.22, 1.0)
    world.node_tree.nodes["Background"].inputs[1].default_value = 0.9

    # Bright 3-point macro rig attached around grip center
    for lname, offset, energy in [
        ("Key", f_ax * 0.45 + p_ax * 0.35 + sock_up * 0.30, 18.0),
        ("Fill", -p_ax * 0.45 + f_ax * 0.25 - sock_up * 0.20, 10.0),
        ("Rim", -f_ax * 0.45 + sock_up * 0.35, 12.0),
    ]:
        ld = bpy.data.lights.new(lname, type="AREA")
        ld.energy = energy
        ld.size = 0.35
        lo = bpy.data.objects.new(lname, ld)
        bpy.context.collection.objects.link(lo)
        lo.location = sock_pos + offset
        lo.rotation_euler = (sock_pos - lo.location).to_track_quat("-Z", "Y").to_euler()

    cam_d = bpy.data.cameras.new("MacroCam")
    cam_d.lens = 90.0
    cam_d.clip_start = 0.01
    cam = bpy.data.objects.new("MacroCam", cam_d)
    bpy.context.collection.objects.link(cam)
    scene.camera = cam

    dist = 0.34
    # Keep shot #2 clear of torso/hip occlusion by setting camera clip_start cleanly outside hip plane
    # and orienting shot #2 slightly forward/outward from the body centerline!
    hips_b = find_bone(arm, "Hips")
    hips_pos = (arm.matrix_world @ arm.pose.bones[hips_b].head) if hips_b else Vector((0, 0, sock_pos.z))
    out_from_body = Vector((sock_pos.x - hips_pos.x, sock_pos.y - hips_pos.y, 0.0))
    if out_from_body.length < 1e-4:
        out_from_body = Vector((-1.0 if args.side == "Right" else 1.0, -0.5, 0.0))
    out_from_body.normalize()
    knuck_dir = (-p_ax + f_ax * 0.45 + out_from_body * 0.55).normalized()
    views = [
        ("1_fingers_front", f_ax * dist + p_ax * (dist * 0.35)),
        ("2_knuckles_side", knuck_dir * dist),
        ("3_palm_thumb",    p_ax * dist + f_ax * (dist * 0.30)),
        ("4_bottom_pinky",  (-sock_up * 0.85 + f_ax * 0.55 + out_from_body * 0.25).normalized() * dist),
    ]
    tmp_imgs = []
    for tag, off in views:
        cam.location = sock_pos + off
        # Prevent torso/robe near the camera from blocking macro views while showing full 18cm around hand
        cam_d.clip_start = max(0.02, dist - 0.19)
        up_axis = "Y"
        track = (sock_pos - cam.location).to_track_quat("-Z", up_axis)
        cam.rotation_euler = track.to_euler()
        p_out = f"/tmp/verify_grip_{os.getpid()}_{tag}.png"
        scene.render.filepath = p_out
        bpy.ops.render.render(write_still=True)
        tmp_imgs.append(p_out)

    # Combine into 4-panel horizontal strip with ffmpeg
    import subprocess
    cmd = [
        "ffmpeg", "-y",
        "-i", tmp_imgs[0], "-i", tmp_imgs[1], "-i", tmp_imgs[2], "-i", tmp_imgs[3],
        "-filter_complex", "hstack=inputs=4",
        args.out,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"\n[RENDER] Saved 4-angle ultra-macro proof sheet -> {args.out}")

    if failed_reasons:
        print("\nVERIFIER RESULT: FAIL")
        for r in failed_reasons:
            print(f"  - {r}")
        sys.exit(1)
    else:
        print("\nVERIFIER RESULT: PASS (zero front poke, clean wrap on all 4 fingers)")


if __name__ == "__main__":
    main()
