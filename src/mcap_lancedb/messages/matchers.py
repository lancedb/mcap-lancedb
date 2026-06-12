"""Structural typing — route a decoded message to a typed column by its
*shape* rather than its exact ``schema_name`` (backlog 0009, Phase 1).

The exact-name registries (``SENSOR_BUILDERS`` / ``FOXGLOVE_BUILDERS``)
only fire when a bag's ``schema_name`` is one we hard-coded. A customer
bag carrying ``acme.RobotPose`` or an in-house ``CamFrame`` variant of a
standard image message gets 0% typed coverage and drops entirely to
``raw_payload``.

This module adds a content-based fallback: each typed-column builder is
paired with a ``matches(decoded_msg) -> bool`` predicate that inspects the
decoded message's *field set*. ``McapSource`` consults the exact registry
first (fast path, unchanged routing) and only walks these matchers when a
schema_name is unknown. The matchers are ordered most-specific-first so a
PointCloud (``data`` + ``fields`` + ``point_stride``) is never mistaken
for a raw Image (``data`` + ``width`` + ``height`` + ``encoding``).

Field introspection is encoding-agnostic — it understands protobuf
messages (``DESCRIPTOR.fields``), ROS1/ROS2 decoded messages
(``__slots__`` / ``get_fields_and_field_types``), and the plain ``dict``
that the jsonschema path yields. ``field_names()`` returns the set of
*declared* field names, so a matcher tests "does this message type carry
these fields" — exactly the structural question we want.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from mcap_lancedb.messages.foxglove import (
    fg_camera_calibration_to_struct,
    fg_compressed_image_to_struct,
    fg_compressed_video_to_struct,
    fg_frame_transform_to_struct,
    fg_frame_transforms_to_struct,
    fg_grid_to_struct,
    fg_image_annotations_to_struct,
    fg_jsonschema_imu_to_struct,
    fg_jsonschema_pose_to_struct,
    fg_locationfix_to_struct,
    fg_pointcloud_to_struct,
    fg_pose_in_frame_to_struct,
    fg_scene_update_to_struct,
)
from mcap_lancedb.messages.sensor import (
    StructBuilder,
    diagnostics_to_struct,
    image_to_struct,
    imu_to_struct,
    laserscan_to_struct,
    pointcloud_to_struct,
    radar_tracks_to_struct,
    range_to_struct,
    tf_to_struct,
)

# A predicate over a decoded message. Must be total — return False rather
# than raise on a shape it doesn't recognise (the dispatch loop also
# guards with try/except, but a clean False keeps intent obvious).
MatchPredicate = Callable[[Any], bool]

# (typed_column_name, builder_fn, predicate). Ordered most-specific-first.
StructuralMatcher = tuple[str, StructBuilder, MatchPredicate]


def field_names(msg: Any) -> frozenset[str]:
    """Declared field names of a decoded message, across encodings.

    - ``dict`` (jsonschema path) -> its keys.
    - protobuf -> ``DESCRIPTOR.fields`` names.
    - ROS2 -> ``get_fields_and_field_types()`` keys.
    - ROS1 / slot-based -> ``__slots__`` (leading-underscore stripped).
    - last resort -> instance ``__dict__`` keys.
    """
    if isinstance(msg, dict):
        return frozenset(msg.keys())
    desc = getattr(msg, "DESCRIPTOR", None)
    fields = getattr(desc, "fields", None)
    if fields is not None:
        return frozenset(f.name for f in fields)
    fft = getattr(msg, "get_fields_and_field_types", None)
    if callable(fft):
        try:
            return frozenset(fft().keys())
        except Exception:
            pass
    slots = getattr(type(msg), "__slots__", None)
    if slots:
        return frozenset(s.lstrip("_") for s in slots)
    inst = getattr(msg, "__dict__", None)
    if inst:
        return frozenset(inst.keys())
    return frozenset()


def _has(msg: Any, *names: str) -> bool:
    return field_names(msg).issuperset(names)


def _first_elem(msg: Any, list_field: str) -> Any | None:
    """First element of a list-valued field, or None if absent/empty.

    Used by matchers that must disambiguate by inner-element shape (e.g.
    ROS ``TFMessage.transforms`` vs foxglove ``FrameTransforms.transforms``,
    which share the outer ``transforms`` field but carry different inner
    structs)."""
    if isinstance(msg, dict):
        seq = msg.get(list_field)
    else:
        seq = getattr(msg, list_field, None)
    if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)) and len(seq):
        return seq[0]
    return None


# --- per-column structural predicates ------------------------------------
#
# Each predicate keys on the *distinctive* field set for its column. The
# ordering in DEFAULT_STRUCTURAL_MATCHERS resolves the few field-set
# overlaps (e.g. Grid also carries `data`+`fields`, so it must be tried
# before pointcloud / compressed_image).


def _is_image_annotations(m: Any) -> bool:
    return _has(m, "circles", "points", "texts")


def _is_scene_update(m: Any) -> bool:
    return _has(m, "entities", "deletions")


def _is_camera_calibration(m: Any) -> bool:
    return _has(m, "K", "P", "width", "height") and _has(m, "distortion_model")


def _is_grid(m: Any) -> bool:
    return _has(m, "column_count", "cell_size", "row_stride", "cell_stride")


def _is_fg_pointcloud(m: Any) -> bool:
    # foxglove.PointCloud — unstructured, keyed on `point_stride`.
    return _has(m, "data", "fields", "point_stride")


def _is_ros_pointcloud(m: Any) -> bool:
    # sensor_msgs/PointCloud2 — keyed on `point_step` (NOT point_stride).
    # Distinct builder: the foxglove builder reads `m.point_stride` and
    # would crash on a ROS PointCloud2 (which only has point_step), so
    # the two shapes must route to their own builders.
    return _has(m, "data", "fields", "point_step")


def _is_compressed_video(m: Any) -> bool:
    return _has(m, "data", "format", "is_key_frame")


def _is_compressed_image(m: Any) -> bool:
    return _has(m, "data", "format") and not _has(m, "is_key_frame")


def _is_image(m: Any) -> bool:
    return _has(m, "data", "width", "height", "encoding")


def _is_laserscan(m: Any) -> bool:
    return _has(m, "ranges", "angle_min", "angle_max", "angle_increment")


def _is_range(m: Any) -> bool:
    return _has(m, "range", "radiation_type", "field_of_view", "min_range", "max_range")


def _is_radar_tracks(m: Any) -> bool:
    if not _has(m, "tracks"):
        return False
    el = _first_elem(m, "tracks")
    return el is not None and _has(el, "number", "range", "rate")


def _is_diagnostics(m: Any) -> bool:
    if not _has(m, "status"):
        return False
    el = _first_elem(m, "status")
    return el is not None and _has(el, "level", "name", "hardware_id")


def _is_fg_frame_transform(m: Any) -> bool:
    return _has(m, "parent_frame_id", "child_frame_id", "translation", "rotation")


def _is_fg_frame_transforms(m: Any) -> bool:
    if not _has(m, "transforms"):
        return False
    el = _first_elem(m, "transforms")
    return el is not None and _has(el, "parent_frame_id", "translation", "rotation")


def _is_ros_tf_message(m: Any) -> bool:
    if not _has(m, "transforms"):
        return False
    el = _first_elem(m, "transforms")
    return el is not None and _has(el, "child_frame_id", "transform")


def _is_ros_imu(m: Any) -> bool:
    return _has(m, "orientation", "angular_velocity", "linear_acceleration")


def _is_json_imu(m: Any) -> bool:
    return _has(m, "q", "rotation_rate", "linear_accel")


def _is_pose_in_frame(m: Any) -> bool:
    return _has(m, "pose", "timestamp", "frame_id")


def _is_json_pose(m: Any) -> bool:
    return _has(m, "pos", "orientation") and (_has(m, "vel") or _has(m, "accel"))


def _is_navsat(m: Any) -> bool:
    return _has(m, "latitude", "longitude", "altitude")


# Ordered most-specific-first. The first predicate to return True wins;
# anything matching none falls through to raw_payload upstream.
DEFAULT_STRUCTURAL_MATCHERS: list[StructuralMatcher] = [
    ("image_annotations", fg_image_annotations_to_struct, _is_image_annotations),
    ("scene_update", fg_scene_update_to_struct, _is_scene_update),
    ("camera_calibration", fg_camera_calibration_to_struct, _is_camera_calibration),
    ("grid", fg_grid_to_struct, _is_grid),
    ("pointcloud", fg_pointcloud_to_struct, _is_fg_pointcloud),
    ("pointcloud", pointcloud_to_struct, _is_ros_pointcloud),
    ("compressed_video", fg_compressed_video_to_struct, _is_compressed_video),
    ("compressed_image", fg_compressed_image_to_struct, _is_compressed_image),
    ("image", image_to_struct, _is_image),
    ("laserscan", laserscan_to_struct, _is_laserscan),
    ("radar_returns", range_to_struct, _is_range),
    ("radar_tracks", radar_tracks_to_struct, _is_radar_tracks),
    ("diagnostics", diagnostics_to_struct, _is_diagnostics),
    ("tf", fg_frame_transform_to_struct, _is_fg_frame_transform),
    ("tf", fg_frame_transforms_to_struct, _is_fg_frame_transforms),
    ("tf", tf_to_struct, _is_ros_tf_message),
    ("imu", imu_to_struct, _is_ros_imu),
    ("imu", fg_jsonschema_imu_to_struct, _is_json_imu),
    ("pose", fg_pose_in_frame_to_struct, _is_pose_in_frame),
    ("pose", fg_jsonschema_pose_to_struct, _is_json_pose),
    ("navsat", fg_locationfix_to_struct, _is_navsat),
]


def default_structural_matchers() -> list[StructuralMatcher]:
    """Fresh copy of the default ordered matcher list."""
    return list(DEFAULT_STRUCTURAL_MATCHERS)


__all__ = [
    "StructuralMatcher",
    "MatchPredicate",
    "field_names",
    "DEFAULT_STRUCTURAL_MATCHERS",
    "default_structural_matchers",
]
