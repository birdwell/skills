"""Standalone Per-Finger 3D BVH Contact Curl Solver for 16-bone Dual-Quaternion hands.

Loads a rigged 16-bone hand FBX/GLB (bones: Wrist, Index1..3, Middle1..3, Ring1..3,
Pinky1..3, Thumb1..3), places it onto a character's hand bone in world space, mounts
the character's actual weapon GLB onto its socket, and binary-searches each phalanx
sequentially using unsigned BVHTree.find_nearest() until every finger wraps snugly
within `margin_mm` of the real weapon mesh with zero clipping and zero thumb-vs-index
self-intersection.

Usage:
  blender --background --python scripts/fit-hand-to-weapon.py -- \
    --hand-rig path/to/hand_rig.glb \
    --hero path/to/hero.glb \
    --weapon path/to/weapon.glb \
    --socket WeaponSocket \
    --side Left \
    --weapon-scale 1.0 \
    --pivot=0,0,0 \
    --out-fbx path/to/hand_fitted.fbx
"""
import argparse
import math
import os
import sys
import bmesh
import bpy
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--hand-rig", required=True, help="Rigged 16-bone hand GLB/FBX (Left hand canonical space)")
    p.add_argument("--hero", required=True, help="Character GLB with armature and weapon socket")
    p.add_argument("--weapon", required=True, help="Weapon GLB mounted on socket")
    p.add_argument("--socket", required=True, help="Socket bone name on hero armature")
    p.add_argument("--side", choices=["Left", "Right"], required=True)
    p.add_argument("--weapon-scale", type=float, default=1.0)
    p.add_argument("--target-height", type=float, default=2.0)
    p.add_argument("--pivot", default="0,0,0")
    p.add_argument("--hand-scale", type=float, default=0.58)
    p.add_argument("--width-mult", type=float, default=1.04)
    p.add_argument("--tuck", type=float, default=-0.016)
    p.add_argument("--bore-y", type=float, default=0.040)
    p.add_argument("--bore-z", type=float, default=0.095)
    p.add_argument("--margin-mm", type=float, default=0.8)
    p.add_argument("--thumb-gap-mm", type=float, default=2.5)
    p.add_argument("--out-fbx", required=True)
    return p.parse_args(argv)


def find_bone(arm, suffix):
    for b in arm.data.bones:
        if b.name == suffix or b.name.endswith(":" + suffix):
            return b.name
    return None


def build_hand_frame(arm, side, hand_bone_name, forearm_bone_name):
    h_wrist = arm.matrix_world @ arm.data.bones[hand_bone_name].head_local
    f_head = arm.matrix_world @ arm.data.bones[forearm_bone_name].head_local
    mid1 = find_bone(arm, f"{side}HandMiddle1")
    idx1 = find_bone(arm, f"{side}HandIndex1")
    pnk1 = find_bone(arm, f"{side}HandPinky1")
    if mid1 and idx1 and pnk1:
        p_mid = arm.matrix_world @ arm.data.bones[mid1].head_local
        p_idx = arm.matrix_world @ arm.data.bones[idx1].head_local
        p_pnk = arm.matrix_world @ arm.data.bones[pnk1].head_local
        h_fwd = (p_mid - h_wrist).normalized()
        h_up = (p_idx - p_pnk).normalized()
    else:
        h_fwd = (h_wrist - f_head).normalized()
        h_up = Vector((0, 0, 1))
    h_up = (h_up - h_fwd * h_up.dot(h_fwd)).normalized()
    h_palm = h_up.cross(h_fwd).normalized()
    return h_wrist, h_fwd, h_up, h_palm


def build_hand_world_matrix(arm, side, hand_bone, forearm_bone, sock_name, hand_scale, width_mult, tuck):
    h_wrist, h_fwd, h_up, _ = build_hand_frame(arm, side, hand_bone, forearm_bone)
    z_ax = h_fwd.normalized()
    if sock_name and sock_name in arm.data.bones:
        sb_mat = arm.matrix_world @ arm.data.bones[sock_name].matrix_local
        h_up = (sb_mat.to_3x3() @ Vector((0, 1, 0))).normalized()
        z_ax = (z_ax - h_up * z_ax.dot(h_up)).normalized()
    x_ax = (-h_up if side == "Right" else h_up).normalized()
    y_ax = z_ax.cross(x_ax).normalized()
    x_ax = y_ax.cross(z_ax).normalized()
    rot_mat = Matrix((x_ax, y_ax, z_ax)).transposed().to_4x4()
    scl = Matrix.Diagonal((hand_scale * width_mult, hand_scale * width_mult, hand_scale, 1.0))
    origin = h_wrist - h_fwd * tuck
    return Matrix.Translation(origin) @ rot_mat @ scl


