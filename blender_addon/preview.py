"""Draw the scene camera offscreen and encode it as JPEG for the phone."""
import os
import tempfile

import bpy
import gpu
import numpy as np

_offscreen = None
_size = None
_path = os.path.join(tempfile.gettempdir(), f"phonecam_{os.getpid()}.jpg")


def _view3d():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region:
                    return area.spaces.active, region
    return None, None


def encode(rgba, width, height, quality):
    """8-bit RGBA rows (bottom row first) -> JPEG bytes."""
    image = bpy.data.images.get(".phonecam")
    if image and tuple(image.size) != (width, height):
        bpy.data.images.remove(image)
        image = None
    if image is None:
        image = bpy.data.images.new(".phonecam", width, height, alpha=True)
    pixels = rgba.astype(np.float32).ravel() / 255.0
    pixels[3::4] = 1.0
    image.pixels.foreach_set(pixels)
    image.file_format = "JPEG"
    image.filepath_raw = _path
    image.save(quality=quality)
    with open(_path, "rb") as f:
        return f.read()


def render(scene, camera, width, quality, hide_overlays):
    """Return JPEG bytes, or None if there is no 3D viewport to borrow."""
    global _offscreen, _size
    space, region = _view3d()
    if space is None:
        return None
    r = scene.render
    aspect = (r.resolution_y * r.pixel_aspect_y) / (r.resolution_x * r.pixel_aspect_x)
    height = max(16, int(width * aspect) // 2 * 2)
    if _size != (width, height):
        free()
        _offscreen = gpu.types.GPUOffScreen(width, height)
        _size = (width, height)

    view_layer = bpy.context.view_layer
    view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = camera.evaluated_get(depsgraph)
    view = evaluated.matrix_world.normalized().inverted()
    projection = evaluated.calc_matrix_camera(
        depsgraph, x=width, y=height,
        scale_x=r.pixel_aspect_x, scale_y=r.pixel_aspect_y)

    overlays = space.overlay.show_overlays
    try:
        if hide_overlays and overlays:
            space.overlay.show_overlays = False
        _offscreen.draw_view3d(scene, view_layer, space, region, view, projection,
                               do_color_management=True)
        with _offscreen.bind():
            framebuffer = gpu.state.active_framebuffer_get()
            buf = framebuffer.read_color(0, 0, width, height, 4, 0, "UBYTE")
        buf.dimensions = width * height * 4
        rgba = np.asarray(buf, dtype=np.uint8)
    finally:
        if space.overlay.show_overlays != overlays:
            space.overlay.show_overlays = overlays
    return encode(rgba, width, height, quality)


def free():
    global _offscreen, _size
    if _offscreen is not None:
        _offscreen.free()
    _offscreen = _size = None
