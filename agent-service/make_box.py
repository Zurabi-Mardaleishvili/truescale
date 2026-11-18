import trimesh

box = trimesh.creation.box(extents=[1.0, 0.75, 0.5])  # meters: X width, Y height, Z depth
box.apply_translation([0, 0.375, 0])                  # bottom sits at y = 0
box.visual.face_colors = [220, 130, 40, 255]
box.export("fitbox.glb")
print("saved")