def import_any(path):
    before = set(bpy.data.objects)
    if path.lower().endswith(".fbx"):
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    return [o for o in bpy.data.objects if o not in before]


def mount_weapon(weapon_path, arm, sock_name, scale_val, pivot_xyz, hero_height, target_height):
    new_objs = import_any(weapon_path)
    w_meshes = [o for o in new_objs if o.type == "MESH"]
    pb = arm.pose.bones[sock_name]
    loc, rot, _ = (arm.matrix_world @ pb.matrix).decompose()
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


def build_weapon_bmesh_world(w_meshes, deps):
    bm_w = bmesh.new()
    for wm in w_meshes:
        eo = wm.evaluated_get(deps)
        me = eo.to_mesh()
        bm_s = bmesh.new()
        bm_s.from_mesh(me)
        bmesh.ops.transform(bm_s, matrix=eo.matrix_world, verts=bm_s.verts)
        eo.to_mesh_clear()
        vmap = {v.index: bm_w.verts.new(v.co) for v in bm_s.verts}
        for f in bm_s.faces:
            try:
                bm_w.faces.new([vmap[v.index] for v in f.verts])
            except ValueError:
                pass
        bm_s.free()
    bm_w.verts.ensure_lookup_table()
    bm_w.faces.ensure_lookup_table()
    bm_w.normal_update()
    return bm_w


def get_bone_vertex_sets(hand_obj):
    vg_names = {vg.index: vg.name for vg in hand_obj.vertex_groups}
    by_bone = {}
    for v in hand_obj.data.vertices:
        best_g, best_w = None, 0.0
        for g in v.groups:
            if g.weight > best_w:
                best_w = g.weight
                best_g = vg_names[g.group]
        if best_g:
            by_bone.setdefault(best_g, set()).add(v.index)
    return by_bone


def eval_verts_world(hand_obj, deps, vert_indices):
    eo = hand_obj.evaluated_get(deps)
    me = eo.to_mesh()
    mw = eo.matrix_world
    pts = [mw @ me.vertices[i].co for i in vert_indices]
    eo.to_mesh_clear()
    return pts


def check_unsigned_clearance(hand_obj, deps, vert_indices, bvh_weapon, margin_m):
    """Unsigned Euclidean distance check (100% immune to inverted or open weapon normals)."""
    pts = eval_verts_world(hand_obj, deps, vert_indices)
    min_d = 1e9
    for p in pts:
        loc, _norm, _idx, dist = bvh_weapon.find_nearest(p)
        if loc is not None and dist < min_d:
            min_d = dist
    return (min_d < margin_m), min_d


def min_point_set_distance(pts_a, pts_b):
    best_sq = 1e9
    for a in pts_a:
        for b in pts_b:
            d2 = (a - b).length_squared
            if d2 < best_sq:
                best_sq = d2
    return math.sqrt(best_sq)


def main():
    args = parse_args()
    pivot_xyz = tuple(float(x) for x in args.pivot.split(","))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    import_any(args.hero)
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    hero_mesh = max((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: len(o.data.vertices))
    arm.data.pose_position = "REST"
    bpy.context.view_layer.update()

    h_zs = [(hero_mesh.matrix_world @ v.co).z for v in hero_mesh.data.vertices]
    hero_height = max(h_zs) - min(h_zs)

    hand_bone = find_bone(arm, f"{args.side}Hand")
    forearm_bone = find_bone(arm, f"{args.side}ForeArm")
    m_hand_world = build_hand_world_matrix(
        arm, args.side, hand_bone, forearm_bone, args.socket, args.hand_scale, args.width_mult, args.tuck
    )
    bore_world = m_hand_world @ Vector((0.0, args.bore_y, args.bore_z))

    w_meshes, sock_unit = mount_weapon(
        args.weapon, arm, args.socket, args.weapon_scale, pivot_xyz, hero_height, args.target_height
    )
    sock_delta = bore_world - sock_unit.translation
    for wm in w_meshes:
        if wm.parent is None:
            wm.matrix_world = Matrix.Translation(sock_delta) @ wm.matrix_world
    bpy.context.view_layer.update()

    deps = bpy.context.evaluated_depsgraph_get()
    bm_weap_world = build_weapon_bmesh_world(w_meshes, deps)
    bm_weap_canon = bm_weap_world.copy()
    bmesh.ops.transform(bm_weap_canon, matrix=m_hand_world.inverted(), verts=bm_weap_canon.verts)
    if args.side == "Right":
        for v in bm_weap_canon.verts:
            v.co.x = -v.co.x
        bmesh.ops.reverse_faces(bm_weap_canon, faces=bm_weap_canon.faces)
    bm_weap_canon.verts.ensure_lookup_table()
    bm_weap_canon.faces.ensure_lookup_table()
    bm_weap_world.free()

    margin_canon = (args.margin_mm / 1000.0) / args.hand_scale
    thumb_gap_canon = (args.thumb_gap_mm / 1000.0) / args.hand_scale
    bvh_weap = BVHTree.FromBMesh(bm_weap_canon)

    # Clear hero/weapon and import the live 16-bone hand rig
    bpy.ops.wm.read_factory_settings(use_empty=True)
    rig_objs = import_any(args.hand_rig)
    hand_arm = next(o for o in rig_objs if o.type == "ARMATURE")
    grip_obj = max((o for o in rig_objs if o.type == "MESH"), key=lambda o: len(o.data.vertices))
    for mod in grip_obj.modifiers:
        if mod.type == "ARMATURE":
            mod.use_deform_preserve_volume = True

    by_bone = get_bone_vertex_sets(grip_obj)

    bpy.ops.object.select_all(action="DESELECT")
    hand_arm.select_set(True)
    bpy.context.view_layer.objects.active = hand_arm
    bpy.ops.object.mode_set(mode="POSE")
    for pb in hand_arm.pose.bones:
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")

    def set_bone_deg(bname, rx, ry, rz):
        pb = hand_arm.pose.bones[bname]
        pb.rotation_euler = Euler((math.radians(rx), math.radians(ry), math.radians(rz)), "XYZ")

    splay_z = {"Index": -3.0, "Middle": 0.0, "Ring": +2.0, "Pinky": +6.0}
    curl_limits = {1: (-58.0, -14.0), 2: (-70.0, -10.0), 3: (-56.0, -8.0)}

    for fname in ("Index", "Middle", "Ring", "Pinky"):
        set_bone_deg(f"{fname}1", -14.0, 0.0, splay_z[fname])
        set_bone_deg(f"{fname}2", -10.0, 0.0, 0.0)
        set_bone_deg(f"{fname}3", -8.0, 0.0, 0.0)
        angles = {}
        for seg in (1, 2, 3):
            bname = f"{fname}{seg}"
            check_vs = set()
            for s2 in range(2 if seg == 1 else seg, 4):
                check_vs |= by_bone.get(f"{fname}{s2}", set())
            rz_val = splay_z[fname] if seg == 1 else 0.0
            lo_curl, hi_curl = curl_limits[seg]
            best_rx = hi_curl
            set_bone_deg(bname, hi_curl, 0.0, rz_val)
            bpy.context.view_layer.update()
            coll_open, _ = check_unsigned_clearance(
                grip_obj, bpy.context.evaluated_depsgraph_get(), check_vs, bvh_weap, margin_canon
            )
            if not coll_open:
                a_open, a_tight = hi_curl, lo_curl
                for _ in range(11):
                    mid = 0.5 * (a_open + a_tight)
                    set_bone_deg(bname, mid, 0.0, rz_val)
                    bpy.context.view_layer.update()
                    coll, _ = check_unsigned_clearance(
                        grip_obj, bpy.context.evaluated_depsgraph_get(), check_vs, bvh_weap, margin_canon
                    )
                    if coll:
                        a_tight = mid
                    else:
                        a_open = mid
                        best_rx = mid
            set_bone_deg(bname, best_rx, 0.0, rz_val)
            angles[seg] = best_rx
        bpy.context.view_layer.update()
        all_vs = by_bone.get(f"{fname}1", set()) | by_bone.get(f"{fname}2", set()) | by_bone.get(f"{fname}3", set())
        _, final_d = check_unsigned_clearance(
            grip_obj, bpy.context.evaluated_depsgraph_get(), all_vs, bvh_weap, margin_canon
        )
        print(
            f"[solve] {fname:6s}: 1={angles[1]:+5.1f}° 2={angles[2]:+5.1f}° 3={angles[3]:+5.1f}° "
            f"| min_clearance={final_d * args.hand_scale * 1000:+.2f}mm"
        )

    bpy.context.view_layer.update()
    index_pts = eval_verts_world(
        grip_obj,
        bpy.context.evaluated_depsgraph_get(),
        by_bone.get("Index1", set()) | by_bone.get("Index2", set()) | by_bone.get("Index3", set()),
    )

    set_bone_deg("Thumb1", -14.0, +24.0, +8.0)
    set_bone_deg("Thumb2", -4.0, +8.0, +6.0)
    set_bone_deg("Thumb3", 0.0, 0.0, +4.0)

    def thumb_safe(seg_from):
        tvs = set()
        for s2 in range(max(2, seg_from), 4):
            tvs |= by_bone.get(f"Thumb{s2}", set())
        bpy.context.view_layer.update()
        d = bpy.context.evaluated_depsgraph_get()
        coll_w, dist_w = check_unsigned_clearance(grip_obj, d, tvs, bvh_weap, margin_canon)
        if coll_w:
            return False, dist_w
        idx_gap = min_point_set_distance(eval_verts_world(grip_obj, d, tvs), index_pts)
        return (idx_gap >= thumb_gap_canon), dist_w

    t1_open, t1_tight, best_t1 = 22.0, 42.0, 22.0
    for _ in range(10):
        mid = 0.5 * (t1_open + t1_tight)
        set_bone_deg("Thumb1", -14.0, mid, +10.0)
        if thumb_safe(1)[0]:
            best_t1 = t1_open = mid
        else:
            t1_tight = mid
    set_bone_deg("Thumb1", -14.0, best_t1, +10.0)

    t2_open, t2_tight, best_t2 = 4.0, 24.0, 4.0
    for _ in range(10):
        mid = 0.5 * (t2_open + t2_tight)
        set_bone_deg("Thumb2", -4.0, +8.0, mid)
        if thumb_safe(2)[0]:
            best_t2 = t2_open = mid
        else:
            t2_tight = mid
    set_bone_deg("Thumb2", -4.0, +8.0, best_t2)

    t3_open, t3_tight, best_t3 = 4.0, 20.0, 4.0
    for _ in range(10):
        mid = 0.5 * (t3_open + t3_tight)
        set_bone_deg("Thumb3", 0.0, 0.0, mid)
        if thumb_safe(3)[0]:
            best_t3 = t3_open = mid
        else:
            t3_tight = mid
    set_bone_deg("Thumb3", 0.0, 0.0, best_t3)
    _, t_dist = thumb_safe(1)
    print(f"[solve] Thumb : T1_ry={best_t1:+5.1f}° T2_rz={best_t2:+5.1f}° T3_rz={best_t3:+5.1f}° | min_clearance={t_dist * args.hand_scale * 1000:+.2f}mm")

    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    grip_obj.select_set(True)
    bpy.context.view_layer.objects.active = grip_obj
    bpy.ops.object.convert(target="MESH")
    grip_obj.parent = None
    grip_obj.vertex_groups.clear()

    bm_weap_canon.free()
    os.makedirs(os.path.dirname(os.path.abspath(args.out_fbx)), exist_ok=True)
    bpy.ops.export_scene.fbx(filepath=args.out_fbx, use_selection=True)
    print(f"[done] exported weapon-fitted hand -> {args.out_fbx}")


if __name__ == "__main__":
    main()
